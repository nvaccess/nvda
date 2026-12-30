# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Manage the lifecycle of a single add-on session from core.

An :class:`AddonSession` launches the host, monitors it over the control connection
and shuts it down. If the session fails, it records the first failure for later inspection.
"""

from __future__ import annotations

import dataclasses
import enum
import itertools
import queue
import threading
import time
import types
from typing import TYPE_CHECKING, Final, NamedTuple, Self, TypeIs, assert_never, dataclass_transform, override

import rpyc
import rpyc.core.consts

from ..transport import Connection
from .loggerAdapter import getLogger
from .rootService import CoreRootService

if TYPE_CHECKING:
	from collections.abc import Callable, Generator

	from ..host.rootService import HostRootService
	from .hostController import HostController

#: Name of core's end of the control connection, used in logging.
CONTROL_CONNECTION_NAME: Final[str] = "core control connection [{name}]"
#: Seconds to wait for an exit status after losing the control connection.
_EXIT_CONFIRM_GRACE: Final[float] = 1.0
#: Maximum time from launch to a usable host root service, in seconds.
_STARTUP_TIMEOUT: Final[float] = 30.0
#: How frequently to send a heartbeat request to the host, in seconds.
_HEARTBEAT_INTERVAL: Final[float] = 5.0
#: Consecutive missed replies that cause a session to fail.
_CONSECUTIVE_HEARTBEAT_MISS_LIMIT: Final[int] = 3
#: Seconds allowed for cooperative shutdown before core attempts to terminate the host.
_SHUTDOWN_TIMEOUT: Final[float] = 3.0


def _isLocalException(value: object) -> TypeIs[Exception]:
	# isinstance can trigger a remote __class__ lookup on an RPyC netref.
	return issubclass(type(value), Exception)


class TracebackLocation(NamedTuple):
	"""The source location of one traceback entry, without a reference to its frame."""

	filename: str
	qualname: str
	"""The qualified name of the code executing in the frame."""
	lineno: int

	@classmethod
	def fromTraceback(cls, traceback: types.TracebackType) -> Self:
		"""Capture one entry in a traceback.

		:param traceback: The entry to inspect.
		:returns: The file, qualified name and line number for this entry.
		"""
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
	"""Details of an exception that are safe to keep for the lifetime of the session.

	Use ``fromException`` to capture diagnostics without retaining the exception,
	its traceback, or objects reachable through its arguments or attributes.
	"""

	typeName: str
	message: str
	errno: int | None = None
	winerror: int | None = None
	traceback: tuple[TracebackLocation, ...] = ()
	"""Locations from the outermost call to the point of failure, empty if unavailable."""

	@staticmethod
	def _errorCode(error: BaseException, name: str) -> int | None:
		"""Read an error code without retaining objects supplied by the exception.

		:param error: The exception to inspect.
		:param name: The attribute containing the code.
		:returns: The code, or ``None`` if the attribute is unavailable or isn't a plain integer.
		"""
		try:
			value = getattr(error, name, None)
		except BaseException:  # noqa: BLE001 -- exception attributes may themselves raise.
			return None
		return value if type(value) is int else None

	@staticmethod
	def _traceback(traceback: types.TracebackType | None) -> Generator[TracebackLocation]:
		"""Walk the traceback iteratively so even a recursion error can be recorded.

		:param traceback: The first traceback entry, or ``None`` if the exception was never raised.
		:yields: Each source location in traceback order.
		"""
		try:
			while type(traceback) is types.TracebackType:
				yield TracebackLocation.fromTraceback(traceback)
				traceback = traceback.tb_next
		finally:
			del traceback

	@classmethod
	def fromException(cls, error: BaseException) -> Self:
		"""Capture as much of the original failure as the exception makes available.

		:param error: The exception to describe.
		:returns: A snapshot with placeholders for an unreadable type name or message.
			Unavailable error codes and tracebacks are left out.
		"""
		try:
			# Even reading the exception's type name can run user code.
			# Collect each detail independently so a broken attribute only costs us that detail.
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
			except BaseException:  # noqa: BLE001 -- discard partial tracebacks if any entry is unreadable.
				traceback = ()

			return cls(
				typeName=typeName,
				message=message,
				errno=cls._errorCode(error, "errno"),
				winerror=cls._errorCode(error, "winerror"),
				traceback=traceback,
			)
		finally:
			# The traceback can lead back to this frame and keep the exception alive in a cycle.
			del error

	@override
	def __str__(self) -> str:
		""":returns: The exception message without its type or traceback."""
		return self.message


@dataclass_transform(frozen_default=True, slots_default=True)
def _failureRecord(cls: type[object]) -> object:
	"""Give all session failure records the same dataclass options.

	:param cls: The class describing a failure.
	:returns: A frozen, slotted dataclass.
	"""
	return dataclasses.dataclass(cls, frozen=True, slots=True)


@_failureRecord
class StartTimeoutFailure:
	"""Startup timed out before core could obtain the host's root service."""

	timeout: float
	"""Seconds allowed for all stages of startup combined."""

	@override
	def __str__(self) -> str:
		""":returns: A startup timeout message including the time allowed."""
		return f"Host startup did not complete within {self.timeout} seconds"


@_failureRecord
class StopTimeoutFailure:
	"""Core could not confirm host exit within the time allowed for cooperative shutdown."""

	timeout: float
	"""Seconds allowed for the shutdown request and the wait for exit combined."""

	@override
	def __str__(self) -> str:
		""":returns: A shutdown timeout message including the time allowed."""
		return f"Host shutdown did not complete within {self.timeout} seconds"


@_failureRecord
class HostReportedStartupFailure:
	"""The host reported a launch error in its readiness signal."""

	reason: str

	@override
	def __str__(self) -> str:
		""":returns: The launch failure message with the host's explanation."""
		return f"Host reported a failed launch: {self.reason}"


@_failureRecord
class UnexpectedHostExitFailure:
	"""The host exited before core began shutting it down, even if its exit status was zero."""

	exitStatus: int

	@override
	def __str__(self) -> str:
		""":returns: An unexpected exit message including the host's exit status."""
		return f"Host exited unexpectedly with status {self.exitStatus}"


@_failureRecord
class HostShutdownExitFailure:
	"""The host exited with a non-zero status during cooperative shutdown."""

	exitStatus: int

	@override
	def __str__(self) -> str:
		""":returns: A shutdown failure message including the host's exit status."""
		return f"Host exited with status {self.exitStatus}"


@_failureRecord
class HostUnresponsiveFailure:
	"""The host missed too many consecutive heartbeat deadlines."""

	heartbeatInterval: float
	"""Seconds allowed for each reply."""
	consecutiveHeartbeatMissLimit: int
	"""How many replies in a row the host missed."""

	@override
	def __str__(self) -> str:
		""":returns: A brief description without the heartbeat settings."""
		return "Add-on stopped responding."


@_failureRecord
class ControlConnectionLostFailure:
	"""The control connection closed and core could not confirm host exit within the grace period."""

	exitConfirmGrace: float
	"""Seconds core waited for an exit status."""

	@override
	def __str__(self) -> str:
		""":returns: A connection loss message including the grace period."""
		return f"Control connection was lost and host exit was not confirmed within {self.exitConfirmGrace} seconds"


class StartupOperation(enum.Enum):
	"""The step at which an exception interrupted startup."""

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
		""":returns: The action core attempted, for use after ``failed to``."""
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
	"""An exception prevented core from completing a startup operation."""

	operation: StartupOperation
	exception: dataclasses.InitVar[BaseException]
	error: ExceptionDiagnostic = dataclasses.field(init=False)

	def __post_init__(self, exception: BaseException) -> None:
		"""Keep only a diagnostic snapshot in the frozen record.

		:param exception: The exception raised by the startup operation.
		"""
		object.__setattr__(self, "error", ExceptionDiagnostic.fromException(exception))

	@override
	def __str__(self) -> str:
		""":returns: The failed startup operation and the exception message."""
		return f"failed to {self.operation}: {self.error}"


class ShutdownOperation(enum.Enum):
	"""The step at which an exception interrupted shutdown or cleanup."""

	START_CLEANUP_WORKER = enum.auto()
	START_COOPERATIVE_WORKER = enum.auto()
	SEND_SHUTDOWN = enum.auto()
	AWAIT_EXIT = enum.auto()
	COORDINATE_SHUTDOWN = enum.auto()
	TERMINATE_HOST = enum.auto()
	CONFIRM_EXIT = enum.auto()

	@override
	def __str__(self) -> str:
		""":returns: The action core attempted, for use after ``failed to``."""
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
	"""An exception prevented core from completing a shutdown operation."""

	operation: ShutdownOperation
	exception: dataclasses.InitVar[BaseException]
	error: ExceptionDiagnostic = dataclasses.field(init=False)

	def __post_init__(self, exception: BaseException) -> None:
		"""Keep only a diagnostic snapshot in the frozen record.

		:param exception: The exception raised by the shutdown operation.
		"""
		object.__setattr__(self, "error", ExceptionDiagnostic.fromException(exception))

	@override
	def __str__(self) -> str:
		""":returns: The failed shutdown operation and the exception message."""
		return f"failed to {self.operation}: {self.error}"


@_failureRecord
class HostExitObservationFailure:
	"""Core lost the control connection and could not determine whether the host exited."""

	exception: dataclasses.InitVar[BaseException]
	error: ExceptionDiagnostic = dataclasses.field(init=False)

	def __post_init__(self, exception: BaseException) -> None:
		"""Keep only a diagnostic snapshot in the frozen record.

		:param exception: The exception raised while waiting for the host to exit.
		"""
		object.__setattr__(self, "error", ExceptionDiagnostic.fromException(exception))

	@override
	def __str__(self) -> str:
		""":returns: The connection loss and the error encountered while waiting for exit."""
		return f"Control connection was lost and waiting for host exit failed: {self.error}"


@_failureRecord
class InvalidHostRootServiceFailure:
	"""The host responded to a request for its root service, but the returned object was invalid."""

	@override
	def __str__(self) -> str:
		return "host did not provide a valid root service"


#: The possible causes of a session entering ``FAILING``.
type AddonSessionFailure = (
	StartupOperationFailure
	| HostReportedStartupFailure
	| InvalidHostRootServiceFailure
	| StartTimeoutFailure
	| HostUnresponsiveFailure
	| ControlConnectionLostFailure
	| UnexpectedHostExitFailure
	| ShutdownOperationFailure
	| HostShutdownExitFailure
	| HostExitObservationFailure
	| StopTimeoutFailure
)


class HostLaunchError(RuntimeError):
	"""The host could not be brought to readiness."""

	def __init__(self, cause: AddonSessionFailure | str) -> None:
		"""Describe why startup ended before the session became ready.

		:param cause: The recorded failure, or a message if the session stopped normally during startup.
			In the latter case, ``failure`` is ``None``.
		"""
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
		"""Report the failure to a caller waiting for the session to stop.

		:param failure: The first failure recorded by the session, which may have occurred during startup.
		"""
		self.failure = failure
		super().__init__(f"Shutdown failed: {failure}")


class _DeadlineExpiredError(TimeoutError):
	"""A startup wait exhausted the shared deadline, distinct from a timeout raised by the host."""


class _HeartbeatRequest(NamedTuple):
	"""A ping that the host must echo before the watchdog's deadline."""

	id: int
	"""Sequence number echoed by the host."""
	deadline: float
	"""Time on the monotonic clock at which a reply becomes too late to count."""


class SessionState(enum.Enum):
	"""Where an add-on session is in its lifecycle.

	A healthy session moves through ``NEW``, ``STARTING``, ``READY``, ``STOPPING`` and ``STOPPED`` in order.
	Stopping during startup takes the session straight from ``STARTING`` to ``STOPPING``.
	Stopping before startup takes it straight from ``NEW`` to ``STOPPED``.

	A failure during ``STARTING``, ``READY`` or ``STOPPING`` moves the session to ``FAILING``.
	It remains there until core confirms that the host has exited or never started.
	``STOPPED`` and ``FAILED`` are final.
	"""

	NEW = enum.auto()
	"""Constructed, but not yet started."""
	STARTING = enum.auto()
	"""Core is launching the host, waiting for readiness or fetching the host's root service."""
	READY = enum.auto()
	"""The host's root service is available and heartbeat monitoring has started."""
	STOPPING = enum.auto()
	"""Core has requested a stop. The host may still be starting."""
	STOPPED = enum.auto()
	"""The session was stopped. Final."""
	FAILING = enum.auto()
	"""Core has recorded a failure and has yet to confirm that the host is no longer running."""
	FAILED = enum.auto()
	"""The session failed and core has confirmed that the host is no longer running. Final."""

	@property
	def isFinal(self) -> bool:
		"""Whether the session can no longer change state."""
		return self is SessionState.STOPPED or self is SessionState.FAILED


class AddonSession[HostPipeEnd]:
	"""Manage one add-on host and its control connection.

	Call :meth:`start` once, use :attr:`hostRoot` while the session is ready, then call :meth:`stop`.
	The session monitors the host in the background and records the first failure in :attr:`failure`.
	Callers can observe the failure before cleanup finishes. See :class:`SessionState` for the transitions.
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
		"""Take ownership of the host controller and create a session in ``NEW``.

		:param controller: An unstarted controller that will launch, monitor and stop the host.
		:param exitConfirmGrace: Seconds to wait for an exit status after losing the control connection.
			Defaults to :const:`_EXIT_CONFIRM_GRACE`.
		:param heartbeatInterval: Seconds between heartbeat requests and the time allowed for each reply.
			Defaults to :const:`_HEARTBEAT_INTERVAL`.
		:param consecutiveHeartbeatMissLimit: How many replies in a row the host must miss before core considers it unresponsive.
			Defaults to :const:`_CONSECUTIVE_HEARTBEAT_MISS_LIMIT`.
		:param startTimeout: Seconds allowed for startup, including retrieval of the host's root service.
			Defaults to :const:`_STARTUP_TIMEOUT`.
		:param stopTimeout: Seconds allowed for cooperative shutdown before core tries to terminate the host.
			Defaults to :const:`_SHUTDOWN_TIMEOUT`.
		:raises ValueError: If any duration is non-positive or greater than threading.TIMEOUT_MAX,
			or ``consecutiveHeartbeatMissLimit`` is non-positive.
		:raises TypeError: If ``consecutiveHeartbeatMissLimit`` is not an integer.
		"""
		if not 0 < exitConfirmGrace <= threading.TIMEOUT_MAX:
			raise ValueError("exitConfirmGrace must be positive and no more than threading.TIMEOUT_MAX")
		if not 0 < heartbeatInterval <= threading.TIMEOUT_MAX:
			raise ValueError("heartbeatInterval must be positive and no more than threading.TIMEOUT_MAX")
		if not isinstance(consecutiveHeartbeatMissLimit, int):
			raise TypeError("consecutiveHeartbeatMissLimit must be integral.")
		if not 0 < consecutiveHeartbeatMissLimit:
			raise ValueError("consecutiveHeartbeatMissLimit must be positive.")
		if not 0 < startTimeout <= threading.TIMEOUT_MAX:
			raise ValueError("startTimeout must be positive and no more than threading.TIMEOUT_MAX")
		if not 0 < stopTimeout <= threading.TIMEOUT_MAX:
			raise ValueError("stopTimeout must be positive and no more than threading.TIMEOUT_MAX")

		self._controller = controller
		self._log = getLogger(controller.name)
		self._exitConfirmGrace: Final[float] = exitConfirmGrace
		self._heartbeatInterval: Final[float] = heartbeatInterval
		self._consecutiveHeartbeatMissLimit: Final[int] = consecutiveHeartbeatMissLimit
		self._startTimeout = startTimeout
		self._shutdownTimeout = stopTimeout

		self._heartbeatSender: threading.Thread | None = None
		self._heartbeatWatcher: threading.Thread | None = None

		# Both conditions protect the session state. Separate waiters so connection loss wakes only the
		# watchdog. The shared lock allows a failure to change state under either condition.
		rLock = threading.RLock()
		self._stateChanged = threading.Condition(rLock)
		self._heartbeatCond = threading.Condition(rLock)
		# The following attributes must only be set or unset with the lock held.
		self._conn: Connection[CoreRootService, HostRootService] | None = None
		self._hostRoot: HostRootService | None = None
		# The remaining attributes must only be updated with the lock held.
		self._state = SessionState.NEW
		self._failure: AddonSessionFailure | None = None
		# A successful readiness signal carries None, so the payload alone can't tell us if it arrived.
		self._readinessReported = False
		self._readinessFailure: str | None = None
		self._heartbeatAckId: int | None = None
		self._controlConnectionLost: bool = False
		# A stop requested during startup sets STOPPING before anyone takes charge of stopping the host.
		# Once claimed, the shutdown path also takes responsibility for detecting host exit.
		self._stopClaimed: bool = False
		# Exclude retries while a worker owns cleanup, including a launch worker that might return late.
		self._cleanupClaimed: bool = False

	@property
	def state(self) -> SessionState:
		"""Where this session is in its lifecycle."""
		return self._state

	@property
	def failure(self) -> AddonSessionFailure | None:
		"""The first failure recorded by the session, or ``None`` if it hasn't failed."""
		return self._failure

	@property
	def exitStatus(self) -> int | None:
		"""The host's exit status, or ``None`` if it has not been started or is still running."""
		if not self._controller.started:
			return None
		return self._controller.poll()

	@property
	def hostRoot(self) -> HostRootService:
		"""The cached host root service through which core reaches the add-on's feature components.

		Accessing this property makes no call to the host. The session can stop or fail after retrieval.

		:raises RuntimeError: If the session isn't ready or shutdown has already cleared the service.
		"""
		# Shutdown can clear the service between these two reads. Keep a local reference once we have it.
		if (state := self._state) is not SessionState.READY or (hostRoot := self._hostRoot) is None:
			raise RuntimeError(f"Add-on session is not ready (state: {state.name})")
		return hostRoot

	@property
	def name(self) -> str:
		"""The controller's stable name for the hosted workload, such as an add-on ID."""
		return self._controller.name

	@staticmethod
	def _isTransitionValid(old: SessionState, new: SessionState) -> bool:
		"""Check a proposed transition against the lifecycle described by :class:`SessionState`.

		:param old: The current state.
		:param new: The proposed state.
		:returns: Whether the session can move directly from ``old`` to ``new``.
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
		"""Change the session state and notify waiters, including the watchdog when leaving ``READY``.

		The caller must hold the lock shared by both conditions.

		:param state: The new state. Setting the current state again has no effect.
		:raises AssertionError: If the transition is invalid.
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
		"""Identify a session worker in logs and thread dumps.

		:param role: The work the thread performs.
		:returns: A thread name including the role and the session name.
		"""
		return f"ART {role} [{self.name}]"

	def _waitForStartupStep(self, predicate: Callable[[], bool], deadline: float) -> None:
		"""Wait for a startup step using the time left after earlier steps.

		The caller must hold ``_stateChanged``. The wait releases it and reacquires it before returning.

		:param predicate: Called under the lock to check whether the wait can end.
		:param deadline: The shared startup deadline on the monotonic clock.
		:raises _DeadlineExpiredError: If the predicate is still false when the wait expires.
		"""
		if not self._stateChanged.wait_for(predicate, max(0.0, deadline - time.monotonic())):
			raise _DeadlineExpiredError("Host startup timed out")

	def start(self, *, timeout: float | None = None) -> None:
		"""Launch the host, fetch its root service and start heartbeat monitoring.

		Only a ``NEW`` session can start. On success the session reaches ``READY``.
		If :meth:`stop` is called during startup, this thread finishes launching the host
		and shuts it down without entering ``READY``. Shutdown has its own timeout.

		A failure wakes callers as soon as the session enters ``FAILING``.
		If launch is still blocked when startup times out, the launch worker cleans up when it returns.

		:param timeout: Seconds allowed for launch, readiness and fetching the host's root service,
			or ``None`` to use the configured default.
		:raises ValueError: If the supplied timeout is non-positive or greater than threading.TIMEOUT_MAX.
		:raises RuntimeError: If the session has already been started or stopped.
		:raises HostLaunchError: If startup fails, times out or is interrupted by a stop request.
			A startup timeout has a :class:`TimeoutError` as its cause.
			A successful stop leaves the session ``STOPPED`` with no recorded failure.
		"""
		timeout = timeout if timeout is not None else self._startTimeout
		if not 0 < timeout <= threading.TIMEOUT_MAX:
			raise ValueError("timeout must be positive and no more than threading.TIMEOUT_MAX")
		with self._stateChanged:
			if self._state is not SessionState.NEW:
				raise RuntimeError(f"Add-on session has already been started (state: {self._state.name})")
			self._setState(SessionState.STARTING)
		deadline = time.monotonic() + timeout
		try:
			# Hold the lock until we either take ownership of the connection or record the timeout.
			# Otherwise a late worker could hand us a connection after we stopped waiting for it.
			with self._stateChanged:
				try:
					self._conn = self._connectHost(deadline)
				except _DeadlineExpiredError as e:
					self._fail(StartTimeoutFailure(timeout), stopHost=False)
					assert self._failure is not None
					raise HostLaunchError(self._failure) from e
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
		"""Launch the host and build the control connection on a worker thread.

		The caller must hold ``_stateChanged`` and record any timeout before releasing it.
		The worker owns cleanup until it hands its result to the caller.

		:param deadline: The shared startup deadline on the monotonic clock.
		:returns: Core's control connection, ready to start serving requests.
		:raises _DeadlineExpiredError: If the worker hasn't handed over its result in time.
		:raises HostLaunchError: If the worker, host or connection could not be started.
		"""
		outcome: list[Connection[CoreRootService, HostRootService] | tuple[StartupOperation, Exception]] = []

		def connect() -> None:
			"""Pass the connection or launch error back to the starting thread, or clean up a late launch."""
			try:
				stream = self._controller.start()
			except Exception as e:  # noqa: BLE001 -- pass launch errors back to the starting thread.
				result = (StartupOperation.START_HOST, e)
			else:
				try:
					result = Connection(
						stream,
						CoreRootService(onReady=self._onReady, logger=self._log),
						name=CONTROL_CONNECTION_NAME.format(name=self.name),
					)
				except Exception as e:  # noqa: BLE001 -- pass launch errors back to the starting thread.
					result = (StartupOperation.CREATE_CONNECTION, e)
					try:
						stream.close()
					except Exception:  # noqa: BLE001
						self._log.exception("Failed to close control stream")
			with self._stateChanged:
				if self._state in (SessionState.STARTING, SessionState.STOPPING):
					self._cleanupClaimed = False
					outcome.append(result)
					self._stateChanged.notify_all()
					return
			# Startup timed out. Only this worker knows when controller.start() has returned
			# and it is safe to terminate the host.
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
		"""Fetch the host's root service without letting a blocked RPC hold up startup.

		The control connection must be serving requests and the host must have signalled readiness.

		:param deadline: The shared startup deadline on the monotonic clock.
		:returns: The host's root service, also needed to honour a pending stop request.
		:raises _DeadlineExpiredError: If the lookup or diagnosis of a lost connection times out.
		:raises HostLaunchError: If the worker cannot start, the lookup fails or the session fails.
		"""
		outcome: list[HostRootService | Exception | None] = []
		conn = self._conn
		assert conn is not None

		def fetch() -> None:
			"""Report the lookup result only while the starting thread can still use it."""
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
		if _isLocalException(result):
			# The host can exit between signalling readiness and serving the lookup.
			# Give the serving thread time to record the exit status or connection loss
			# so the lookup error doesn't obscure the cause of the failure.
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
		elif result is None:
			# Both root services are ART's code, so interface compatibility is established by construction.
			# None indicates that no root service was obtained, and cannot represent a ready session.
			self._fail(InvalidHostRootServiceFailure())
			assert self._failure is not None
			raise HostLaunchError(self._failure)
		return result

	def _waitForReady(self, deadline: float) -> None:
		"""Finish startup once the control connection is serving requests.

		A successful readiness signal lets us fetch the root service. Only then can we start
		the watchdog and enter ``READY``, or honour a pending stop request.

		:param deadline: The shared startup deadline on the monotonic clock.
		:raises _DeadlineExpiredError: If the readiness or root service wait times out.
		:raises HostLaunchError: If the host reports a launch error, the session fails,
			or a stop request prevents the session from becoming ready.
		"""
		with self._stateChanged:
			# A stop request alone can't end this wait. Cooperative shutdown needs the host's root service.
			self._waitForStartupStep(
				lambda: self._readinessReported or self._state in (SessionState.FAILING, SessionState.FAILED),
				deadline,
			)
			state = self._state
			failure = self._readinessFailure
		if state in (SessionState.STARTING, SessionState.STOPPING) and failure is None:
			# Leave the lock free during the RPC so other threads can report a failure or request a stop.
			hostRoot = self._fetchHostRoot(deadline)
			with self._stateChanged:
				if self._state in (SessionState.STARTING, SessionState.STOPPING):
					self._hostRoot = hostRoot
				# A pending stop needs the root service too, but only a continuing session needs a watchdog.
				if (state := self._state) is SessionState.STARTING:
					try:
						self._startWatchdog()
					except Exception as e:
						self._fail(StartupOperationFailure(StartupOperation.START_HEARTBEAT_MONITOR, e))
						assert self._failure is not None
						raise HostLaunchError(self._failure) from e
					self._setState(SessionState.READY)
					self._log.debug("Add-on session is ready")
					return
		# A failure takes precedence over a pending stop, even if both woke the same wait.
		if state in (SessionState.FAILING, SessionState.FAILED):
			assert self._failure is not None
			raise HostLaunchError(self._failure)
		if failure is not None:
			self._fail(HostReportedStartupFailure(failure))
			assert self._failure is not None
			raise HostLaunchError(self._failure)
		# The caller of stop() is waiting for this thread to initiate shutdown.
		self._stopHost()
		with self._stateChanged:
			if self._state in (SessionState.FAILING, SessionState.FAILED):
				assert self._failure is not None
				raise HostLaunchError(self._failure)
		raise HostLaunchError("Add-on session was stopped while starting")

	def _onReady(self, failure: str | None) -> None:
		"""Receive the outcome of the host's readiness signal.

		This runs on the control connection's serving thread. Leave the root service lookup
		to the starting thread so the serving thread can return to processing requests.

		:param failure: The host's explanation of a failed launch, or ``None`` on success.
		"""
		with self._stateChanged:
			self._readinessFailure = failure
			self._readinessReported = True
			self._stateChanged.notify_all()

	_CONTROL_LOOP_NAME: Final[str] = "control connection event loop"

	def _serveControlConnection(self) -> None:
		"""Serve the established control connection until its event loop ends, then check for host exit."""
		try:
			assert self._conn is not None
			self._conn.eventLoop()
		finally:
			self._onControlConnectionLost()

	def _onControlConnectionLost(self) -> None:
		"""Distinguish an unexpected host exit from loss of the control connection.

		The event loop can end just before the host exits. Allow a short grace period for an exit
		status so the failure can include it. Once shutdown takes charge of waiting for exit,
		leave the outcome to the shutdown worker.
		"""
		# STOPPING alone can mean a stop is pending during startup. Losing the connection then
		# still needs to wake the starting thread, which may be waiting for the readiness signal.
		shouldIgnore = lambda: (
			self._stopClaimed
			or self._state is SessionState.FAILING
			or self._state.isFinal
			or self._readinessFailure is not None
		)
		with self._stateChanged:
			if shouldIgnore():
				return
			self._controlConnectionLost = True
			self._heartbeatCond.notify_all()
		# Shutdown or another failure can take over while we wait. Recheck before reporting either outcome.
		grace = self._exitConfirmGrace
		try:
			exitStatus = self._controller.wait(grace)
		except Exception as e:  # noqa: BLE001
			with self._stateChanged:
				if not shouldIgnore():
					self._fail(HostExitObservationFailure(e))
				return
		with self._stateChanged:
			if shouldIgnore():
				return
			if exitStatus is None:
				self._fail(ControlConnectionLostFailure(grace))
			else:
				self._fail(UnexpectedHostExitFailure(exitStatus))

	def _startWatchdog(self) -> None:
		"""Start separate threads for timing and sending heartbeats.

		Even an asynchronous ping can block while writing to the connection.
		The caller must hold ``_stateChanged`` until the session enters ``READY`` or fails,
		so the watcher sees the outcome when it acquires the shared lock.

		:raises RuntimeError: If either thread cannot start.
		"""
		send = queue.Queue[_HeartbeatRequest](maxsize=self._consecutiveHeartbeatMissLimit)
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
		watcher.start()
		sender.start()

	_HEARTBEAT_WATCHER_NAME: Final[str] = "heartbeat watchdog"

	def _watchHeartbeats(self, send: queue.Queue[_HeartbeatRequest]) -> None:
		"""Schedule one ping per interval while the session is ready.

		A timely reply resets the count of consecutive misses. Fail the session if the count
		reaches the limit or the queue cannot accept another ping. On exit, discard pending
		pings and wake the sender.

		:param send: Queue of requests for the heartbeat sender.
		"""

		def shouldStop() -> bool:
			return self._state is not SessionState.READY or self._controlConnectionLost

		try:
			interval = self._heartbeatInterval
			missLimit = self._consecutiveHeartbeatMissLimit
			idGen = itertools.count()
			missed = 0
			with self._heartbeatCond:
				if shouldStop():
					return
				while missed < missLimit:
					id = next(idGen)
					deadline = time.monotonic() + interval
					try:
						send.put_nowait(_HeartbeatRequest(id=id, deadline=deadline))
					except queue.Full:
						# The sender has fallen behind by an entire run of missed heartbeats.
						break
					if self._heartbeatCond.wait_for(shouldStop, timeout=max(0, deadline - time.monotonic())):
						return
					if self._heartbeatAckId == id:
						missed = 0
					else:
						missed += 1
				self._fail(HostUnresponsiveFailure(interval, missLimit))
		finally:
			send.shutdown(immediate=True)

	_HEARTBEAT_SENDER_NAME: Final[str] = "heartbeat sender"

	def _sendHeartbeats(self, send: queue.Queue[_HeartbeatRequest]) -> None:
		"""Send queued pings until the watchdog shuts down the queue or the connection closes.

		:param send: Requests from the watchdog, each with its own reply deadline.
		:raises RuntimeError: If RPyC raises a runtime error while the connection is still open.
		"""
		while True:
			try:
				request = send.get()
			except queue.ShutDown:
				break
			# A blocked write can leave expired requests in the queue. Their replies cannot count.
			if request.deadline <= time.monotonic():
				continue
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

	def _heartbeatCallbackFactory(
		self,
		request: _HeartbeatRequest,
	) -> Callable[[rpyc.core.async_.AsyncResult], None]:
		"""Bind a reply handler to the ping that prompted it.

		:param request: The ping to acknowledge if the host echoes its ID before the deadline.
		:returns: A callback that updates the session's most recently received acknowledgment ID only for a timely, matching reply.
		"""

		def callback(res: rpyc.core.async_.AsyncResult) -> None:
			"""Acknowledge a successful ping while the session is still ready.

			:param res: The asynchronous result of the ping.
			"""
			# An int subclass can arrive as a remote reference. Comparing it under the lock
			# could call back into the very host whose responsiveness we're checking.
			if res.ready and not res.error and type(value := res.value) is int:
				with self._heartbeatCond:
					if (
						self._state is SessionState.READY
						and not self._controlConnectionLost
						and time.monotonic() < request.deadline
						and value == request.id
					):
						self._heartbeatAckId = request.id

		return callback

	def stop(self, *, timeout: float | None = None) -> None:
		"""Stop the session and its host.

		Do not call this on the control connection's serving thread. If the host is starting,
		this call waits for the starting thread to finish launch and shut down the host.
		Callers that find the session already ``STOPPING`` share the first request's timeout and outcome.

		Stopping a ``NEW`` session takes it straight to ``STOPPED``.
		Calls made in ``STOPPED``, ``FAILING`` or ``FAILED`` return immediately.
		Otherwise, wait for ``STOPPED`` or a failure. Cleanup can continue after this call ends.

		:param timeout: Seconds allowed for cooperative shutdown, or ``None`` for the configured default.
			The timeout starts after any outstanding launch completes.
		:raises ValueError: If the supplied timeout is non-positive or greater than threading.TIMEOUT_MAX.
		:raises HostShutdownError: If the session fails while this call is waiting for it to stop.
		"""
		if timeout is not None and not 0 < timeout <= threading.TIMEOUT_MAX:
			raise ValueError("timeout must be positive and no more than threading.TIMEOUT_MAX")
		with self._stateChanged:
			oldState = self._state
			match oldState:
				case SessionState.NEW | SessionState.STOPPED | SessionState.FAILING | SessionState.FAILED:
					if oldState is SessionState.NEW:
						self._setState(SessionState.STOPPED)
					return
				case SessionState.STARTING | SessionState.READY | SessionState.STOPPING:
					if oldState is not SessionState.STOPPING:
						# Only the first caller chooses the timeout, even when start() will stop the host.
						if timeout is not None:
							self._shutdownTimeout = timeout
						self._setState(SessionState.STOPPING)
					if oldState is not SessionState.READY:
						# Either the starting thread or an earlier stop caller owns shutdown.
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
		"""Retry cleanup synchronously after a failure left the host's exit unconfirmed.

		The session must be ``FAILING`` with no cleanup pending or in progress.
		The original failure is preserved. If exit still cannot be confirmed, cleanup can be retried.

		:returns: ``True`` if the session reached ``FAILED``, or ``False`` if it remains ``FAILING``.
		:raises RuntimeError: If the session isn't ``FAILING`` or another worker owns cleanup.
		"""
		with self._stateChanged:
			if self._state is not SessionState.FAILING or self._cleanupClaimed:
				raise RuntimeError("Session is ineligible for cleanup retry")
			# A pending call to _stopHost must not start a second worker alongside this retry.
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
		"""Record the first failure and wake waiters before attempting cleanup.

		Leave final states and an existing failure untouched. Otherwise enter ``FAILING``
		and stay there until cleanup confirms the host is no longer running.

		:param reason: Why the session failed.
		:param stopHost: Whether to initiate shutdown. Pass ``False`` when the launch or shutdown
			worker already owns cleanup, or when the shutdown worker itself could not start.
		"""
		with self._stateChanged:
			if self._state.isFinal or self._state is SessionState.FAILING:
				return
			self._log.warning(f"Add-on session failed: {reason}")
			self._failure = reason
			if stopHost:
				# Reserve cleanup before waking waiters so a retry cannot overtake _stopHost.
				self._cleanupClaimed = True
			self._setState(SessionState.FAILING)
		if stopHost:
			self._stopHost()

	def _stopHost(self) -> None:
		"""Start a single shutdown worker for a ``STOPPING`` or ``FAILING`` session.

		Wait for a final state or the first failure. If the session is already ``FAILING``,
		return as soon as cleanup is arranged. If the worker cannot start, release the
		cleanup claim so :meth:`retryCleanup` can take over.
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
				except Exception as e:  # noqa: BLE001
					self._log.exception("Failed to start shutdown worker")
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
		"""Ask the host to shut down and wait for its exit on a worker thread.

		:param hostRoot: The service that receives the shutdown request.
		:param conn: The control connection carrying the request.
		:param deadline: The monotonic deadline shared by request delivery and the wait for exit.
		:param result: An empty list to receive the exit status, a failure or ``None`` if the wait expired.
			Leave it empty if the session has already left ``STOPPING``.
		"""
		outcome: ShutdownOperationFailure | int | None = None
		try:
			rpyc.async_(hostRoot.shutdown)()
		except Exception as e:  # noqa: BLE001
			# The host may close the connection as it exits. In that case, rely on the exit status.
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
		"""Give a stopping host a chance to exit cleanly before forced cleanup.

		The caller must hold ``_stateChanged``. Only attempt shutdown in ``STOPPING`` with both
		the root service and connection available. A confirmed zero exit status takes precedence
		over a delivery error or timeout and moves the session to ``STOPPED``.
		Any other outcome leaves the session ``FAILING``.

		:param hostRoot: The host's root service, or ``None`` if startup didn't retrieve it.
		:param conn: The control connection, or ``None`` if unavailable.
		:param timeout: Seconds allowed to send the shutdown request and wait for exit.
		"""
		if self._state is not SessionState.STOPPING or hostRoot is None or conn is None:
			return

		# Even sending an asynchronous request can block. Keep the deadline on this thread
		# so cleanup can proceed if the worker never reports a result.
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
			self._log.debugWarning("Failed to start cooperative shutdown", exc_info=True)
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
			# The host may have exited as the wait expired or the request failed.
			# A confirmed exit takes precedence over either outcome.
			try:
				if (exitStatus := self._controller.poll()) is not None:
					result = exitStatus
			except Exception as e:  # noqa: BLE001
				self._log.exception("Unable to poll host controller")
				# Preserve an earlier delivery or wait error if the poll also failed.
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
		"""Terminate the host if necessary, confirm its exit and close the control connection.

		The caller must own cleanup. The controller must no longer be starting the host.
		Only finalise the session once the host has exited or is known never to have started.
		A connection close error is logged and leaves the session outcome unchanged.

		:param conn: The connection owned by this cleanup attempt, or ``None`` if there is none to close.
		"""
		try:
			if self._controller.started:
				try:
					self._controller.terminate()
				except Exception as exc:  # noqa: BLE001
					self._log.debugWarning("Host termination failed", exc_info=True)
					self._fail(
						ShutdownOperationFailure(ShutdownOperation.TERMINATE_HOST, exc),
						stopHost=False,
					)

			# A termination error doesn't tell us whether the host is still running.
			# Confirm exit independently, even when the original failure is already recorded.
			try:
				if not self._controller.started or self._controller.poll() is not None:
					with self._stateChanged:
						if self._state is SessionState.FAILING:
							self._setState(SessionState.FAILED)
						elif self._state is SessionState.STOPPING:
							self._setState(SessionState.STOPPED)
			except Exception as e:  # noqa: BLE001
				self._log.exception("Unable to poll host controller")
				self._fail(ShutdownOperationFailure(ShutdownOperation.CONFIRM_EXIT, e), stopHost=False)
		finally:
			# Closing the connection may block. Publish the outcome first so callers needn't wait for it.
			if conn is not None and not conn.closed:
				try:
					conn.close()
				except Exception:  # noqa: BLE001
					self._log.exception("Failed to close ART control connection")

	_SHUTDOWN_NAME: Final[str] = "shutdown"

	def _doShutdown(self, timeout: float) -> None:
		"""Take ownership of the connection and run shutdown on the cleanup worker.

		Try cooperative shutdown for a normal stop. Always run cleanup and release the claim,
		even if the session has failed or the host has already exited.

		:param timeout: Seconds allowed for cooperative shutdown.
		"""
		conn: Connection[CoreRootService, HostRootService] | None = None
		hostRoot: HostRootService | None = None
		try:
			with self._stateChanged:
				conn, self._conn = self._conn, None
				hostRoot, self._hostRoot = self._hostRoot, None
				self._attemptCooperativeShutdown(hostRoot, conn, timeout)
		except Exception as e:  # noqa: BLE001
			self._log.debugWarning("Cooperative shutdown coordination failed", exc_info=True)
			self._fail(ShutdownOperationFailure(ShutdownOperation.COORDINATE_SHUTDOWN, e), stopHost=False)
		finally:
			try:
				self._doCleanup(conn)
			finally:
				with self._stateChanged:
					self._cleanupClaimed = False
