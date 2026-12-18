# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""
A single add-on session, and its lifecycle.

An add-on session is the full live unit:
host process, loaded add-on, granted capabilities, and the control connection between them.
"""

from __future__ import annotations

import dataclasses
import enum
import itertools
import queue
import threading
import time
import types
from typing import TYPE_CHECKING, Final, NamedTuple, Self, assert_never, dataclass_transform, override

import rpyc
import rpyc.core.consts
from logHandler import log

from ..transport import Connection
from .rootService import CoreRootService

if TYPE_CHECKING:
	from collections.abc import Callable, Generator

	from ..host.rootService import HostRootService
	from .hostController import HostController

#: Name of core's end of the control connection, used in logging.
CONTROL_CONNECTION_NAME: Final[str] = "core control connection [{name}]"
#: How long to give a host before killing it when the control connection is lost.
_EXIT_CONFIRM_GRACE: Final[float] = 1.0
#: Maximum time from launch to a usable host root service, in seconds.
_STARTUP_TIMEOUT: Final[float] = 30.0
#: How frequently to send a heartbeat request to the host, in seconds.
_HEARTBEAT_INTERVAL: Final[float] = 5.0
#: Limit on how many heartbeat requests a host may fail to acknowledge in a timely manner before being considered unresponsive.
_CONSECUTIVE_HEARTBEAT_MISS_LIMIT: Final[int] = 3
#: Maximum time from requesting shutdown to the host exiting, in seconds.
#: After this time, NVDA may forcibly kill the host.
_SHUTDOWN_TIMEOUT: Final[float] = 3.0


def dbg(msg: str) -> None:
	import datetime
	import inspect

	now = datetime.datetime.now()  # noqa: DTZ005
	print(f"{inspect.stack()[1].function} {now.second}.{now.microsecond // 1000:03d}: {msg}")


class SessionState(enum.Enum):
	"""Where an add-on session is in its lifecycle.

	A healthy session moves through ``NEW``, ``STARTING``, ``READY``, ``STOPPING`` and ``STOPPED`` in order.
	A session stopped while starting moves straight from ``STARTING`` to ``STOPPING``, and is never ``READY``.
	A session stopped before it was started moves straight from ``NEW`` to ``STOPPED``.
	In case of an issue with the host, a started session may move from any state other than ``STOPPED`` straight to ``FAILED``.

	``STOPPED`` and ``FAILED`` are final.
	"""

	NEW = enum.auto()
	"""Constructed, but not yet started."""
	STARTING = enum.auto()
	"""``start`` has been called, but the host has not yet signalled readiness."""
	READY = enum.auto()
	"""The host signalled that it launched successfully."""
	STOPPING = enum.auto()
	"""Stop has been called on the session, but it has not yet finished shutting down."""
	STOPPED = enum.auto()
	"""The session was stopped. Final."""
	FAILING = enum.auto()
	"""A failure has been detected, but the session has not yet been terminated."""
	FAILED = enum.auto()
	"""The session failed and the session has been cleaned up. Final."""

	@property
	def isFinal(self) -> bool:
		"""Whether the session can no longer change state."""
		return self is SessionState.STOPPED or self is SessionState.FAILED


@dataclass_transform(frozen_default=True, slots_default=True)
def _failureRecord(cls: type[object]) -> type[object]:
	return dataclasses.dataclass(cls, frozen=True, slots=True)


class TracebackLocation(NamedTuple):
	filename: str
	qualname: str
	lineno: int

	@classmethod
	def fromTraceback(cls, traceback: types.TracebackType) -> Self:
		try:
			code = traceback.tb_frame.f_code
			return cls(
				filename=code.co_filename,
				qualname=code.co_qualname,
				lineno=traceback.tb_lineno,
			)
		finally:
			del traceback


@dataclasses.dataclass(frozen=True, slots=True)
class ExceptionDiagnostic:
	"""An exception snapshot containing only text and integer error codes.

	Use ``fromException`` to capture diagnostics without retaining the exception,
	its traceback, or objects reachable through its arguments or attributes.
	"""

	typeName: str
	message: str
	errno: int | None = None
	winerror: int | None = None
	traceback: tuple[TracebackLocation, ...] = ()

	@staticmethod
	def _errorCode(error: BaseException, name: str) -> int | None:
		try:
			value = getattr(error, name, None)
		except BaseException:  # noqa: BLE001 -- exception attributes may themselves raise.
			return None
		return value if type(value) is int else None

	@staticmethod
	def _traceback(traceback: types.TracebackType | None) -> Generator[TracebackLocation]:
		try:
			while type(traceback) is types.TracebackType:
				yield TracebackLocation.fromTraceback(traceback)
				traceback = traceback.tb_next
		finally:
			del traceback

	@classmethod
	def fromException(cls, error: BaseException) -> Self:
		try:
			# Exception metadata can also have custom attribute access. Keep only plain
			# values, and let unavailable metadata fall back without masking the failure.
			try:
				errorType = type(error)
				module = errorType.__module__
				name = errorType.__qualname__
				typeName = (
					f"{module}.{name}"
					if type(module) is str and type(name) is str
					else "<unknown exception type>"
				)
			except BaseException:  # noqa: BLE001 -- diagnostic collection must not mask the original failure.
				typeName = "<unknown exception type>"

			try:
				# A custom __str__ may return a str subclass with references of its own.
				message = str.__str__(str(error))
			except BaseException:  # noqa: BLE001 -- even a BaseException raised by __str__ must not mask the failure.
				message = "<exception message unavailable>"

			try:
				traceback = tuple(cls._traceback(error.__traceback__))
			except BaseException:  # noqa:BLE001
				traceback = ()

			return cls(
				typeName=typeName,
				message=message,
				errno=cls._errorCode(error, "errno"),
				winerror=cls._errorCode(error, "winerror"),
				traceback=traceback,
			)
		finally:
			del error

	@override
	def __str__(self) -> str:
		return self.message


@_failureRecord
class StartTimeoutFailure:
	timeout: float

	@override
	def __str__(self) -> str:
		return f"Host startup did not complete within {self.timeout} seconds"


@_failureRecord
class StopTimeoutFailure:
	timeout: float

	@override
	def __str__(self) -> str:
		return f"Host shutdown did not complete within {self.timeout} seconds"


@_failureRecord
class HostReportedStartupFailure:
	reason: str

	@override
	def __str__(self) -> str:
		return f"Host reported a failed launch: {self.reason}"


@_failureRecord
class UnexpectedHostExitFailure:
	exitStatus: int

	@override
	def __str__(self) -> str:
		return f"Host exited unexpectedly with status {self.exitStatus}"


@_failureRecord
class HostShutdownExitFailure:
	exitStatus: int

	@override
	def __str__(self) -> str:
		return f"Host exited with status {self.exitStatus}"


@_failureRecord
class HostUnresponsiveFailure:
	heartbeatInterval: float
	consecutiveHeartbeatMissLimit: int

	@override
	def __str__(self) -> str:
		return "Add-on stopped responding."


@_failureRecord
class ControlConnectionLostFailure:
	exitConfirmGrace: float

	@override
	def __str__(self) -> str:
		return f"Control connection was lost and host exit was not confirmed within {self.exitConfirmGrace} seconds"


class StartupOperation(enum.Enum):
	START_LAUNCH_WORKER = enum.auto()
	START_HOST = enum.auto()
	CREATE_CONNECTION = enum.auto()
	START_CONNECTION_LOOP = enum.auto()
	START_ROOT_LOOKUP_WORKER = enum.auto()
	FETCH_HOST_ROOT = enum.auto()
	START_HEARTBEAT_MONITOR = enum.auto()
	COORDINATE_STARTUP = enum.auto()

	@override
	def __str__(self) -> str:
		match self:
			case self.START_LAUNCH_WORKER:
				return "start host launch worker"
			case self.START_HOST:
				return "start host"
			case self.CREATE_CONNECTION:
				return "create control connection"
			case self.START_CONNECTION_LOOP:
				return "start control connection event loop"
			case self.START_ROOT_LOOKUP_WORKER:
				return "start host root service retrieval worker"
			case self.FETCH_HOST_ROOT:
				return "fetch host root service"
			case self.START_HEARTBEAT_MONITOR:
				return "start heartbeat watcher"
			case self.COORDINATE_STARTUP:
				return "coordinate startup"
			case _:
				assert_never(self)


@_failureRecord
class StartupOperationFailure:
	operation: StartupOperation
	exception: dataclasses.InitVar[BaseException]
	error: ExceptionDiagnostic = dataclasses.field(init=False)

	def __post_init__(self, exception: BaseException) -> None:
		object.__setattr__(self, "error", ExceptionDiagnostic.fromException(exception))

	@override
	def __str__(self) -> str:
		return f"failed to {self.operation}: {self.error}"


class ShutdownOperation(enum.Enum):
	START_CLEANUP_WORKER = enum.auto()
	START_COOPERATIVE_WORKER = enum.auto()
	SEND_SHUTDOWN = enum.auto()
	AWAIT_EXIT = enum.auto()
	COORDINATE_SHUTDOWN = enum.auto()
	TERMINATE_HOST = enum.auto()
	CONFIRM_EXIT = enum.auto()

	@override
	def __str__(self) -> str:
		match self:
			case self.START_CLEANUP_WORKER:
				return "start cleanup worker"
			case self.START_COOPERATIVE_WORKER:
				return "start cooperative shutdown worker"
			case self.SEND_SHUTDOWN:
				return "send host shutdown"
			case self.AWAIT_EXIT:
				return "wait for host exit"
			case self.COORDINATE_SHUTDOWN:
				return "coordinate shutdown"
			case self.TERMINATE_HOST:
				return "terminate host"
			case self.CONFIRM_EXIT:
				return "confirm host exit"
			case _:
				assert_never(self)


@_failureRecord
class ShutdownOperationFailure:
	operation: ShutdownOperation
	exception: dataclasses.InitVar[BaseException]
	error: ExceptionDiagnostic = dataclasses.field(init=False)

	def __post_init__(self, exception: BaseException) -> None:
		object.__setattr__(self, "error", ExceptionDiagnostic.fromException(exception))

	@override
	def __str__(self) -> str:
		return f"failed to {self.operation}: {self.error}"


@_failureRecord
class HostExitObservationFailure:
	exception: dataclasses.InitVar[BaseException]
	error: ExceptionDiagnostic = dataclasses.field(init=False)

	def __post_init__(self, exception: BaseException) -> None:
		object.__setattr__(self, "error", ExceptionDiagnostic.fromException(exception))

	def __str__(self) -> str:
		return f"Control connection was lost and waiting for host exit failed: {self.error}"


type AddonSessionFailure = (
	StartTimeoutFailure
	| StopTimeoutFailure
	| HostReportedStartupFailure
	| UnexpectedHostExitFailure
	| HostShutdownExitFailure
	| HostUnresponsiveFailure
	| ControlConnectionLostFailure
	| ShutdownOperationFailure
	| StartupOperationFailure
	| HostExitObservationFailure
)


class HostLaunchError(RuntimeError):
	"""The host could not be brought to readiness."""

	def __init__(self, cause: AddonSessionFailure | str) -> None:
		if isinstance(cause, str):
			self.failure: AddonSessionFailure | None = None
			message = cause
		else:
			self.failure = cause
			message = f"startup failed: {cause}"
		super().__init__(message)


class HostShutdownError(RuntimeError):
	"""An error occurred shutting down the host."""

	def __init__(self, failure: AddonSessionFailure) -> None:
		self.failure = failure
		super().__init__(f"Shutdown failed: {failure}")


class _DeadlineExpiredError(TimeoutError): ...


class _HeartbeatRequest(NamedTuple):
	id: int
	deadline: float


class AddonSession[HostPipeEnd]:
	"""A single add-on session.

	Owns the host (through a :class:`HostController`), the control connection to it,
	and the lifecycle that takes it from launch to readiness and back down again.
	"""

	def __init__(
		self,
		controller: HostController[HostPipeEnd],
		*,
		exitConfirmGrace: float = _EXIT_CONFIRM_GRACE,
		heartbeatInterval: float = _HEARTBEAT_INTERVAL,
		consecutiveHeartbeatMissLimit: int = _CONSECUTIVE_HEARTBEAT_MISS_LIMIT,
		startTimeout: float = _STARTUP_TIMEOUT,
		stopTimeout: float = _SHUTDOWN_TIMEOUT,
	) -> None:
		"""Initializer.

		:param controller: Starts, watches and stops the host.
			Owned by the session from here on.
		:param exitConfirmGrace: How long to give the host before killing it when the control connection is lost.
			Defaults to :const:`_EXIT_CONFIRM_GRACE`.
		:param heartbeatInterval: How frequently to send heartbeat requests to the host, in seconds.
			Defaults to :const:`_HEARTBEAT_INTERVAL`.
		:param consecutiveHeartbeatMissLimit: The number of heartbeat requests the host may fail to acknowledge on time before being considered unresponsive.
			Defaults to :const:`_CONSECUTIVE_HEARTBEAT_MISS_LIMIT`.
		:param startTimeout: How long, in seconds, to give a starting host to reach readiness.
			Defaults to :const:`_STARTUP_TIMEOUT`.
		:param startTimeout: How long, in seconds, to give a host asked to stop to exit before it is killed.
			Defaults to :const:`_SHUTDOWN_TIMEOUT`.
		:raises ValueError: If ``exitConfirmGrace`` is nonpositive or infinite.
		:raises ValueError: If ``heartbeatInterval`` is nonpositive or infinite.
		:raises ValueError: if ``consecutiveHeartbeatMissLimit`` is nonpositive.
		:raises TypeError: If ``consecutiveHeartbeatMissLimit`` is not an integer.
		:raises ValueError: If ``startTimeout`` is nonpositive or infinite.
		:raises ValueError: If ``stopTimeout`` is nonpositive or infinite.
		"""
		if not 0 < exitConfirmGrace < float("inf"):
			raise ValueError("exitConfirmGrace must be finite and positive")
		if not 0 < heartbeatInterval < float("inf"):
			raise ValueError("heartbeatInterval must be finite and positive")
		if not isinstance(consecutiveHeartbeatMissLimit, int):
			raise TypeError("consecutiveHeartbeatMissLimit must be integral.")
		if not 0 < consecutiveHeartbeatMissLimit:
			raise ValueError("consecutiveHeartbeatMissLimit must be positive.")
		if not 0 < startTimeout < float("inf"):
			raise ValueError("startTimeout must be finite and positive")
		if not 0 < stopTimeout < float("inf"):
			raise ValueError("stopTimeout must be finite and positive")
		self._controller = controller
		self._exitConfirmGrace = exitConfirmGrace
		self._heartbeatInterval = heartbeatInterval
		self._consecutiveHeartbeatMissLimit = consecutiveHeartbeatMissLimit
		# stateChanged and heartbeatCond guard some of the same resources, and have overlapping interests.
		# Make them share the same underlying reentrant lock.
		rLock = threading.RLock()
		self._stateChanged = threading.Condition(rLock)
		self._heartbeatCond = threading.Condition(rLock)
		self._state = SessionState.NEW
		self._failure: AddonSessionFailure | None = None
		self._conn: Connection[CoreRootService, HostRootService] | None = None
		self._hostRoot: HostRootService | None = None
		# Guarded by ``_stateChanged``, so that ``start`` can wait for readiness and failure together.
		self._readinessReported = False
		self._readinessFailure: str | None = None
		self._heartbeatAckId = None
		self._heartbeatSender: threading.Thread | None = None
		self._heartbeatWatcher: threading.Thread | None = None
		self._stopClaimed: bool = False
		self._cleanupClaimed: bool = False
		self._startTimeout = startTimeout
		self._shutdownTimeout = stopTimeout

	@property
	def state(self) -> SessionState:
		"""Where this session is in its lifecycle."""
		return self._state

	@property
	def failure(self) -> AddonSessionFailure | None:
		return self._failure

	@property
	def exitStatus(self) -> int | None:
		"""The host's exit status, or ``None`` if it has not been started or is still running."""
		if not self._controller.started:
			return None
		return self._controller.poll()

	@property
	def hostRoot(self) -> HostRootService:
		"""The host's root service, through which core reaches the add-on's feature components.

		:raises RuntimeError: If the session is not ready.
		"""
		# ``_hostRoot`` is set before the session is ``READY``, and only cleared after it leaves ``READY``,
		# so reading the state first makes this snapshot consistent without holding ``_stateChanged``.
		if (state := self._state) is not SessionState.READY or (hostRoot := self._hostRoot) is None:
			raise RuntimeError(f"Add-on session is not ready (state: {state.name})")
		return hostRoot

	@property
	def name(self) -> str:
		"""A stable name identifying the hosted workload, such as an add-on ID.
		Taken from the host controller's ``name``.
		"""
		return self._controller.name

	@staticmethod
	def _isTransitionValid(old: SessionState, new: SessionState) -> bool:
		"""Whether the lifecycle allows the session to move from ``old`` to ``new``.

		See :class:`SessionState` for the allowed transitions.
		"""
		match old, new:
			case (
				(SessionState.NEW, SessionState.STARTING | SessionState.STOPPED)
				| (SessionState.STARTING, SessionState.READY | SessionState.STOPPING | SessionState.FAILING)
				| (SessionState.READY, SessionState.STOPPING | SessionState.FAILING)
				| (SessionState.STOPPING, SessionState.STOPPED | SessionState.FAILING)
				| (SessionState.FAILING, SessionState.FAILED)
			):
				return True
			case _:
				return False

	def _setState(self, state: SessionState) -> None:
		"""Move the session to ``state``, and wake everything waiting on a state change.

		Every state transition goes through here.
		Must be called with :attr:`_stateChanged` held.
		"""
		if state is self._state:
			return
		assert self._isTransitionValid(self._state, state), (
			f"Cannot transition from {self._state.name} to {state.name}"
		)
		wasReady = self._state is SessionState.READY
		self._state = state
		self._stateChanged.notify_all()
		if wasReady:
			self._heartbeatCond.notify_all()

	def _threadName(self, role: str) -> str:
		return f"ART {role} [{self.name}]"

	def _waitForStartupStep(self, predicate: Callable[[], bool], deadline: float) -> None:
		"""Wait for a startup step using the shared deadline, with ``_stateChanged`` held."""
		if not self._stateChanged.wait_for(predicate, max(0.0, deadline - time.monotonic())):
			raise _DeadlineExpiredError("Host startup timed out")

	def start(self, *, timeout: float | None = None) -> None:
		"""Launch the host and wait for it to signal readiness.

		Blocks until the host is ready and its root service is available, or the session fails.
		Startup is bounded by ``timeout`` or the session-default startup timeout, including when stopped while starting.
		If the session is stopped in the meantime, the host is allowed to finish launching and then stopped.
		A controller still blocked at the deadline is cleaned up when it returns.

		:param timeout: Seconds allowed for launch, readiness and fetching the host's root service,
			or ``None`` to use the configured default.
			Defaults to ``None``.
		:raises ValueError: If ``timeout`` is not ``None``, but is nonpositive or infinite.
		:raises RuntimeError: If the session has already been started.
		:raises HostLaunchError: If the host could not be started, reported a failed launch,
			did not expose its root service, startup timed out, or the session was stopped while starting.
			The session is ``FAILED`` or ``STOPPED`` respectively; a blocked launch is cleaned up later.
			Startup timeouts have a :class:`TimeoutError` as their cause.
		"""
		dbg(f"called with {timeout=} ({self._startTimeout=})")
		timeout = timeout if timeout is not None else self._startTimeout
		if not 0 < timeout < float("inf"):
			raise ValueError("startupTimeout must be finite and positive")
		dbg(f"Using {timeout=}")
		with self._stateChanged:
			if self._state is not SessionState.NEW:
				raise RuntimeError(f"Add-on session has already been started (state: {self._state.name})")
			self._setState(SessionState.STARTING)
		deadline = time.monotonic() + timeout
		try:
			with self._stateChanged:
				try:
					self._conn = self._connectHost(deadline)
				except _DeadlineExpiredError as e:
					self._fail(StartTimeoutFailure(timeout), stopHost=False)
					assert self._failure is not None
					raise HostLaunchError(self._failure) from e
			print("start: Starting control connection service thread...")
			try:
				threading.Thread(
					target=self._serveControlConnection,
					name=self._threadName(self._CONTROL_LOOP_NAME),
					daemon=True,
				).start()
			except Exception as e:
				self._fail(StartupOperationFailure(StartupOperation.START_CONNECTION_LOOP, e))
				assert self._failure is not None
				raise HostLaunchError(self._failure) from e
			self._waitForReady(deadline)
		except HostLaunchError:
			raise
		except Exception as e:
			self._fail(
				StartTimeoutFailure(timeout)
				if isinstance(e, _DeadlineExpiredError)
				else StartupOperationFailure(StartupOperation.COORDINATE_STARTUP, e),
			)
			assert self._failure is not None
			raise HostLaunchError(self._failure) from e

	_HOST_CONNECTER_NAME: Final[str] = "host launch"

	def _connectHost(self, deadline: float) -> Connection[CoreRootService, HostRootService]:
		"""Bound controller startup and connection construction; dispose of a connection that arrives late."""
		outcome: list[Connection[CoreRootService, HostRootService] | tuple[StartupOperation, Exception]] = []

		def connect() -> None:
			try:
				stream = self._controller.start()
			except Exception as e:  # noqa: BLE001 -- pass launch errors back to the starting thread.
				result = (StartupOperation.START_HOST, e)
			else:
				try:
					result = Connection(
						stream,
						CoreRootService(onReady=self._onReady),
						name=CONTROL_CONNECTION_NAME.format(name=self.name),
					)
				except Exception as e:  # noqa: BLE001 -- pass launch errors back to the starting thread.
					result = (StartupOperation.CREATE_CONNECTION, e)
					try:
						stream.close()
					except Exception:
						log.exception("Failed to close control stream")
			with self._stateChanged:
				if self._state in (SessionState.STARTING, SessionState.STOPPING):
					self._cleanupClaimed = False
					outcome.append(result)
					self._stateChanged.notify_all()
					return
			# Timeout won the race. Never publish these resources or terminate a controller
			# concurrently with its start call.
			try:
				self._doCleanup(result if not isinstance(result, tuple) else None)
			finally:
				with self._stateChanged:
					self._cleanupClaimed = False

		with self._stateChanged:
			try:
				self._cleanupClaimed = True
				threading.Thread(
					target=connect,
					name=self._threadName(self._HOST_CONNECTER_NAME),
					daemon=True,
				).start()
			except Exception as e:
				self._cleanupClaimed = False
				self._fail(StartupOperationFailure(StartupOperation.START_LAUNCH_WORKER, e))
				assert self._failure is not None
				raise HostLaunchError(self._failure) from e
			self._waitForStartupStep(lambda: bool(outcome), deadline)
		result = outcome[0]
		if isinstance(result, tuple):
			operation, error = result
			self._fail(StartupOperationFailure(operation, error))
			assert self._failure is not None
			raise HostLaunchError(self._failure) from error
		return result

	_ROOT_FETCHER_NAME: Final[str] = "host root service lookup"

	def _fetchHostRoot(self, deadline: float) -> HostRootService:
		"""Fetch the root off-thread so an unresponsive host cannot hold up startup."""
		outcome: list[HostRootService | Exception] = []
		conn = self._conn
		assert conn is not None

		def fetch() -> None:
			try:
				result = conn.remoteService
			except Exception as e:  # noqa: BLE001 -- pass RPC errors back to the starting thread.
				result = e
			with self._stateChanged:
				if self._state in (SessionState.STARTING, SessionState.STOPPING):
					outcome.append(result)
					self._stateChanged.notify_all()

		with self._stateChanged:
			try:
				threading.Thread(
					target=fetch,
					name=self._threadName(self._ROOT_FETCHER_NAME),
					daemon=True,
				).start()
			except Exception as e:
				self._fail(StartupOperationFailure(StartupOperation.START_ROOT_LOOKUP_WORKER, e))
				assert self._failure is not None
				raise HostLaunchError(self._failure) from e
			self._waitForStartupStep(
				lambda: bool(outcome) or self._state in (SessionState.FAILING, SessionState.FAILED),
				deadline,
			)
			if self._state in (SessionState.FAILING, SessionState.FAILED):
				assert self._failure is not None
				raise HostLaunchError(self._failure)
		result = outcome[0]
		if isinstance(result, Exception):
			# If readiness was reported but the host died before serving the control conection,
			# the connection will be closed, but _onControlConnectionLost may not have finished marking the session as failed.
			# Wait for the session to be marked as FAILED before raising,
			# so the top-most exception explains that this is due to the control connection dying.
			if conn.closed:
				with self._stateChanged:
					self._waitForStartupStep(
						lambda: self._state in (SessionState.FAILING, SessionState.FAILED),
						deadline,
					)
			else:
				self._fail(StartupOperationFailure(StartupOperation.FETCH_HOST_ROOT, result))
			assert self._failure is not None
			raise HostLaunchError(self._failure) from result
		return result

	def _waitForReady(self, deadline: float) -> None:
		"""Wait for readiness and fetch the root service within the startup deadline."""
		print("start: Waiting for a status update...")
		with self._stateChanged:
			# Not woken by a stop: the host must be left to finish launching before it is stopped.
			self._waitForStartupStep(
				lambda: self._readinessReported or self._state in (SessionState.FAILING, SessionState.FAILED),
				deadline,
			)
			state = self._state
			failure = self._readinessFailure
			print(f"start: Got {state=} and {failure=}")
		if state in (SessionState.STARTING, SessionState.STOPPING) and failure is None:
			# A host that cannot expose its root service has failed to launch,
			# and fetching it here means ``hostRoot`` never makes a round trip to the host.
			# It is a round trip, so happens without ``_stateChanged`` held.
			print("start: Fetching host root service...")
			hostRoot = self._fetchHostRoot(deadline)
			print("start: Got host root service")
			with self._stateChanged:
				if self._state in (SessionState.STARTING, SessionState.STOPPING):
					self._hostRoot = hostRoot
				# The session may have been stopped, or failed, during the round trip.
				if (state := self._state) is SessionState.STARTING:
					try:
						self._startWatchdog()
					except Exception as e:
						self._fail(StartupOperationFailure(StartupOperation.START_HEARTBEAT_MONITOR, e))
						assert self._failure is not None
						raise HostLaunchError(self._failure) from e
					print("start: Started successfully")
					self._setState(SessionState.READY)
					log.debug("ART add-on session is ready")
					return
		# Stopping the host blocks this thread,
		# but we are interested in state changes in the meantime,
		# such as if a failure is detected during shutdown.
		# Thus, we act on a request to stop without ``_stateChanged`` held.
		if state in (SessionState.FAILING, SessionState.FAILED):
			assert self._failure is not None
			raise HostLaunchError(self._failure)
		if failure is not None:
			self._fail(HostReportedStartupFailure(failure))
			assert self._failure is not None
			raise HostLaunchError(self._failure)
		# The session was stopped while starting, and ``stop`` is waiting for this thread to stop the host.
		self._stopHost()
		with self._stateChanged:
			if self._state in (SessionState.FAILING, SessionState.FAILED):
				assert self._failure is not None
				raise HostLaunchError(self._failure)
		raise HostLaunchError("Add-on session was stopped while starting")

	def _onReady(self, failure: str | None) -> None:
		"""Receive the outcome of the host's readiness signal.

		Runs on the control connection's serving thread, so only records the outcome.
		"""
		with self._stateChanged:
			print(f"onReady: _onReady({failure=})")
			self._readinessFailure = failure
			self._readinessReported = True
			self._stateChanged.notify_all()

	_CONTROL_LOOP_NAME: Final[str] = "control connection event loop"

	def _serveControlConnection(self) -> None:
		try:
			assert self._conn is not None
			print("serveControlConnection: Serving control connection...")
			self._conn.eventLoop()
		finally:
			print("serveControlConnection: Control connection exhausted")
			self._onControlConnectionLost()

	def _onControlConnectionLost(self) -> None:
		"""Work out why the control connection closed, and fail the session if core did not close it."""
		# Whether loss of connection should be ignored due to being expected or unactionable.
		shouldIgnore = lambda: self._stopClaimed or self._state is SessionState.FAILING or self._state.isFinal
		print("_onControlConnectionLost: determining reason...")
		with self._stateChanged:
			if shouldIgnore():
				# Core closed the connection itself, so the host stopping is expected.
				print(
					f"_onControlConnectionLost: expected loss of control connection ({self._state=}, {self._readinessReported=})",
				)
				return
		try:
			exitStatus = self._controller.wait(self._exitConfirmGrace)
		except Exception as e:  # noqa: BLE001
			with self._stateChanged:
				if not shouldIgnore():
					self._fail(HostExitObservationFailure(e))
				return
		with self._stateChanged:
			if shouldIgnore():
				return
			if exitStatus is None:
				self._fail(ControlConnectionLostFailure(self._exitConfirmGrace))
			else:
				self._fail(UnexpectedHostExitFailure(exitStatus))

	def _startWatchdog(self) -> None:
		dbg("Creating request queue...")
		send = queue.Queue[_HeartbeatRequest](maxsize=self._consecutiveHeartbeatMissLimit)
		dbg("Creating heartbeat watcher and server...")
		self._heartbeatWatcher = watcher = threading.Thread(
			target=self._watchHeartbeats,
			args=(send,),
			daemon=True,
			name=self._threadName(self._HEARTBEAT_WATCHER_NAME),
		)
		self._heartbeatSender = sender = threading.Thread(
			target=self._sendHeartbeats,
			args=(send,),
			daemon=True,
			name=self._threadName(self._HEARTBEAT_SENDER_NAME),
		)
		dbg("Starting watchdog threads...")
		watcher.start()
		sender.start()

	_HEARTBEAT_WATCHER_NAME: Final[str] = "heartbeat watchdog"

	def _watchHeartbeats(self, send: queue.Queue[_HeartbeatRequest]) -> None:
		dbg("Entering")
		idGen = itertools.count()
		missed = 0
		fail = lambda: self._fail(
			HostUnresponsiveFailure(self._heartbeatInterval, self._consecutiveHeartbeatMissLimit),
		)
		try:
			with self._heartbeatCond:
				if self._state is not SessionState.READY:
					dbg(f"Exiting early as state is {self._state.name}")
					return
				while True:
					id = next(idGen)
					deadline = time.monotonic() + self._heartbeatInterval
					dbg(f"Sending heartbead request with {id=} and {deadline=}")
					try:
						send.put_nowait(_HeartbeatRequest(id=id, deadline=deadline))
					except queue.Full:
						dbg("Queue full, failing")
						fail()
						break
					now = time.monotonic()
					timeout = max(0, deadline - now)
					dbg(f"Waiting for {timeout} ({now=})")
					self._heartbeatCond.wait_for(
						lambda id=id: self._heartbeatAckId == id or self._state is not SessionState.READY,
						timeout=timeout,
					)
					dbg(f"Woke at {time.monotonic()}")
					if self._state is not SessionState.READY:
						dbg(f"exiting as state is {self._state.name}")
						break
					if self._heartbeatAckId != id:
						dbg(f"want {id}, got {self._heartbeatAckId}. Incrementing missed from {missed}")
						missed += 1
						if missed >= self._consecutiveHeartbeatMissLimit:
							dbg(f"{missed=} >= {self._consecutiveHeartbeatMissLimit=}, failing")
							fail()
							break
					else:
						dbg("resetting missed to 0")
						missed = 0
					now = time.monotonic()
					timeout = max(0, deadline - now)
					dbg(f"Waiting for {timeout} ({now=})")
					if self._heartbeatCond.wait_for(
						lambda: self._state is not SessionState.READY,
						timeout=timeout,
					):
						dbg(f"exiting as state is {self._state.name}")
						break
		finally:
			dbg("Shutting down send queue")
			send.shutdown(immediate=True)

	_HEARTBEAT_SENDER_NAME: Final[str] = "heartbeat sender"

	def _sendHeartbeats(self, send: queue.Queue[_HeartbeatRequest]) -> None:
		dbg("entering")
		while True:
			dbg("Waiting for request")
			try:
				request = send.get()
			except queue.ShutDown:
				dbg("Queue shutdown, exiting")
				break
			dbg(f"got {request=}")
			if request.deadline <= (now := time.monotonic()):
				dbg(f"{request.deadline=} <= {now=}, dropping")
				continue
			dbg("Creating and sending ping")
			if (conn := self._conn) is None or (rawConn := conn._conn) is None:
				break
			try:
				req = rawConn.async_request(rpyc.core.consts.HANDLE_PING, request.id)
			except EOFError:
				break
			# RPyC teardown can release the send lock before the sender releases it again.
			except RuntimeError:
				if rawConn.closed:
					break
				raise
			req.add_callback(self._heartbeatCallbackFactory(request))
		dbg("done")

	def _heartbeatCallbackFactory(
		self,
		request: _HeartbeatRequest,
	) -> Callable[[rpyc.core.async_.AsyncResult], None]:
		def callback(res: rpyc.core.async_.AsyncResult) -> None:
			dbg("entering")
			dbg(f"Checking prereqs ({request=}, {res=}")
			if res.ready and not res.error and type(value := res.value) is int:
				with self._heartbeatCond:
					if (
						self._state is SessionState.READY
						and time.monotonic() < request.deadline
						and value == request.id
					):
						dbg("prereqs met, setting heartbeatAckId and notifying heartbeatCond")
						self._heartbeatAckId = request.id
						self._heartbeatCond.notify_all()
			dbg("done")

		return callback

	def stop(self, *, timeout: float | None = None) -> None:
		"""Stop the session and its host.

		Blocks until the session is ``STOPPED`` or ``FAILED``.
		A session that is still starting has its host left to finish launching before it is stopped,
		so this must not be called on the control connection's serving thread.

		Safe to call more than once, and on a session that failed or was never started.
		A failed session stays ``FAILED``; any other session becomes ``STOPPED``,
		unless it fails while shutting down.

		:param timeout: How long, in seconds, to wait for the host to exit cooperatively before killing it,
			or ``None`` to use the configured default.
			Defaults to ``None``.
		:raises ValueError: If ``timeout`` is not ``None``, but is nonpositive or infinite.
		"""
		if timeout is not None and not 0 < timeout < float("inf"):
			raise ValueError("timeout must be finite and positive")
		with self._stateChanged:
			match self._state:
				case SessionState.NEW | SessionState.STOPPED | SessionState.FAILING | SessionState.FAILED:
					if self._state is SessionState.NEW:
						self._setState(SessionState.STOPPED)
					return
				case SessionState.STARTING | SessionState.READY | SessionState.STOPPING:
					oldState = self._state
					if self._state is not SessionState.STOPPING:
						# ``start`` stops the host if ``state`` is ``STOPPING`` when launch has finished.
						if timeout is not None:
							self._shutdownTimeout = timeout
						self._setState(SessionState.STOPPING)
					if oldState is not SessionState.READY:
						self._stateChanged.wait_for(
							lambda: self._state.isFinal or self._state is SessionState.FAILING,
						)
		if oldState is SessionState.READY:
			self._stopHost()
		with self._stateChanged:
			match self._state:
				case SessionState.STOPPED:
					return
				case SessionState.FAILING | SessionState.FAILED:
					assert self._failure is not None
					raise HostShutdownError(self._failure)
				case _ as unreachable:
					assert False, f"{unreachable} should not be possible, logic error?"

	def retryCleanup(self) -> bool:
		with self._stateChanged:
			if self._state is not SessionState.FAILING or self._cleanupClaimed:
				raise RuntimeError("Session is ineligible for cleanup retry")
			self._stopClaimed = self._cleanupClaimed = True
			self._hostRoot = None
			conn, self._conn = self._conn, None
		try:
			self._doCleanup(conn)
		finally:
			with self._stateChanged:
				self._cleanupClaimed = False
				succeded = self._state is SessionState.FAILED
		return succeded

	def _fail(self, reason: AddonSessionFailure, *, stopHost: bool = True) -> None:
		"""Mark the session as failed, and stop the host.

		Only the first failure is recorded.

		:param reason: Why the session failed.
		:param stopHost: False when a blocked launch must clean up its own resources later.
		"""
		with self._stateChanged:
			if self._state.isFinal or self._state is SessionState.FAILING:
				return
			log.warning(f"ART add-on session failed: {reason}")
			self._failure = reason
			if stopHost:
				self._cleanupClaimed = True
			self._setState(SessionState.FAILING)
		if stopHost:
			self._stopHost()

	def _stopHost(self) -> None:
		"""Close the control connection, then stop the host.

		Closing the connection first lets a healthy host see end-of-file and exit by itself.
		"""
		with self._stateChanged:
			if not self._stopClaimed:
				self._stopClaimed = True
				self._cleanupClaimed = True
				try:
					threading.Thread(
						target=self._doShutdown,
						args=(self._shutdownTimeout,),
						daemon=True,
						name=self._threadName(self._SHUTDOWN_NAME),
					).start()
				except Exception as e:
					log.exception("Failed to start shutdown worker")
					self._fail(
						ShutdownOperationFailure(ShutdownOperation.START_CLEANUP_WORKER, e),
						stopHost=False,
					)
					self._stopClaimed = False
					self._cleanupClaimed = False
			self._stateChanged.wait_for(lambda: self._state.isFinal or self._state is SessionState.FAILING)

	_COOP_SHUTDOWN_NAME: Final[str] = "cooperative shutdown"

	def _doCooperativeShutdown(
		self,
		hostRoot: HostRootService,
		conn: Connection[CoreRootService, HostRootService],
		deadline: float,
		result: list[ShutdownOperationFailure | int | None],
	) -> None:
		outcome: ShutdownOperationFailure | int | None = None
		try:
			rpyc.async_(hostRoot.shutdown)()
		except Exception as e:  # noqa: BLE001
			if not conn.closed:
				outcome = ShutdownOperationFailure(ShutdownOperation.SEND_SHUTDOWN, e)
		if outcome is None:
			try:
				outcome = self._controller.wait(max(0, deadline - time.monotonic()))
			except Exception as error:  # noqa: BLE001
				outcome = ShutdownOperationFailure(ShutdownOperation.AWAIT_EXIT, error)
		with self._stateChanged:
			if self._state is SessionState.STOPPING:
				result.append(outcome)
				self._stateChanged.notify_all()

	def _attemptCooperativeShutdown(
		self,
		hostRoot: HostRootService | None,
		conn: Connection[CoreRootService, HostRootService] | None,
		timeout: float,
	) -> None:
		"""Must be called with ``_stateChanged`` acquired."""
		if self._state is not SessionState.STOPPING or hostRoot is None or conn is None:
			return

		resultContainer: list[ShutdownOperationFailure | int | None] = []
		deadline = time.monotonic() + timeout
		try:
			threading.Thread(
				target=self._doCooperativeShutdown,
				args=(hostRoot, conn, deadline, resultContainer),
				daemon=True,
				name=self._threadName(self._COOP_SHUTDOWN_NAME),
			).start()
		except Exception as e:  # noqa: BLE001
			log.debugWarning("Failed to start cooperative shutdown", exc_info=True)
			self._fail(
				ShutdownOperationFailure(ShutdownOperation.START_COOPERATIVE_WORKER, e),
				stopHost=False,
			)
			return

		self._stateChanged.wait_for(
			lambda: resultContainer or self._state is not SessionState.STOPPING,
			timeout=max(0, deadline - time.monotonic()),
		)
		if self._state is not SessionState.STOPPING:
			return
		result = resultContainer[0] if len(resultContainer) > 0 else None
		if result is None or isinstance(result, ShutdownOperationFailure):
			try:
				if (exitStatus := self._controller.poll()) is not None:
					result = exitStatus
			except Exception as e:
				log.exception("Unable to poll host controller")
				if result is None:
					result = ShutdownOperationFailure(ShutdownOperation.CONFIRM_EXIT, e)
		if isinstance(result, ShutdownOperationFailure):
			self._fail(result, stopHost=False)
		elif result is None:
			self._fail(StopTimeoutFailure(timeout), stopHost=False)
		elif result != 0:
			self._fail(HostShutdownExitFailure(result), stopHost=False)
		else:
			self._setState(SessionState.STOPPED)

	def _doCleanup(self, conn: Connection[CoreRootService, HostRootService] | None) -> None:
		try:
			if self._controller.started:
				try:
					self._controller.terminate()
				except Exception as exc:  # noqa: BLE001
					log.debugWarning("Host termination failed", exc_info=True)
					self._fail(
						ShutdownOperationFailure(ShutdownOperation.TERMINATE_HOST, exc),
						stopHost=False,
					)

			try:
				if not self._controller.started or self._controller.poll() is not None:
					with self._stateChanged:
						if self._state is SessionState.FAILING:
							self._setState(SessionState.FAILED)
						elif self._state is SessionState.STOPPING:
							self._setState(SessionState.STOPPED)
			except Exception as e:
				log.exception("Unable to poll host controller")
				self._fail(ShutdownOperationFailure(ShutdownOperation.CONFIRM_EXIT, e), stopHost=False)
		finally:
			if conn is not None and not conn.closed:
				try:
					conn.close()
				except Exception:
					log.exception("Failed to close ART control connection")

	_SHUTDOWN_NAME: Final[str] = "shutdown"

	def _doShutdown(self, timeout: float) -> None:
		conn: Connection[CoreRootService, HostRootService] | None = None
		hostRoot: HostRootService | None = None
		try:
			with self._stateChanged:
				conn, self._conn = self._conn, None
				hostRoot, self._hostRoot = self._hostRoot, None
				self._attemptCooperativeShutdown(hostRoot, conn, timeout)
		except Exception as e:  # noqa: BLE001
			log.debugWarning("Cooperative shutdown coordination failed", exc_info=True)
			self._fail(ShutdownOperationFailure(ShutdownOperation.COORDINATE_SHUTDOWN, e), stopHost=False)
		finally:
			try:
				self._doCleanup(conn)
			finally:
				with self._stateChanged:
					self._cleanupClaimed = False
