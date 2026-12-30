# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the ART add-on session lifecycle.

Lifecycle behaviour is tested over the thread-backed host controller.
Only facts that need a real process run against :class:`SubprocessHostController`.
"""

import dataclasses
import itertools
import pathlib
import queue
import sys
import threading
import time
import unittest
import weakref
from contextlib import suppress
from functools import partial
from types import SimpleNamespace, TracebackType
from typing import TYPE_CHECKING, Any, Final, Never, cast
from unittest.mock import MagicMock, PropertyMock, patch

import rpyc
import rpyc.core.consts
from _art.host import entrypoint
from _art.host.rootService import HostRootService
from _art.session.addonSession import (
	AddonSession,
	ControlConnectionLostFailure,
	ExceptionDiagnostic,
	HostExitObservationFailure,
	HostLaunchError,
	HostReportedStartupFailure,
	HostShutdownError,
	HostShutdownExitFailure,
	HostUnresponsiveFailure,
	InvalidHostRootServiceFailure,
	SessionState,
	ShutdownOperation,
	ShutdownOperationFailure,
	StartTimeoutFailure,
	StartupOperation,
	StartupOperationFailure,
	StopTimeoutFailure,
	TracebackLocation,
	UnexpectedHostExitFailure,
)
from _art.session.hostController import SubprocessHostController, interpreterCommand
from _art.session.rootService import CoreRootService
from _art.transport import Connection

from .threadHostController import ThreadHostController

if TYPE_CHECKING:
	from collections.abc import Callable
	from unittest.mock import Mock

	from _art.transport import Service
	from rpyc.core.stream import Stream

#: Bound on anything involving a real process or a background thread, in seconds.
_TIMEOUT: float = 3.0
#: Grace given to a host to exit once its control connection closes, in tests that expect it not to.
_SHORT_GRACE: float = 0.2

INVALID_TIMEOUTS: Final[tuple[float, ...]] = (
	float("-inf"),
	-1.23,
	0,
	threading.TIMEOUT_MAX + 1,
	float("inf"),
	float("nan"),
)


def fakeHostCommand(fakeHost: str, behaviour: str, *arguments: str) -> list[str]:
	"""The command line that runs the fake host with ``behaviour``.

	See ``fakeHosts/fakeHost.py`` for the behaviours available.
	"""
	script = pathlib.Path(__file__).parent / "fakeHosts" / fakeHost
	return interpreterCommand(str(script), behaviour, *arguments)


def startWithin(testCase: unittest.TestCase, session: AddonSession, timeout: float = _TIMEOUT) -> None:
	"""Start ``session``, failing the test rather than hanging if ``start`` does not return.

	Re-raises whatever ``start`` raised.
	"""
	# Used for mutability; should only ever have 0 or 1 elements.
	outcome: list[BaseException | None] = []

	def target() -> None:
		try:
			session.start()
		except BaseException as e:  # noqa: BLE001
			outcome.append(e)
		else:
			outcome.append(None)

	thread = threading.Thread(target=target, name="test session start", daemon=True)
	thread.start()
	thread.join(timeout)
	if not outcome:
		testCase.fail(f"AddonSession.start did not return within {timeout}s")
	if (exc := outcome[0]) is not None:
		raise exc


def makeHostRun(body: Callable[[Connection], None], serve: bool = True) -> Callable[[Stream], None]:
	"""Build a host half that runs ``body`` in place of the real entry point's readiness signal.

	``body`` receives the host's end of the control connection.

	:param serve: Whether to run the event loop once ``body`` returns.
		If ``False``, the host finishes when ``body`` does, as though it had exited.
	"""

	def run(stream: Stream) -> None:
		conn = Connection(stream, HostRootService(), name=entrypoint.CONTROL_CONNECTION_NAME)
		try:
			body(conn)
			if serve:
				conn.eventLoop()
		finally:
			conn.close()

	return run


def waitForState(session: AddonSession, *states: SessionState, timeout: float | None = _TIMEOUT) -> bool:
	"""Block until the session is in one of ``states``.

	A state the session passes through quickly, such as ``STOPPING``, can be over before a waiter wakes.
	The lifecycle only moves forward, so wait for the state you need together with every state that can follow it.

	:param states: The states to wait for.
	:param timeout: How long to wait, in seconds, or ``None`` to wait indefinitely.
	:returns: Whether the session was in one of ``states`` before ``timeout`` elapsed.
	"""
	with session._stateChanged:
		return session._stateChanged.wait_for(lambda: session._state in states, timeout)


def assertThreadsStopped(
	testCase: unittest.TestCase,
	*threads: threading.Thread,
	timeout: float = _TIMEOUT,
) -> None:
	"""Assert that multiple threads have started, and are no-longer alive.

	For each thread in ``threads``, attempt to join the thread, then assert that it is no-longer alive.
	Failure to join (most likely due to the thread not having been started), or the thread still being alive after joining it, will create a failing subtest on ``testCase``.
	Threads are tested sequentially, with a shared deadline ``timeout`` seconds in the future.

	:param testCase: The test case to fail if any of the threads hasn't started or finished.
	:param threads: The threads to check.
	:param timeout: How long to wait for all threads to complete, defaults to :const:`_TIMEOUT`.
	"""
	deadline = time.monotonic() + timeout
	for thread in threads:
		with testCase.subTest(thread=thread):
			try:
				thread.join(timeout=max(0, deadline - time.monotonic()))
			except RuntimeError as exc:
				testCase.fail(f"failed to join thread: {exc}")
			testCase.assertFalse(thread.is_alive(), "thread is still alive")


def addStopSessionToCleanup(test: unittest.TestCase, session: AddonSession) -> None:
	def stop() -> None:
		with suppress(HostShutdownError):
			session.stop()

	test.addCleanup(stop)


class TestExceptionDiagnostic(unittest.TestCase):
	def test_messageAndRepresentation(self) -> None:
		error = ValueError("original failure")
		diagnostic = ExceptionDiagnostic.fromException(error)
		self.assertEqual(str(diagnostic), "original failure")
		self.assertEqual(
			repr(diagnostic),
			"ExceptionDiagnostic(typeName='builtins.ValueError', message='original failure', "
			"errno=None, winerror=None, traceback=())",
		)

	@staticmethod
	def raiseForTraceback(lines: list[int]) -> Never:
		lines.append(sys._getframe().f_lineno + 1)
		raise ValueError("original failure")

	@staticmethod
	def callForTraceback(lines: list[int]) -> Never:
		lines.append(sys._getframe().f_lineno + 1)
		TestExceptionDiagnostic.raiseForTraceback(lines)

	@staticmethod
	def captureTraceback() -> tuple[ExceptionDiagnostic, list[int]]:
		lines: list[int] = []
		try:
			lines.append(sys._getframe().f_lineno + 1)
			TestExceptionDiagnostic.callForTraceback(lines)
		except ValueError as error:
			return ExceptionDiagnostic.fromException(error), lines

	def test_tracebackLocationsAndOrder(self) -> None:
		diagnostic, lines = self.captureTraceback()
		self.assertEqual(
			diagnostic.traceback,
			(
				TracebackLocation(__file__, "TestExceptionDiagnostic.captureTraceback", lines[0]),
				TracebackLocation(__file__, "TestExceptionDiagnostic.callForTraceback", lines[1]),
				TracebackLocation(__file__, "TestExceptionDiagnostic.raiseForTraceback", lines[2]),
			),
		)
		self.assertEqual(str(diagnostic), "original failure")

	def test_unraisedExceptionHasNoTraceback(self) -> None:
		self.assertEqual(ExceptionDiagnostic.fromException(ValueError("failure")).traceback, ())

	def test_tracebackLookupFailure(self) -> None:
		class BrokenTraceback(Exception):
			def __getattribute__(self, name: str) -> object:
				if name == "__traceback__":
					raise KeyboardInterrupt()
				return super().__getattribute__(name)

		diagnostic = ExceptionDiagnostic.fromException(BrokenTraceback("original failure"))
		self.assertEqual(diagnostic.traceback, ())
		self.assertEqual(str(diagnostic), "original failure")

	def test_tracebackConversionFailureDiscardsPartialResult(self) -> None:
		with patch.object(
			TracebackLocation,
			"fromTraceback",
			side_effect=[TracebackLocation("first.py", "first", 1), KeyboardInterrupt()],
		) as convert:
			diagnostic, _ = self.captureTraceback()
		self.assertEqual(convert.call_count, 2)
		self.assertEqual(diagnostic.traceback, ())
		self.assertEqual(str(diagnostic), "original failure")

	@staticmethod
	def captureLongTraceback(length: int) -> ExceptionDiagnostic:
		traceback = None
		error = ValueError("deep failure")
		try:
			for lineno in reversed(range(1, length + 1)):
				traceback = TracebackType(traceback, sys._getframe(), 0, lineno)
			error.__traceback__ = traceback
			return ExceptionDiagnostic.fromException(error)
		finally:
			# The synthetic traceback refers to this frame; explicitly dismantle the fixture's cycle.
			error.__traceback__ = None
			del traceback

	def test_tracebackLongerThanRecursionLimit(self) -> None:
		length = sys.getrecursionlimit() + 100
		diagnostic = self.captureLongTraceback(length)
		self.assertEqual(len(diagnostic.traceback), length)
		self.assertEqual([location.lineno for location in diagnostic.traceback], list(range(1, length + 1)))
		for location in diagnostic.traceback:
			self.assertEqual(location.filename, __file__)
			self.assertEqual(location.qualname, "TestExceptionDiagnostic.captureLongTraceback")

	def test_emptyMessage(self) -> None:
		self.assertEqual(str(ExceptionDiagnostic.fromException(Exception())), "")

	def test_unprintableException(self) -> None:
		class BrokenMessage(Exception):
			def __str__(self) -> str:
				raise KeyboardInterrupt()

		error = BrokenMessage()
		self.assertEqual(str(ExceptionDiagnostic.fromException(error)), "<exception message unavailable>")

	def test_stringConversionReturnsNonString(self) -> None:
		class BrokenMessage(Exception):
			def __str__(self) -> str:
				return 42  # noqa: PLE0307 # ty: ignore[invalid-explicit-return] -- deliberately violate the string conversion contract.

		self.assertEqual(
			ExceptionDiagnostic.fromException(BrokenMessage()).message,
			"<exception message unavailable>",
		)

	def test_stringConversionRaisesBaseException(self) -> None:
		class MessageConversionError(BaseException):
			pass

		class BrokenMessage(Exception):
			def __str__(self) -> str:
				raise MessageConversionError()

		self.assertEqual(
			ExceptionDiagnostic.fromException(BrokenMessage()).message,
			"<exception message unavailable>",
		)

	def test_osErrorCodes(self) -> None:
		error = OSError(13, "access denied")
		error.winerror = 5
		diagnostic = ExceptionDiagnostic.fromException(error)
		self.assertEqual(diagnostic.errno, 13)
		self.assertEqual(diagnostic.winerror, 5)
		self.assertEqual(diagnostic.message, str(error))

	def test_unavailableMetadata(self) -> None:
		class BrokenMetadata(type):
			def __getattribute__(self, name: str) -> object:
				if name == "__module__":
					raise KeyboardInterrupt()
				return super().__getattribute__(name)

		class BrokenError(Exception, metaclass=BrokenMetadata):
			@property
			def errno(self) -> int | None:
				raise KeyboardInterrupt()

			winerror = object()

		diagnostic = ExceptionDiagnostic.fromException(BrokenError("failure"))
		self.assertEqual(diagnostic.typeName, "<unknown exception type>")
		self.assertEqual(diagnostic.message, "failure")
		self.assertIsNone(diagnostic.errno)
		self.assertIsNone(diagnostic.winerror)

	def test_immutableAndSlotted(self) -> None:
		diagnostic = ExceptionDiagnostic.fromException(ValueError("failure"))
		with self.assertRaises(dataclasses.FrozenInstanceError):
			diagnostic.message = "changed"  # ty: ignore[invalid-assignment]
		self.assertFalse(hasattr(diagnostic, "__dict__"))

	def test_doesNotRetainExceptionOrTraceback(self) -> None:
		class OriginalError(Exception):
			pass

		class TracebackLocal:
			pass

		def capture() -> tuple[ExceptionDiagnostic, weakref.ref[OriginalError], weakref.ref[TracebackLocal]]:
			local = TracebackLocal()
			try:
				raise OriginalError("failure")
			except OriginalError as error:
				return ExceptionDiagnostic.fromException(error), weakref.ref(error), weakref.ref(local)

		diagnostic, errorRef, localRef = capture()
		# No GC collection: taking the snapshot must not create or retain a cycle.
		self.assertIsNone(errorRef())
		self.assertIsNone(localRef())
		self.assertEqual(str(diagnostic), "failure")
		self.assertEqual(len(diagnostic.traceback), 1)
		self.assertEqual(diagnostic.traceback[0].filename, __file__)
		self.assertEqual(diagnostic.traceback[0].qualname, capture.__qualname__)
		self.assertGreater(diagnostic.traceback[0].lineno, 0)

	def test_messageSubclassIsCopiedToPlainString(self) -> None:
		class Message(str):
			error: Exception

		class CustomError(Exception):
			def __str__(self) -> str:
				message = Message("failure")
				message.error = self
				return message

		error = CustomError()
		errorRef = weakref.ref(error)
		diagnostic = ExceptionDiagnostic.fromException(error)
		del error
		self.assertIs(type(diagnostic.message), str)
		self.assertIsNone(errorRef())


class TestExceptionBackedFailures(unittest.TestCase):
	class OriginalError(Exception):
		pass

	class TracebackLocal:
		pass

	@staticmethod
	def makeOsError() -> OSError:
		error = OSError(13, "access denied")
		error.winerror = 5
		return error

	def assertOsDiagnostic(self, diagnostic: ExceptionDiagnostic, message: str) -> None:
		self.assertIsInstance(diagnostic, ExceptionDiagnostic)
		self.assertEqual(diagnostic.typeName, "builtins.PermissionError")
		self.assertEqual(diagnostic.message, message)
		self.assertEqual(diagnostic.errno, 13)
		self.assertEqual(diagnostic.winerror, 5)

	def test_failureCapturesDiagnostic(self) -> None:
		error = self.makeOsError()
		for failureType in (StartupOperationFailure, ShutdownOperationFailure):
			if failureType is StartupOperationFailure:
				failure = failureType(StartupOperation.FETCH_HOST_ROOT, exception=error)
			elif failureType is ShutdownOperationFailure:
				failure = failureType(ShutdownOperation.SEND_SHUTDOWN, exception=error)
			with self.subTest(failureType=failureType):
				self.assertOsDiagnostic(failure.error, str(error))
				if failureType is StartupOperationFailure:
					self.assertIs(failure.operation, StartupOperation.FETCH_HOST_ROOT)
				if failureType is ShutdownOperationFailure:
					self.assertIs(failure.operation, ShutdownOperation.SEND_SHUTDOWN)
				self.assertFalse(hasattr(failure, "exception"))
				with self.assertRaises(dataclasses.FrozenInstanceError):
					failure.error = ExceptionDiagnostic("changed", "changed")  # ty: ignore[invalid-assignment]

	@staticmethod
	def captureFailure[Failure](
		factory: Callable[[BaseException], Failure],
	) -> tuple[Failure, weakref.ReferenceType, weakref.ReferenceType]:
		"""Return a failure and weak references to objects its input exception could retain."""
		local = TestExceptionBackedFailures.TracebackLocal()
		try:
			raise TestExceptionBackedFailures.OriginalError("original failure")
		except TestExceptionBackedFailures.OriginalError as error:
			return factory(error), weakref.ref(error), weakref.ref(local)

	def test_failureDoesNotRetainExceptionOrTraceback(self) -> None:
		for failureType in (StartupOperationFailure, ShutdownOperationFailure):
			failure, errorRef, localRef = self.captureFailure(
				partial(failureType, StartupOperation.FETCH_HOST_ROOT)
				if failureType is StartupOperationFailure
				else partial(failureType, ShutdownOperation.SEND_SHUTDOWN),
			)
			with self.subTest(failureType=failureType):
				# Do not collect cycles: both objects must be released while the failure is retained.
				self.assertIsNone(errorRef())
				self.assertIsNone(localRef())
				self.assertEqual(str(failure.error), "original failure")
				self.assertEqual(len(failure.error.traceback), 1)
				self.assertEqual(failure.error.traceback[0].filename, __file__)
				self.assertEqual(failure.error.traceback[0].qualname, self.captureFailure.__qualname__)
				self.assertGreater(failure.error.traceback[0].lineno, 0)


class TestAddonSession(unittest.TestCase):
	"""Miscenaneous tests of the :class:`AddonSession`."""

	def test_onlyValidStateTransitionsAllowed(self) -> None:
		validTransitions: tuple[tuple[SessionState, SessionState], ...] = (
			(SessionState.NEW, SessionState.STARTING),
			(SessionState.NEW, SessionState.STOPPED),
			(SessionState.STARTING, SessionState.READY),
			(SessionState.STARTING, SessionState.STOPPING),
			(SessionState.STARTING, SessionState.FAILING),
			(SessionState.READY, SessionState.STOPPING),
			(SessionState.READY, SessionState.FAILING),
			(SessionState.STOPPING, SessionState.STOPPED),
			(SessionState.STOPPING, SessionState.FAILING),
			(SessionState.FAILING, SessionState.FAILED),
		)
		for old, new in itertools.product(SessionState, repeat=2):
			want = (old, new) in validTransitions
			with self.subTest(old=old, new=new, want=want):
				self.assertEqual(AddonSession._isTransitionValid(old, new), want)


class TestReadinessSignalReceipt(unittest.TestCase):
	"""Core's handling of the readiness signal, independent of any connection."""

	def setUp(self) -> None:
		self.onReady = MagicMock()
		self.service = CoreRootService(onReady=self.onReady)

	def test_successIsDelivered(self) -> None:
		"""A host reporting no failure is reported as ready."""
		self.service._ready()
		self.onReady.assert_called_once_with(None)

	def test_failureIsDelivered(self) -> None:
		"""A host reporting a failure has its reason passed on."""
		self.service._ready("component failed to load")
		self.onReady.assert_called_once_with("component failed to load")

	def test_onlyTheFirstSignalCounts(self) -> None:
		"""The add-on shares the host's process, so a later signal must not change the outcome."""
		self.service._ready()
		self.service._ready("late failure")
		self.onReady.assert_called_once_with(None)

	def test_malformedSignalIsRejectedAndDoesNotCount(self) -> None:
		"""A failure that is not a string is refused, and leaves the real signal to come."""
		with self.assertRaises(TypeError):
			self.service._ready(42)  # ty: ignore[invalid-argument-type]
		self.onReady.assert_not_called()
		self.service._ready()
		self.onReady.assert_called_once_with(None)

	def test_strSubclassIsRejected(self) -> None:
		"""Across the boundary a ``str`` subclass is a netref, not a string, so it is refused."""

		class NotQuiteStr(str):
			pass

		with self.assertRaises(TypeError):
			self.service._ready(NotQuiteStr("failure"))
		self.onReady.assert_not_called()


class TestStartupOperationFailures(unittest.TestCase):
	"""Startup errors retain their operation and cause while cleaning up a thread-backed host."""

	def setUp(self) -> None:
		self.controller = ThreadHostController("name")
		self.session = AddonSession(self.controller)
		self.error = RuntimeError("injected startup error")
		self.cleanupFinished = threading.Event()
		self.cleanedConnection = None
		self.realCleanup = self.session._doCleanup
		self.enterContext(patch.object(self.session, "_doCleanup", side_effect=self.cleanup))
		self.stateChanges = self.enterContext(
			patch.object(self.session, "_setState", wraps=self.session._setState),
		)
		addStopSessionToCleanup(self, self.session)

	def cleanup(self, conn: Connection) -> None:
		try:
			self.realCleanup(conn)
		finally:
			self.cleanedConnection = conn
			self.cleanupFinished.set()

	def failThreadStart(self, name: str) -> None:
		"""Fail only the selected worker, leaving host and cleanup threads functional."""
		self.failedThreadName = self.session._threadName(name)
		self.realThreadStart = threading.Thread.start
		self.enterContext(
			patch.object(threading.Thread, "start", autospec=True, side_effect=self.startThread),
		)

	def startThread(self, thread: threading.Thread) -> None:
		if thread.name == self.failedThreadName:
			raise self.error
		return self.realThreadStart(thread)

	def assertLaunchFailure(self, operation: StartupOperation) -> None:
		with self.assertRaises(HostLaunchError) as raised:
			startWithin(self, self.session)
		self.assertIsInstance(self.session.failure, StartupOperationFailure)
		self.assertIs(cast("StartupOperationFailure", self.session.failure).operation, operation)
		self.assertIs(raised.exception.failure, self.session.failure)
		self.assertIs(raised.exception.__cause__, self.error)
		self.assertEqual(cast("StartupOperationFailure", self.session.failure).error.message, str(self.error))
		self.assertTrue(self.cleanupFinished.wait(_TIMEOUT), "Startup failure did not finish cleanup")
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertIsNone(self.session._conn)
		if self.cleanedConnection is not None:
			self.assertTrue(self.cleanedConnection.closed)
		self.assertNotIn(SessionState.READY, [call.args[0] for call in self.stateChanges.call_args_list])
		if self.controller.started:
			self.assertIsNotNone(self.controller.wait(_TIMEOUT))

	def test_operationDescriptions(self) -> None:
		for operation in StartupOperation:
			with self.subTest(operation=operation.name):
				self.assertTrue(str(operation).strip())

	def test_launchWorkerStartFailure(self) -> None:
		self.failThreadStart(AddonSession._HOST_CONNECTER_NAME)
		self.assertLaunchFailure(StartupOperation.START_LAUNCH_WORKER)
		self.assertFalse(self.controller.started)

	def test_hostStartFailure(self) -> None:
		self.enterContext(patch.object(self.controller, "start", side_effect=self.error))
		self.assertLaunchFailure(StartupOperation.START_HOST)

	def test_connectionConstructionFailure(self) -> None:
		self.enterContext(patch("_art.session.addonSession.Connection", side_effect=self.error))
		self.assertLaunchFailure(StartupOperation.CREATE_CONNECTION)

	def test_connectionLoopStartFailure(self) -> None:
		self.failThreadStart(AddonSession._CONTROL_LOOP_NAME)
		self.assertLaunchFailure(StartupOperation.START_CONNECTION_LOOP)

	def test_rootLookupWorkerStartFailure(self) -> None:
		self.failThreadStart(AddonSession._ROOT_FETCHER_NAME)
		self.assertLaunchFailure(StartupOperation.START_ROOT_LOOKUP_WORKER)

	def failCoreRootLookup(self, conn: Connection) -> Service:
		if isinstance(conn._localService, CoreRootService):
			raise self.error
		return self.realRemoteService.__get__(conn, type(conn))

	def test_rootLookupFailure(self) -> None:
		self.realRemoteService = Connection.remoteService
		self.enterContext(patch.object(Connection, "remoteService", new=property(self.failCoreRootLookup)))
		self.assertLaunchFailure(StartupOperation.FETCH_HOST_ROOT)

	def test_heartbeatWatcherStartFailure(self) -> None:
		self.failThreadStart(AddonSession._HEARTBEAT_WATCHER_NAME)
		self.assertLaunchFailure(StartupOperation.START_HEARTBEAT_MONITOR)
		assert self.session._heartbeatWatcher is not None
		assert self.session._heartbeatSender is not None
		self.assertIsNone(self.session._heartbeatWatcher.ident)
		self.assertIsNone(self.session._heartbeatSender.ident)

	def test_heartbeatSenderStartFailure(self) -> None:
		self.failThreadStart(AddonSession._HEARTBEAT_SENDER_NAME)
		self.assertLaunchFailure(StartupOperation.START_HEARTBEAT_MONITOR)
		assert self.session._heartbeatWatcher is not None
		assert self.session._heartbeatSender is not None
		assertThreadsStopped(self, self.session._heartbeatWatcher)
		self.assertIsNone(self.session._heartbeatSender.ident)


class TestRootLookupConnectionLoss(unittest.TestCase):
	"""A failed root lookup on a closed connection waits for connection-loss classification."""

	def setUp(self) -> None:
		self.controller = MagicMock(spec_set=("name", "started", "wait", "poll", "terminate"))
		self.controller.started = True
		self.controller.poll.return_value = 0
		self.conn = MagicMock(spec_set=("closed", "remoteService", "close"))
		self.conn.closed = True
		self.error = EOFError("connection closed during root lookup")
		self.enterContext(
			patch.object(
				type(self.conn),
				"remoteService",
				new_callable=PropertyMock,
				create=True,
				side_effect=self.error,
			),
		)
		self.session = AddonSession(self.controller)
		with self.session._stateChanged:
			self.session._setState(SessionState.STARTING)
			self.session._conn = self.conn
		self.waitingForClassification = threading.Event()
		self.waitCalls = 0
		self.realWait = self.session._waitForStartupStep
		self.enterContext(patch.object(self.session, "_waitForStartupStep", side_effect=self.waitForStep))
		self.lookupErrors: list[BaseException] = []

	def waitForStep(self, predicate: Callable[[], bool], deadline: float) -> None:
		self.waitCalls += 1
		if self.waitCalls == 2:
			# The first wait receives the lookup exception; the second must await classification.
			self.waitingForClassification.set()
		return self.realWait(predicate, deadline)

	def fetchRoot(self) -> None:
		try:
			self.session._fetchHostRoot(time.monotonic() + _TIMEOUT)
		except BaseException as error:  # noqa: BLE001 -- report worker errors in the test thread.
			self.lookupErrors.append(error)

	def classifyConnectionLoss(self) -> None:
		worker = threading.Thread(target=self.fetchRoot, name="test root lookup connection loss", daemon=True)
		worker.start()
		try:
			self.assertTrue(
				self.waitingForClassification.wait(_TIMEOUT),
				"Lookup did not await classification",
			)
			with self.session._stateChanged:
				self.assertIsNone(self.session.failure)
				self.assertIs(self.session.state, SessionState.STARTING)
			self.session._onControlConnectionLost()
		finally:
			assertThreadsStopped(self, worker)
		self.assertEqual(len(self.lookupErrors), 1)
		launchError = cast("HostLaunchError", self.lookupErrors[0])
		self.assertIsInstance(launchError, HostLaunchError)
		self.assertIs(launchError.failure, self.session.failure)
		self.assertIs(launchError.__cause__, self.error)
		self.assertTrue(waitForState(self.session, SessionState.FAILED))
		self.controller.terminate.assert_called_once_with()

	def test_hostExitTakesPrecedenceOverLookupFailure(self) -> None:
		self.controller.wait.return_value = 7
		self.classifyConnectionLoss()
		self.assertIsInstance(self.session.failure, UnexpectedHostExitFailure)
		self.assertEqual(cast("UnexpectedHostExitFailure", self.session.failure).exitStatus, 7)

	def test_unconfirmedExitTakesPrecedenceOverLookupFailure(self) -> None:
		self.controller.wait.return_value = None
		self.classifyConnectionLoss()
		self.assertIsInstance(self.session.failure, ControlConnectionLostFailure)


class TestConnectionLossOwnership(unittest.TestCase):
	"""Connection-loss classification must respect ownership changes during the exit wait."""

	def setUp(self) -> None:
		self.controller = MagicMock(spec_set=("name", "wait"))
		self.controller.name = "name"
		self.session = AddonSession(self.controller)
		self.conn = MagicMock(spec_set=("closed",))
		self.conn.closed = True
		with self.session._stateChanged:
			self.session._setState(SessionState.STARTING)
			self.session._conn = self.conn
		self.waitEntered = threading.Event()
		self.releaseWait = threading.Event()
		self.exitStatus: int | None = None
		self.controller.wait.side_effect = self.waitForExit
		self.workerErrors: list[BaseException] = []
		# These tests exercise the handoff to cleanup without starting another worker.
		self.stopHost = self.enterContext(patch.object(self.session, "_stopHost"))

	def waitForExit(self, timeout: float) -> int | None:
		self.waitEntered.set()
		if not self.releaseWait.wait(_TIMEOUT):
			raise AssertionError("Test did not release the exit wait")
		return self.exitStatus

	def handleConnectionLoss(self) -> None:
		try:
			self.session._onControlConnectionLost()
		except BaseException as error:  # noqa: BLE001 -- report worker errors on the test thread.
			self.workerErrors.append(error)

	def startConnectionLossHandler(self) -> None:
		self.worker = threading.Thread(
			target=self.handleConnectionLoss,
			name="test connection loss ownership",
			daemon=True,
		)
		self.worker.start()
		self.addCleanup(self.releaseAndJoinWorker)
		self.assertTrue(self.waitEntered.wait(_TIMEOUT), "Connection-loss handler did not wait for exit")
		self.assertTrue(self.session._controlConnectionLost)

	def releaseAndJoinWorker(self) -> None:
		self.releaseWait.set()
		assertThreadsStopped(self, self.worker)

	def finishConnectionLossHandler(self) -> None:
		self.releaseAndJoinWorker()
		self.assertEqual(self.workerErrors, [])
		self.controller.wait.assert_called_once_with(self.session._exitConfirmGrace)

	def test_exitObservationErrorFailsSessionAndRequestsCleanup(self) -> None:
		"""A failed exit wait must not leave a disconnected session marked READY."""
		with self.session._stateChanged:
			self.session._setState(SessionState.READY)
		error = OSError("could not observe host exit")
		self.controller.wait.side_effect = error

		self.session._onControlConnectionLost()

		self.assertIs(self.session.state, SessionState.FAILING)
		self.assertIsInstance(self.session.failure, HostExitObservationFailure)
		diagnostic = cast("HostExitObservationFailure", self.session.failure).error
		self.assertEqual(diagnostic.typeName, "builtins.OSError")
		self.assertEqual(diagnostic.message, "could not observe host exit")
		self.assertTrue(diagnostic.traceback)
		self.assertEqual(diagnostic.traceback[0].qualname, "AddonSession._onControlConnectionLost")
		self.controller.wait.assert_called_once_with(self.session._exitConfirmGrace)
		self.stopHost.assert_called_once_with()

	def test_cleanupClaimedDuringWaitPreventsFailure(self) -> None:
		with self.session._stateChanged:
			self.session._setState(SessionState.READY)
		self.startConnectionLossHandler()
		with self.session._stateChanged:
			self.session._setState(SessionState.STOPPING)
			self.session._stopClaimed = True
			# Model the interval before the claimed shutdown worker takes the connection.
			self.assertIs(self.session._conn, self.conn)
		self.finishConnectionLossHandler()
		self.assertIs(self.session.state, SessionState.STOPPING)
		self.assertIsNone(self.session.failure)
		self.stopHost.assert_not_called()

	def test_pendingStartupStopDoesNotSuppressConnectionLoss(self) -> None:
		with self.session._stateChanged:
			# Stop is pending while startup finishes; nobody owns cleanup yet.
			self.session._shutdownTimeout = _SHORT_GRACE
			self.session._setState(SessionState.STOPPING)
		self.exitStatus = 7
		self.startConnectionLossHandler()
		self.assertFalse(self.session._stopClaimed)
		self.finishConnectionLossHandler()
		self.assertIs(self.session.state, SessionState.FAILING)
		self.assertIsInstance(self.session.failure, UnexpectedHostExitFailure)
		self.assertEqual(cast("UnexpectedHostExitFailure", self.session.failure).exitStatus, 7)
		self.stopHost.assert_called_once_with()

	def test_otherFailureDuringWaitIsPreserved(self) -> None:
		self.startConnectionLossHandler()
		originalFailure = StartTimeoutFailure(_SHORT_GRACE)
		self.session._fail(originalFailure, stopHost=False)
		with patch.object(self.session, "_fail", wraps=self.session._fail) as fail:
			self.finishConnectionLossHandler()
			fail.assert_not_called()
		self.assertIs(self.session.state, SessionState.FAILING)
		self.assertIs(self.session.failure, originalFailure)
		self.stopHost.assert_not_called()

	def test_connectionLossStopsWatchdog(self) -> None:
		"""The heartbeat watchdog must not fail the session during control connection loss diagnosis."""
		with self.session._stateChanged:
			self.session._setState(SessionState.READY)
		send = queue.Queue()
		watchdog = threading.Thread(target=self.session._watchHeartbeats, args=(send,), daemon=True)
		watchdog.start()
		# Check that the watchdog has actually started
		self.assertEqual(send.get(timeout=_SHORT_GRACE).id, 0)
		self.startConnectionLossHandler()
		watchdog.join(_TIMEOUT)
		self.assertFalse(watchdog.is_alive())
		self.assertIs(self.session.state, SessionState.READY)
		self.assertIsNone(self.session.failure)
		self.stopHost.assert_not_called()
		self.finishConnectionLossHandler()
		self.assertIs(self.session.state, SessionState.FAILING)
		self.assertIsInstance(self.session.failure, ControlConnectionLostFailure)
		self.stopHost.assert_called_once_with()


class TestAddonSessionLaunch(unittest.TestCase):
	"""Launching a session and waiting for readiness, over the thread-backed controller."""

	def makeSession(self, controller: ThreadHostController | None = None) -> AddonSession:
		self.controller = controller if controller is not None else ThreadHostController("name")
		session = AddonSession(self.controller)
		addStopSessionToCleanup(self, session)
		return session

	def test_invalidExitConfirmGraceIsRejected(self) -> None:
		"""Passing a non-positive or infinite value to ``AddonSession()`` fails."""
		controller = MagicMock()
		for exitConfirmGrace in INVALID_TIMEOUTS:
			with self.subTest(exitConfirmGrace=exitConfirmGrace), self.assertRaises(ValueError):
				AddonSession(controller, exitConfirmGrace=exitConfirmGrace)

	def test_invalidStartTimeoutIsRejected(self) -> None:
		"""Passing a non-positive or infinite value to ``AddonSession()`` fails."""
		controller = MagicMock()
		for startTimeout in INVALID_TIMEOUTS:
			with self.subTest(startTimeout=startTimeout), self.assertRaises(ValueError):
				AddonSession(controller, startTimeout=startTimeout)

	def test_invalidStopTimeoutIsRejected(self) -> None:
		"""Passing a non-positive or infinite value to ``AddonSession()`` fails."""
		controller = MagicMock()
		for stopTimeout in INVALID_TIMEOUTS:
			with self.subTest(stopTimeout=stopTimeout), self.assertRaises(ValueError):
				AddonSession(controller, stopTimeout=stopTimeout)

	def test_startRejectsInvalidTimeout(self) -> None:
		"""Passing a non-positive or infinite value to ``AddonSession.start`` fails."""
		controller = MagicMock()
		session = AddonSession(controller)
		for timeout in INVALID_TIMEOUTS:
			with self.subTest(timeout=timeout):
				with self.assertRaises(ValueError):
					session.start(timeout=timeout)
				controller.start.assert_not_called()
				controller.reset_mock()
				self.assertIs(session.state, SessionState.NEW)

	def test_stopRejectsInvalidTimeout(self) -> None:
		"""Passing a non-positive or infinite value to ``AddonSession.start`` fails."""
		session = AddonSession(MagicMock())
		for timeout, state in itertools.product(INVALID_TIMEOUTS, SessionState):
			with (
				patch.object(session, "_state", new=state),
				patch.object(session, "_stopHost") as stopHost,
				self.subTest(timeout=timeout),
			):
				with self.assertRaises(ValueError):
					session.stop(timeout=timeout)
				self.assertIs(session.state, state)
				stopHost.assert_not_called()

	def test_startTimeoutValue(self) -> None:
		session = AddonSession(MagicMock(), startTimeout=1.23)
		with (
			patch("_art.session.addonSession.time", SimpleNamespace(monotonic=MagicMock(return_value=0.0))),
			patch.object(session, "_connectHost", side_effect=RuntimeError) as connectHost,
		):
			with self.assertRaises(HostLaunchError):
				session.start()
			connectHost.assert_called_once_with(1.23)
			connectHost.reset_mock()
			session._state = SessionState.NEW
			with self.assertRaises(HostLaunchError):
				session.start(timeout=None)
			connectHost.assert_called_once_with(1.23)
			connectHost.reset_mock()
			session._state = SessionState.NEW
			with self.assertRaises(HostLaunchError):
				session.start(timeout=4.56)
			connectHost.assert_called_once_with(4.56)

	def test_stopTimeoutValue(self) -> None:
		session = AddonSession(MagicMock(), stopTimeout=1.23)
		session._state = SessionState.READY

		def stop(timeout: float) -> None:
			with session._stateChanged:
				session._setState(SessionState.STOPPED)
				session._stopClaimed = session._cleanupClaimed = False

		with patch.object(session, "_doShutdown", side_effect=stop) as doShutdown:
			session.stop()
			doShutdown.assert_called_once_with(1.23)
			doShutdown.reset_mock()
			session._state = SessionState.READY
			session.stop(timeout=None)
			doShutdown.assert_called_once_with(1.23)
			doShutdown.reset_mock()
			session._state = SessionState.READY
			session.stop(timeout=4.56)
			doShutdown.assert_called_once_with(4.56)

	def test_newSessionIsNotReady(self) -> None:
		"""Nothing is reachable before the session has been started."""
		session = self.makeSession()
		self.assertIs(session.state, SessionState.NEW)
		with self.assertRaises(RuntimeError):
			_ = session.hostRoot

	def test_sessionBecomesReady(self) -> None:
		"""A host that signals readiness takes the session to ``READY``, and can be reached."""
		session = self.makeSession()
		startWithin(self, session)
		self.assertIs(session.state, SessionState.READY)
		self.assertIsNone(session.failure)
		self.assertEqual(session.hostRoot.ping(), "pong")

	def test_reportedFailureAbortsLaunch(self) -> None:
		"""A host that reports a failed launch fails the session, and is stopped."""
		FAILURE_REASON = "component failed to load"
		session = self.makeSession(
			ThreadHostController(
				name="name",
				run=makeHostRun(lambda conn: entrypoint._signalReadiness(conn, FAILURE_REASON)),
			),
		)
		with self.assertRaises(HostLaunchError) as cm:
			startWithin(self, session)
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		self.assertIn(FAILURE_REASON, str(cm.exception))
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertIsInstance(session.failure, HostReportedStartupFailure)
		self.assertEqual(cast("HostReportedStartupFailure", session.failure).reason, FAILURE_REASON)
		self.assertIsNotNone(self.controller.wait(_TIMEOUT))
		with self.assertRaises(RuntimeError):
			_ = session.hostRoot

	def test_laterSignalDoesNotChangeTheOutcome(self) -> None:
		"""A failure reported after a successful launch is ignored."""
		lateSignalSent = threading.Event()

		def body(conn: Connection) -> None:
			entrypoint._signalReadiness(conn)
			# Synchronous, so that core has handled it before the test looks.
			conn.remoteService._ready("late failure")
			lateSignalSent.set()

		session = self.makeSession(ThreadHostController(name="name", run=makeHostRun(body)))
		startWithin(self, session)
		self.assertTrue(lateSignalSent.wait(_TIMEOUT))
		self.assertIs(session.state, SessionState.READY)
		self.assertIsNone(session.failure)

	def test_controllerFailureAbortsLaunch(self) -> None:
		"""A host that cannot be started at all fails the session."""
		FAILURE_REASON = "no host for you"
		controller = MagicMock()
		controller.start.side_effect = OSError(FAILURE_REASON)
		session = AddonSession(controller)
		with self.assertRaises(HostLaunchError):
			session.start()
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		failure = cast("StartupOperationFailure", session.failure)
		self.assertIsInstance(failure, StartupOperationFailure)
		self.assertIs(failure.operation, StartupOperation.START_HOST)
		self.assertIn(FAILURE_REASON, str(failure.error))
		self.assertTrue(waitForState(session, SessionState.FAILED))
		controller.terminate.assert_called()

	def test_startingTwiceIsRefused(self) -> None:
		"""A session launches one host, once."""
		session = self.makeSession()
		startWithin(self, session)
		with self.assertRaises(RuntimeError):
			session.start()

	def test_stopStopsTheHost(self) -> None:
		"""Closing a ready session stops its host."""
		session = self.makeSession()
		startWithin(self, session)
		session.stop()
		self.assertIs(session.state, SessionState.STOPPED)
		self.assertIsNotNone(self.controller.wait(_TIMEOUT))
		with self.assertRaises(RuntimeError):
			_ = session.hostRoot

	def test_blockedShutdownDeliveryDoesNotPreventTermination(self) -> None:
		"""Shutdown grace expires even when sending the shutdown request is blocked."""
		session = self.makeSession()
		startWithin(self, session)
		deliveryStarted = threading.Event()
		releaseDelivery = threading.Event()
		terminationStarted = threading.Event()
		deliveryThreads: list[threading.Thread] = []
		hostStatusAtTermination: list[int | None] = []
		stopErrors: list[Exception] = []
		realTerminate = self.controller.terminate

		def blockedDelivery() -> None:
			deliveryThreads.append(threading.current_thread())
			deliveryStarted.set()
			# Only test cleanup releases this; no worker timeout can trigger escalation.
			releaseDelivery.wait()

		def terminate() -> None:
			hostStatusAtTermination.append(self.controller.poll())
			terminationStarted.set()
			realTerminate()

		def stop() -> None:
			try:
				session.stop(timeout=_SHORT_GRACE)
			except Exception as e:  # noqa: BLE001 -- report failures on the test thread.
				stopErrors.append(e)

		stopper = threading.Thread(target=stop, name="test blocked shutdown delivery", daemon=True)
		with (
			patch("_art.session.addonSession.rpyc.async_", return_value=blockedDelivery),
			patch.object(self.controller, "terminate", side_effect=terminate),
		):
			stopper.start()
			try:
				self.assertTrue(deliveryStarted.wait(_TIMEOUT), "Shutdown delivery was not attempted")
				self.assertTrue(
					terminationStarted.wait(_TIMEOUT),
					"Blocked shutdown delivery prevented forced termination",
				)
				self.assertFalse(releaseDelivery.is_set())
				self.assertEqual(hostStatusAtTermination, [None])
				self.assertTrue(waitForState(session, SessionState.FAILING, SessionState.FAILED))
				self.assertIsInstance(session.failure, StopTimeoutFailure)
			finally:
				releaseDelivery.set()
				assertThreadsStopped(self, stopper, *deliveryThreads)
				self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertEqual(len(stopErrors), 1)
		self.assertIsInstance(stopErrors[0], HostShutdownError)
		self.assertIn("Shutdown failed: Host shutdown did not complete within", str(stopErrors[0]))
		self.assertIsNotNone(self.controller.wait(_TIMEOUT))

	def test_ignoredShutdownTimesOutAndTerminatesHost(self) -> None:
		"""A delivered but ignored shutdown request exhausts the host's grace period."""
		session = self.makeSession()
		startWithin(self, session)
		shutdownReceived = threading.Event()
		hostStatusAtTermination: list[int | None] = []
		stopErrors: list[Exception] = []
		realTerminate = self.controller.terminate

		def ignoreShutdown(service: HostRootService) -> None:
			shutdownReceived.set()

		def terminate() -> None:
			hostStatusAtTermination.append(self.controller.poll())
			realTerminate()

		def stop() -> None:
			try:
				session.stop(timeout=_SHORT_GRACE)
			except Exception as error:  # noqa: BLE001 -- assert background errors on the test thread.
				stopErrors.append(error)

		stopper = threading.Thread(target=stop, name="test ignored shutdown", daemon=True)
		with (
			patch.object(HostRootService, "exposed_shutdown", new=ignoreShutdown),
			patch.object(self.controller, "terminate", side_effect=terminate) as terminateHost,
		):
			stopper.start()
			try:
				self.assertTrue(shutdownReceived.wait(_TIMEOUT), "Host did not receive shutdown")
				assertThreadsStopped(self, stopper)
				self.assertTrue(waitForState(session, SessionState.FAILED))
				self.assertIsNotNone(self.controller.wait(_TIMEOUT))
				terminateHost.assert_called_once_with()
			finally:
				# Also release the host if a regression prevented escalation.
				realTerminate()
				assertThreadsStopped(self, stopper)
		self.assertEqual(hostStatusAtTermination, [None])
		self.assertEqual(session.failure, StopTimeoutFailure(_SHORT_GRACE))
		self.assertEqual(len(stopErrors), 1)
		self.assertIsInstance(stopErrors[0], HostShutdownError)
		self.assertIs(cast("HostShutdownError", stopErrors[0]).failure, session.failure)

	def test_stopPassesThroughStopping(self) -> None:
		"""The host is stopped while the session is ``STOPPING``, so its exit is expected rather than a failure."""
		session = self.makeSession()
		startWithin(self, session)
		statesWhenTerminated: list[SessionState] = []
		realShutdown = HostRootService.shutdown

		def shutdown(service: HostRootService) -> None:
			statesWhenTerminated.append(session.state)
			realShutdown(service)

		with patch.object(HostRootService, "exposed_shutdown", new=shutdown):
			session.stop()
		self.assertEqual(statesWhenTerminated[0], SessionState.STOPPING)
		self.assertIs(session.state, SessionState.STOPPED)

	def test_concurrentStopWaitsForShutdown(self) -> None:
		"""A second stop caller waits while the host is still finalizing."""
		session = self.makeSession()
		startWithin(self, session)
		shutdownStarted = threading.Event()
		releaseShutdown = threading.Event()
		secondWaitEntered = threading.Event()
		secondStopFinished = threading.Event()
		predicateResults: list[bool] = []
		stopErrors: list[Exception] = []
		realShutdown = HostRootService.shutdown
		realWaitFor = session._stateChanged.wait_for

		def shutdown(service: HostRootService) -> None:
			shutdownStarted.set()
			releaseShutdown.wait()
			realShutdown(service)

		def waitFor[R](predicate: Callable[[], R], timeout: float | None = None) -> R:
			if threading.current_thread() is secondStopper:
				# Record the actual predicate result while its state lock is held.
				predicateResults.append(bool(predicate()))
				secondWaitEntered.set()
			return realWaitFor(predicate, timeout)

		def stop(finished: threading.Event | None = None) -> None:
			try:
				session.stop(timeout=_TIMEOUT * 3)
			except Exception as e:  # noqa: BLE001 -- report failures on the test thread.
				stopErrors.append(e)
			finally:
				if finished is not None:
					finished.set()

		firstStopper = threading.Thread(target=stop, name="test first stop", daemon=True)
		secondStopper = threading.Thread(
			target=stop,
			args=(secondStopFinished,),
			name="test concurrent stop",
			daemon=True,
		)
		startedThreads: list[threading.Thread] = []
		with (
			patch.object(HostRootService, "exposed_shutdown", new=shutdown),
			patch.object(session._stateChanged, "wait_for", new=waitFor),
		):
			try:
				firstStopper.start()
				startedThreads.append(firstStopper)
				self.assertTrue(shutdownStarted.wait(_TIMEOUT), "Host shutdown was not entered")
				secondStopper.start()
				startedThreads.append(secondStopper)
				self.assertTrue(secondWaitEntered.wait(_TIMEOUT), "Second stop did not reach its wait")
				self.assertEqual(
					predicateResults,
					[False],
					"STOPPING incorrectly satisfied the stop predicate",
				)
				self.assertFalse(
					secondStopFinished.wait(_SHORT_GRACE),
					"Second stop returned during finalization",
				)
				self.assertIs(session.state, SessionState.STOPPING)
			finally:
				releaseShutdown.set()
				assertThreadsStopped(self, *startedThreads)
		self.assertEqual(stopErrors, [])
		self.assertTrue(secondStopFinished.is_set())
		self.assertIs(session.state, SessionState.STOPPED)
		self.assertEqual(self.controller.wait(_TIMEOUT), 0)

	def test_stopIsIdempotent(self) -> None:
		"""Stopping twice, or stopping a session that was never started, is not an error."""
		session = self.makeSession()
		session.stop()
		session.stop()
		self.assertIs(session.state, SessionState.STOPPED)

	def test_stopKeepsAFailedSessionFailed(self) -> None:
		"""Stopping after a failure does not hide the failure."""
		session = self.makeSession(
			ThreadHostController(
				name="name",
				run=makeHostRun(lambda conn: entrypoint._signalReadiness(conn, "boom")),
			),
		)
		with self.assertRaises(HostLaunchError):
			startWithin(self, session)
		self.assertTrue(waitForState(session, SessionState.FAILED))
		session.stop()
		self.assertIs(session.state, SessionState.FAILED)

	def test_stopOnFailingSessionReturnsBeforeTermination(self) -> None:
		"""Stopping an already-failing session neither raises nor waits for cleanup."""
		session = self.makeSession()
		startWithin(self, session)
		terminationStarted = threading.Event()
		releaseTermination = threading.Event()
		stopFinished = threading.Event()
		stopErrors: list[Exception] = []
		cleanupThreads: list[threading.Thread] = []
		realTerminate = self.controller.terminate

		def terminate() -> None:
			cleanupThreads.append(threading.current_thread())
			terminationStarted.set()
			releaseTermination.wait()
			realTerminate()

		def stop() -> None:
			try:
				session.stop()
			except Exception as e:  # noqa: BLE001 -- assert the outcome on the test thread.
				stopErrors.append(e)
			finally:
				stopFinished.set()

		stopper = threading.Thread(target=stop, name="test stop on failing session", daemon=True)
		failure = ControlConnectionLostFailure(123)
		with patch.object(self.controller, "terminate", new=terminate):
			try:
				session._fail(failure)
				self.assertTrue(terminationStarted.wait(_TIMEOUT))
				self.assertIs(session.state, SessionState.FAILING)
				stopper.start()
				self.assertTrue(stopFinished.wait(_TIMEOUT), "Stop waited for existing failure cleanup")
				self.assertEqual(stopErrors, [])
				self.assertFalse(releaseTermination.is_set())
				self.assertIs(session.state, SessionState.FAILING)
				self.assertEqual(session.failure, failure)
			finally:
				releaseTermination.set()
				if stopper.ident is not None:
					assertThreadsStopped(self, stopper)
				assertThreadsStopped(self, *cleanupThreads)
		self.assertTrue(waitForState(session, SessionState.FAILED))

	def test_stopWhileStartingIsCooperative(self) -> None:
		isStarting = threading.Event()
		finishStarting = threading.Event()
		self.addCleanup(isStarting.set)
		self.addCleanup(finishStarting.set)
		controller = ThreadHostController("name")
		realStart = controller.start

		def start() -> Stream:
			isStarting.set()
			finishStarting.wait(_TIMEOUT)
			return realStart()

		controller.start = start
		session = self.makeSession(controller)

		def stop() -> None:
			isStarting.wait(_TIMEOUT)
			threading.Thread(target=session.stop, kwargs={"timeout": 0.42}).start()
			finishStarting.set()

		threading.Thread(target=stop, daemon=True).start()
		with (
			patch.object(session, "_doShutdown", wraps=session._doShutdown) as mockDoShutdown,
			patch.object(
				session,
				"_doCooperativeShutdown",
				wraps=session._doCooperativeShutdown,
			) as mockDoCooperativeShutdown,
		):
			with self.assertRaises(HostLaunchError):
				startWithin(self, session)
			mockDoShutdown.assert_called_once_with(0.42)
			mockDoCooperativeShutdown.assert_called_once()
		self.assertTrue(waitForState(session, SessionState.STOPPED))

	def disconnectBetweenHostFailureReportAndDetection(self, stopWhileStarting: bool) -> None:
		FAILURE_REASON = "Something went wrong"
		session = self.makeSession(
			ThreadHostController(
				"Name",
				run=makeHostRun(lambda conn: entrypoint._signalReadiness(conn, FAILURE_REASON), serve=False),
			),
		)
		releaseWait = threading.Event()
		self.addCleanup(releaseWait.set)
		releaseStop = threading.Event()
		self.addCleanup(releaseStop.set)
		stopExceptions: list[HostShutdownError] = []
		realServe = session._serveControlConnection
		realWaitForReady = session._waitForReady
		realConnectionLost = session._onControlConnectionLost

		def serve() -> None:
			releaseStop.set()
			self.assertTrue(waitForState(session, SessionState.STOPPING))
			realServe()

		def waitForReady(deadline: float) -> None:
			self.assertTrue(releaseWait.wait(_TIMEOUT))
			realWaitForReady(deadline)

		def connectionLost() -> None:
			realConnectionLost()
			releaseWait.set()

		def stop() -> None:
			self.assertTrue(releaseStop.wait(_TIMEOUT))
			with self.assertRaises(HostShutdownError) as caught:
				session.stop()
			stopExceptions.append(caught.exception)

		stopper = threading.Thread(target=stop, daemon=True)

		if stopWhileStarting:
			stopper.start()
			self.enterContext(patch.object(session, "_serveControlConnection", new=serve))

		with (
			patch.object(session, "_waitForReady", new=waitForReady),
			patch.object(session, "_onControlConnectionLost", new=connectionLost),
			self.assertRaises(HostLaunchError) as caught,
		):
			session.start()
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		failure = cast("HostReportedStartupFailure", session.failure)
		self.assertIsInstance(failure, HostReportedStartupFailure)
		self.assertEqual(failure.reason, FAILURE_REASON)
		self.assertIs(caught.exception.failure, failure)
		if stopWhileStarting:
			assertThreadsStopped(self, stopper)
			self.assertIs(stopExceptions[0].failure, failure)
		self.assertTrue(waitForState(session, SessionState.FAILED))

	def test_connectionLossAfterHostReportedStartupFailureIsIgnored(self) -> None:
		"""Connection loss must not override host reported startup failure, regardless of processing order."""
		for stopWhileStarting in (False, True):
			with self.subTest(stopWhileStarting=stopWhileStarting):
				self.disconnectBetweenHostFailureReportAndDetection(stopWhileStarting)

	def test_noneRootServiceIsRejected(self) -> None:
		"""A host that returns None as its root service fails startup."""

		def body(conn: Connection) -> None:
			assert conn._conn is not None
			conn._conn._HANDLERS[rpyc.core.consts.HANDLE_GETROOT] = lambda conn: None
			entrypoint._signalReadiness(conn)

		session = self.makeSession(ThreadHostController("name", makeHostRun(body)))
		with self.assertRaises(HostLaunchError) as caught:
			session.start()
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		failure = session.failure
		self.assertIsInstance(failure, InvalidHostRootServiceFailure)
		self.assertIs(caught.exception.failure, failure)
		self.assertTrue(waitForState(session, SessionState.FAILED))

	def test_HostRaisingDuringShutdownFailsSession(self) -> None:
		"""A failure during host termination should still fail the session, even if the host exits."""
		realTerminate = HostRootService.terminate

		def terminate(self: HostRootService) -> None:
			if self.terminated:
				return
			realTerminate(self)
			raise RuntimeError("Something went wrong!")

		session = self.makeSession()
		session.start()
		self.assertIs(session.state, SessionState.READY)
		with (
			patch("_art.host.rootService.HostRootService.terminate", new=terminate),
			self.assertRaises(HostShutdownError) as caught,
		):
			session.stop()
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		failure = cast("HostShutdownExitFailure", session.failure)
		self.assertIsInstance(failure, HostShutdownExitFailure)
		self.assertEqual(failure.exitStatus, 1)
		self.assertIs(caught.exception.failure, failure)
		self.assertTrue(waitForState(session, SessionState.FAILED))


class TestConcurrentShutdown(unittest.TestCase):
	"""Exercise stop ownership and startup handoff without live transport threads."""

	def setUp(self) -> None:
		self.exitWaitEntered = threading.Event()
		self.releaseExit = threading.Event()
		self.connectionClosed = threading.Event()
		self.controller = MagicMock(spec_set=("name", "started", "terminate", "poll", "wait"))
		self.controller.started = True
		self.controller.wait.side_effect = self.waitForExit
		self.controller.poll.return_value = 0
		self.conn = MagicMock(spec_set=("closed", "close"))
		self.conn.closed = False
		self.conn.close.side_effect = self.connectionClosed.set
		self.hostRoot = SimpleNamespace(shutdown=MagicMock())
		self.session = AddonSession(self.controller)
		self.clock = SimpleNamespace(monotonic=MagicMock(return_value=100.0))
		self.enterContext(patch("_art.session.addonSession.time", self.clock))
		self.enterContext(patch("_art.session.addonSession.rpyc.async_", return_value=MagicMock()))
		self.enterContext(patch.object(self.session, "_connectHost", return_value=self.conn))
		self.enterContext(
			patch.object(self.session, "_serveControlConnection", side_effect=self.serveControlConnection),
		)
		self.fetchRoot = self.enterContext(
			patch.object(self.session, "_fetchHostRoot", return_value=self.hostRoot),
		)
		self.realWaitFor = self.session._stateChanged.wait_for
		self.enterContext(patch.object(self.session._stateChanged, "wait_for", side_effect=self.waitForState))
		self.realShutdown = self.session._doShutdown
		self.shutdown = self.enterContext(
			patch.object(self.session, "_doShutdown", side_effect=self.doShutdown),
		)
		self.realCooperativeShutdown = self.session._doCooperativeShutdown
		self.enterContext(
			patch.object(self.session, "_doCooperativeShutdown", side_effect=self.doCooperativeShutdown),
		)
		self.threads: list[threading.Thread] = []
		self.waiting: dict[str, threading.Event] = {}
		self.errors: dict[str, list[Exception]] = {}
		self.workerErrors: list[Exception] = []
		self.addCleanup(self.finishThreads)

	def serveControlConnection(self) -> None:
		# Readiness is signalled explicitly by the test; no transport loop is needed.
		self.threads.append(threading.current_thread())

	def waitForExit(self, timeout: float) -> int:
		self.exitWaitEntered.set()
		self.releaseExit.wait()
		return 0

	def waitForState[R](self, predicate: Callable[[], R], timeout: float | None = None) -> R:
		if (event := self.waiting.get(threading.current_thread().name)) is not None:
			event.set()
		return self.realWaitFor(predicate, timeout)

	def doShutdown(self, timeout: float) -> None:
		self.threads.append(threading.current_thread())
		try:
			self.realShutdown(timeout)
		except Exception as error:  # noqa: BLE001 -- surface worker errors on the test thread.
			self.workerErrors.append(error)

	def doCooperativeShutdown(self, *args: object) -> None:
		self.threads.append(threading.current_thread())
		try:
			self.realCooperativeShutdown(*args)  # ty: ignore[invalid-argument-type]
		except Exception as error:  # noqa: BLE001 -- surface worker errors on the test thread.
			self.workerErrors.append(error)

	def runCall(self, name: str, operation: Callable[..., object], kwargs: dict[str, object]) -> None:
		try:
			operation(**kwargs)
		except Exception as error:  # noqa: BLE001 -- assert caller outcomes on the test thread.
			self.errors[name].append(error)

	def startCall[**P](
		self,
		name: str,
		operation: Callable[P, object],
		/,
		*args: P.args,
		**kwargs: P.kwargs,
	) -> threading.Thread:
		"""Start a caller and wait until it reaches a condition wait in the session."""
		self.waiting[name] = threading.Event()
		self.errors[name] = []
		thread = threading.Thread(target=self.runCall, args=(name, operation, kwargs), name=name, daemon=True)
		self.threads.append(thread)
		thread.start()
		self.assertTrue(self.waiting[name].wait(_TIMEOUT), f"{name} did not reach its state wait")
		return thread

	def makeReady(self) -> None:
		with self.session._stateChanged:
			self.session._conn = self.conn
			self.enterContext(patch.object(self.session, "_hostRoot", new=self.hostRoot))
			self.session._setState(SessionState.STARTING)
			self.session._setState(SessionState.READY)

	def finishThreads(self) -> None:
		self.releaseExit.set()
		self.session._onReady(None)
		# Joining callers first lets them finish creating any shutdown workers.
		for thread in self.threads:
			assertThreadsStopped(self, thread)
		self.assertEqual(self.workerErrors, [])

	def test_concurrentStopKeepsFirstTimeout(self) -> None:
		"""A later stop caller cannot replace the grace chosen by the first caller."""
		self.makeReady()
		first = self.startCall("first stop", self.session.stop, timeout=10.0)
		self.assertTrue(self.exitWaitEntered.wait(_TIMEOUT))
		second = self.startCall("second stop", self.session.stop, timeout=20.0)
		self.assertEqual(self.session._shutdownTimeout, 10.0)
		self.releaseExit.set()
		assertThreadsStopped(self, first, second)
		self.assertEqual(self.errors, {"first stop": [], "second stop": []})
		self.shutdown.assert_called_once_with(10.0)
		self.controller.wait.assert_called_once_with(10.0)
		self.assertIs(self.session.state, SessionState.STOPPED)

	def test_concurrentStopCallersReceiveSameFailure(self) -> None:
		"""Callers already participating in shutdown share the recorded failure."""
		self.makeReady()
		first = self.startCall("first stop", self.session.stop, timeout=10.0)
		self.assertTrue(self.exitWaitEntered.wait(_TIMEOUT))
		second = self.startCall("second stop", self.session.stop, timeout=20.0)
		failure = ControlConnectionLostFailure(_SHORT_GRACE)
		self.session._fail(failure)
		assertThreadsStopped(self, first, second)
		for name in ("first stop", "second stop"):
			self.assertEqual(len(self.errors[name]), 1)
			self.assertIsInstance(self.errors[name][0], HostShutdownError)
			self.assertIs(cast("HostShutdownError", self.errors[name][0]).failure, failure)
		self.assertIs(self.session.failure, failure)
		self.shutdown.assert_called_once_with(10.0)

	def test_pendingStopReceivesFullGraceAfterStartup(self) -> None:
		"""Time spent awaiting readiness does not consume or cap shutdown grace."""
		starter = self.startCall("startup", self.session.start, timeout=30.0)
		self.clock.monotonic.return_value = 110.0
		stopper = self.startCall("stop", self.session.stop, timeout=10.0)
		# Readiness arrives with one second left for startup, nineteen seconds after stop.
		self.clock.monotonic.return_value = 129.0
		self.session._onReady(None)
		self.assertTrue(self.exitWaitEntered.wait(_TIMEOUT))
		self.fetchRoot.assert_called_once_with(130.0)
		self.controller.wait.assert_called_once_with(10.0)
		self.releaseExit.set()
		assertThreadsStopped(self, starter, stopper)
		self.assertEqual(self.errors["stop"], [])
		self.assertEqual(len(self.errors["startup"]), 1)
		self.assertIsInstance(self.errors["startup"][0], HostLaunchError)
		self.assertIs(self.session.state, SessionState.STOPPED)
		self.assertIsNone(self.session.failure)

	def test_multipleStopsDuringStartupShareOneShutdown(self) -> None:
		"""Startup hands off once using the timeout from the first pending stop."""
		starter = self.startCall("startup", self.session.start, timeout=30.0)
		first = self.startCall("first stop", self.session.stop, timeout=10.0)
		second = self.startCall("second stop", self.session.stop, timeout=20.0)
		self.shutdown.assert_not_called()
		self.session._onReady(None)
		self.assertTrue(self.exitWaitEntered.wait(_TIMEOUT))
		self.releaseExit.set()
		assertThreadsStopped(self, starter, first, second)
		self.shutdown.assert_called_once_with(10.0)
		self.controller.wait.assert_called_once_with(10.0)
		self.assertEqual(self.errors["first stop"], [])
		self.assertEqual(self.errors["second stop"], [])
		self.assertEqual(len(self.errors["startup"]), 1)
		self.assertIsInstance(self.errors["startup"][0], HostLaunchError)
		self.assertIs(self.session.state, SessionState.STOPPED)

	def test_failureInterruptsCooperativeWait(self) -> None:
		"""An independent failure triggers cleanup while the cooperative worker still waits."""
		self.makeReady()
		stopper = self.startCall("stop", self.session.stop, timeout=30.0)
		self.assertTrue(self.exitWaitEntered.wait(_TIMEOUT))
		failure = ControlConnectionLostFailure(_SHORT_GRACE)
		self.session._fail(failure)
		assertThreadsStopped(self, stopper)
		self.assertTrue(self.connectionClosed.wait(_TIMEOUT), "Failure did not trigger immediate cleanup")
		self.assertFalse(self.releaseExit.is_set(), "Cooperative wait was already released")
		self.controller.terminate.assert_called_once_with()
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertIs(self.session.failure, failure)
		self.assertEqual(len(self.errors["stop"]), 1)
		stopError = cast("HostShutdownError", self.errors["stop"][0])
		self.assertIsInstance(stopError, HostShutdownError)
		self.assertIs(stopError.failure, failure)


class TestStartupFailureNotification(unittest.TestCase):
	"""Startup reports known failure without waiting for physical host termination."""

	def setUp(self) -> None:
		self.releaseHost = threading.Event()
		self.releaseTermination = threading.Event()
		self.terminationStarted = threading.Event()
		self.startFinished = threading.Event()
		self.startErrors: list[Exception] = []
		self.threads: list[threading.Thread] = []

	def startSession(self, hostBody: Callable[[Connection], None]) -> None:
		"""Start a thread-backed host, with failure cleanup held until test teardown."""
		self.controller = ThreadHostController(name="name", run=makeHostRun(hostBody))
		self.session = AddonSession(self.controller)
		realTerminate = self.controller.terminate

		def terminate() -> None:
			self.threads.append(threading.current_thread())
			self.terminationStarted.set()
			self.releaseTermination.wait()
			realTerminate()

		def start() -> None:
			try:
				self.session.start(timeout=_TIMEOUT * 4)
			except Exception as e:  # noqa: BLE001 -- inspected by the test thread.
				self.startErrors.append(e)
			finally:
				self.startFinished.set()

		def cleanup() -> None:
			self.releaseHost.set()
			self.releaseTermination.set()
			try:
				assertThreadsStopped(self, *self.threads)
			finally:
				realTerminate()

		self.enterContext(patch.object(self.controller, "terminate", new=terminate))
		self.addCleanup(cleanup)
		starter = threading.Thread(target=start, name="test failing startup", daemon=True)
		self.threads.append(starter)
		starter.start()

	def assertStartupReportsFailureBeforeTermination(self) -> None:
		"""Inject failure and check its report before allowing cleanup to finish."""
		failure = StartupOperationFailure(
			StartupOperation.COORDINATE_STARTUP,
			exception=RuntimeError("failure injected while starting"),
		)
		self.session._fail(failure)
		self.assertTrue(self.terminationStarted.wait(_TIMEOUT))
		self.assertTrue(self.startFinished.wait(_TIMEOUT), "Startup waited for termination to finish")
		self.assertIs(self.session.state, SessionState.FAILING)
		self.assertFalse(self.releaseTermination.is_set())
		self.assertEqual(len(self.startErrors), 1)
		self.assertIsInstance(self.startErrors[0], HostLaunchError)
		self.assertIn(str(failure.error), str(self.startErrors[0]))
		self.assertIsNone(self.session._hostRoot)

		self.releaseHost.set()
		self.releaseTermination.set()
		assertThreadsStopped(self, *self.threads)
		self.assertTrue(waitForState(self.session, SessionState.FAILED))
		self.assertIsNone(self.session._hostRoot)
		self.assertEqual(self.session.failure, failure)

	def test_readinessWaitReturnsWhileFailureCleanupIsBlocked(self) -> None:
		readinessWaitEntered = threading.Event()
		realWaitForReady = AddonSession._waitForReady

		def hostBody(conn: Connection) -> None:
			# Keep the host alive without reporting readiness.
			self.releaseHost.wait()

		def waitForReady(session: AddonSession, deadline: float) -> None:
			readinessWaitEntered.set()
			return realWaitForReady(session, deadline)

		self.enterContext(patch.object(AddonSession, "_waitForReady", new=waitForReady))
		self.startSession(hostBody)
		self.assertTrue(readinessWaitEntered.wait(_TIMEOUT))
		self.assertStartupReportsFailureBeforeTermination()

	def test_rootLookupReturnsWhileFailureCleanupIsBlocked(self) -> None:
		rootLookupEntered = threading.Event()
		realRemoteService = Connection.remoteService

		def hostBody(conn: Connection) -> None:
			entrypoint._signalReadiness(conn)
			self.releaseHost.wait()

		def remoteService[R: Service](conn: Connection[Service | None, R]) -> R | object:
			if isinstance(conn._localService, CoreRootService):
				self.threads.append(threading.current_thread())
				rootLookupEntered.set()
				self.releaseHost.wait()
				return object()  # A late result must not be published after failure.
			return realRemoteService.__get__(conn, type(conn))

		self.enterContext(patch.object(Connection, "remoteService", new=property(remoteService)))
		self.startSession(hostBody)
		self.assertTrue(rootLookupEntered.wait(_TIMEOUT))
		self.assertStartupReportsFailureBeforeTermination()


class TestShutdownErrors(unittest.TestCase):
	"""Shutdown failures with controlled controller outcomes and no live host resources."""

	def setUp(self) -> None:
		self.controller = MagicMock(spec_set=("name", "started", "terminate", "poll", "wait"))
		self.controller.started = True
		self.conn = MagicMock(spec_set=("closed", "close"))
		self.conn.closed = False
		self.connectionClosed = threading.Event()
		self.conn.close.side_effect = self.connectionClosed.set
		self.session = AddonSession(self.controller)
		with self.session._stateChanged:
			self.session._setState(SessionState.STARTING)
			self.session._setState(SessionState.STOPPING)
			self.session._conn = self.conn
			self.session._stopClaimed = True
		self.cooperativeThreads: list[threading.Thread] = []
		realCooperativeShutdown = self.session._doCooperativeShutdown

		def cooperativeShutdown(*args: object) -> None:
			self.cooperativeThreads.append(threading.current_thread())
			realCooperativeShutdown(*args)  # ty: ignore[invalid-argument-type]

		self.enterContext(patch.object(self.session, "_doCooperativeShutdown", new=cooperativeShutdown))

	def runShutdown(self) -> None:
		workerErrors: list[Exception] = []

		def shutdown() -> None:
			try:
				self.session._doShutdown(_SHORT_GRACE)
			except Exception as e:  # noqa: BLE001 -- surface background errors in test assertions.
				workerErrors.append(e)

		worker = threading.Thread(target=shutdown, name="test shutdown error", daemon=True)
		worker.start()
		try:
			self.assertTrue(self.connectionClosed.wait(_TIMEOUT), "Shutdown skipped connection cleanup")
			self.assertTrue(
				waitForState(self.session, SessionState.FAILING, SessionState.FAILED, SessionState.STOPPED),
				"Shutdown did not release state waiters",
			)
		finally:
			assertThreadsStopped(self, worker, *self.cooperativeThreads)
		self.assertEqual(workerErrors, [], "An exception escaped the shutdown worker")
		self.controller.terminate.assert_called_once_with()
		self.conn.close.assert_called_once_with()

	def assertOperationFailure(self, operation: ShutdownOperation, message: str) -> None:
		self.assertIs(self.session.state, SessionState.FAILED)
		failure = cast("ShutdownOperationFailure", self.session.failure)
		self.assertIsInstance(failure, ShutdownOperationFailure)
		self.assertIs(failure.operation, operation)
		self.assertEqual(failure.error.typeName, "builtins.OSError")
		self.assertEqual(failure.error.message, message)
		self.assertTrue(failure.error.traceback)

	def test_cooperativeWorkerStartFailureStillCleansUp(self) -> None:
		"""Failure to start the delivery worker must not prevent forced cleanup."""
		self.controller.poll.return_value = 0
		realStart = threading.Thread.start

		def startThread(thread: threading.Thread) -> None:
			# Let the test harness start; fail the worker it subsequently tries to launch.
			if thread.name == "test shutdown error":
				return realStart(thread)
			raise OSError("cooperative worker start failed")

		with (
			patch.object(threading.Thread, "start", autospec=True, side_effect=startThread),
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		self.controller.wait.assert_not_called()
		self.assertEqual(self.cooperativeThreads, [])
		self.assertOperationFailure(
			ShutdownOperation.START_COOPERATIVE_WORKER,
			"cooperative worker start failed",
		)

	def test_deliveryFailureStillCleansUp(self) -> None:
		"""Failed delivery to a still-running host retains its diagnostic through cleanup."""
		# The host is alive when delivery fails, and gone after termination.
		self.controller.poll.side_effect = [None, 0]
		sendShutdown = MagicMock(side_effect=OSError("shutdown delivery failed"))
		with (
			patch("_art.session.addonSession.rpyc.async_", return_value=sendShutdown),
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		sendShutdown.assert_called_once_with()
		self.controller.wait.assert_not_called()
		self.assertOperationFailure(ShutdownOperation.SEND_SHUTDOWN, "shutdown delivery failed")

	def test_exitWaitFailureStillCleansUp(self) -> None:
		"""An exit-wait exception is reported as an observation failure, not a timeout."""
		self.controller.wait.side_effect = OSError("exit wait failed")
		self.controller.poll.side_effect = [None, 0]
		with (
			patch("_art.session.addonSession.rpyc.async_", return_value=MagicMock()),
			patch.object(self.session, "_hostRoot", ew=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		self.controller.wait.assert_called_once()
		self.assertOperationFailure(ShutdownOperation.AWAIT_EXIT, "exit wait failed")

	def test_coordinationFailureStillCleansUp(self) -> None:
		"""An unexpected coordination error still cleans up the detached connection and host."""
		self.controller.poll.return_value = 0
		with patch.object(
			self.session,
			"_attemptCooperativeShutdown",
			side_effect=OSError("shutdown coordination failed"),
		):
			self.runShutdown()
		self.controller.wait.assert_not_called()
		self.assertIsNone(self.session._conn)
		self.assertOperationFailure(ShutdownOperation.COORDINATE_SHUTDOWN, "shutdown coordination failed")

	def test_deliveryFailureSurvivesExitConfirmationError(self) -> None:
		"""A failed fallback poll must not replace the original delivery diagnostic."""
		self.controller.poll.side_effect = [OSError("exit confirmation failed"), 0]
		sendShutdown = MagicMock(side_effect=OSError("shutdown delivery failed"))
		with (
			patch("_art.session.addonSession.rpyc.async_", return_value=sendShutdown),
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		sendShutdown.assert_called_once_with()
		self.controller.wait.assert_not_called()
		self.assertEqual(self.controller.poll.call_count, 2)
		self.assertOperationFailure(ShutdownOperation.SEND_SHUTDOWN, "shutdown delivery failed")

	def test_nonzeroCooperativeExitFailsShutdown(self) -> None:
		"""A completed cooperative wait must still check the host's exit status."""
		self.controller.wait.return_value = 7
		self.controller.poll.return_value = 7
		with (
			patch("_art.session.addonSession.rpyc.async_", return_value=MagicMock()),
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		self.controller.wait.assert_called_once()
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertEqual(self.session.failure, HostShutdownExitFailure(7))

	def test_deliveryErrorAfterConnectionClosureStillWaitsForExit(self) -> None:
		"""Connection closure during delivery does not prevent observing a clean exit."""
		hostRoot = SimpleNamespace(shutdown=MagicMock())
		result: list[ShutdownOperationFailure | int | None] = []
		self.conn.closed = True
		self.controller.wait.return_value = 0
		with patch("_art.session.addonSession.rpyc.async_", side_effect=EOFError("connection closed")):
			self.session._doCooperativeShutdown(
				cast("HostRootService", hostRoot),
				self.conn,
				time.monotonic() + _TIMEOUT,
				result,
			)
		self.controller.wait.assert_called_once()
		self.assertEqual(result, [0])
		self.assertIsNone(self.session.failure)

	def test_cleanExitOverridesDeliveryFailure(self) -> None:
		"""Exit confirmation resolves a delivery error caused by a host that already exited."""
		self.controller.poll.return_value = 0
		with (
			patch("_art.session.addonSession.rpyc.async_", side_effect=EOFError("delivery failed")),
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		self.controller.wait.assert_not_called()
		self.assertEqual(self.controller.poll.call_count, 2)
		self.assertIs(self.session.state, SessionState.STOPPED)
		self.assertIsNone(self.session.failure)

	def test_nonzeroExitOverridesDeliveryFailure(self) -> None:
		"""A confirmed unsuccessful exit supplies the failure instead of the delivery error."""
		self.controller.poll.return_value = 7
		with (
			patch("_art.session.addonSession.rpyc.async_", side_effect=EOFError("delivery failed")),
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		self.controller.wait.assert_not_called()
		self.assertEqual(self.controller.poll.call_count, 2)
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertEqual(self.session.failure, HostShutdownExitFailure(7))

	def test_cleanExitAfterWaitExpiresAvoidsTimeoutFailure(self) -> None:
		"""A host exiting between the wait and final poll has completed shutdown successfully."""
		self.controller.wait.return_value = None
		self.controller.poll.return_value = 0
		with (
			patch("_art.session.addonSession.rpyc.async_", return_value=MagicMock()),
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		self.controller.wait.assert_called_once()
		self.assertEqual(self.controller.poll.call_count, 2)
		self.assertIs(self.session.state, SessionState.STOPPED)
		self.assertIsNone(self.session.failure)

	def test_cooperativePollFailureStillTerminatesAndClosesConnection(self) -> None:
		"""A coordination error remains a failure even if forced termination succeeds."""
		self.controller.wait.return_value = None
		self.controller.poll.side_effect = [OSError("coordination poll failed"), 0]
		with (
			patch("_art.session.addonSession.rpyc.async_", return_value=MagicMock()),
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		self.controller.wait.assert_called_once()
		self.assertEqual(self.controller.poll.call_count, 2)
		self.assertIs(self.session.state, SessionState.FAILED)
		failure = cast("ShutdownOperationFailure", self.session.failure)
		self.assertIsInstance(failure, ShutdownOperationFailure)
		self.assertIs(failure.operation, ShutdownOperation.CONFIRM_EXIT)
		self.assertEqual("coordination poll failed", str(failure.error))

	def test_unprintableDeliveryErrorIsPublishedToWaiter(self) -> None:
		"""A broken exception message must not turn a delivery failure into a shutdown timeout."""

		class BrokenMessage(Exception):
			def __str__(self) -> str:
				raise ValueError("message conversion failed")

		hostRoot = SimpleNamespace(shutdown=MagicMock())
		result: list[ShutdownOperationFailure | int | None] = []
		workerErrors: list[BaseException] = []

		def sendShutdown() -> None:
			try:
				self.session._doCooperativeShutdown(
					cast("HostRootService", hostRoot),
					self.conn,
					time.monotonic() + _TIMEOUT,
					result,
				)
			except BaseException as error:  # noqa: BLE001 -- report any escaped worker error to the test.
				workerErrors.append(error)

		worker = threading.Thread(target=sendShutdown, name="test unprintable shutdown error", daemon=True)
		with (
			patch("_art.session.addonSession.rpyc.async_", side_effect=BrokenMessage()),
			patch.object(
				self.session._stateChanged,
				"notify_all",
				wraps=self.session._stateChanged.notify_all,
			) as notify,
		):
			try:
				with self.session._stateChanged:
					worker.start()
					self.assertTrue(
						self.session._stateChanged.wait_for(lambda: bool(result), _TIMEOUT),
						"Worker did not publish the delivery failure",
					)
			finally:
				assertThreadsStopped(self, worker)
			notify.assert_called_once_with()
		self.assertEqual(workerErrors, [])
		self.assertEqual(len(result), 1)
		failure = cast("ShutdownOperationFailure", result[0])
		self.assertIsInstance(failure, ShutdownOperationFailure)
		self.assertIs(failure.operation, ShutdownOperation.SEND_SHUTDOWN)
		self.assertEqual(failure.error.typeName, f"{BrokenMessage.__module__}.{BrokenMessage.__qualname__}")
		self.assertEqual(failure.error.message, "<exception message unavailable>")
		self.assertTrue(failure.error.traceback)
		self.controller.wait.assert_not_called()

	def test_lateCooperativeResultDoesNotPublishAfterFailure(self) -> None:
		"""A cooperative worker finishing after failure leaves the original outcome untouched."""
		waitEntered = threading.Event()
		releaseWait = threading.Event()
		result: list[ShutdownOperationFailure | int | None] = []
		workerErrors: list[BaseException] = []
		hostRoot = SimpleNamespace(shutdown=MagicMock())
		originalFailure = StopTimeoutFailure(_SHORT_GRACE)

		def waitForExit(timeout: float | None) -> int:
			waitEntered.set()
			if not releaseWait.wait(_TIMEOUT):
				raise AssertionError("Test did not release the cooperative worker")
			return 0

		def cooperativeShutdown() -> None:
			try:
				self.session._doCooperativeShutdown(
					cast("HostRootService", hostRoot),
					self.conn,
					time.monotonic() + _TIMEOUT,
					result,
				)
			except BaseException as error:  # noqa: BLE001 -- surface errors from the test worker.
				workerErrors.append(error)

		self.controller.wait.side_effect = waitForExit
		worker = threading.Thread(
			target=cooperativeShutdown,
			name="test late cooperative result",
			daemon=True,
		)
		with patch("_art.session.addonSession.rpyc.async_", return_value=MagicMock()):
			worker.start()
			try:
				self.assertTrue(
					waitEntered.wait(_TIMEOUT),
					"Cooperative worker did not reach controller.wait",
				)
				self.session._fail(originalFailure, stopHost=False)
				self.assertIs(self.session.state, SessionState.FAILING)
				# Observe only notifications from the late completion, not the failure transition.
				with patch.object(
					self.session._stateChanged,
					"notify_all",
					wraps=self.session._stateChanged.notify_all,
				) as notify:
					releaseWait.set()
					assertThreadsStopped(self, worker)
					notify.assert_not_called()
			finally:
				releaseWait.set()
				assertThreadsStopped(self, worker)

		self.assertEqual(workerErrors, [])
		self.assertEqual(result, [])
		self.assertIs(self.session.failure, originalFailure)
		self.assertIs(self.session.state, SessionState.FAILING)
		self.controller.wait.assert_called_once()

	def test_terminationFailureStillClosesConnection(self) -> None:
		"""Failed termination releases callers without claiming that the host has exited."""
		self.controller.terminate.side_effect = OSError("termination failed")
		self.controller.poll.return_value = None
		self.runShutdown()
		self.controller.poll.assert_called_once_with()
		self.assertIs(self.session.state, SessionState.FAILING)
		failure = cast("ShutdownOperationFailure", self.session.failure)
		self.assertIsInstance(failure, ShutdownOperationFailure)
		self.assertIs(failure.operation, ShutdownOperation.TERMINATE_HOST)
		self.assertEqual("termination failed", str(failure.error))

	def test_terminationErrorWithConfirmedExitReachesFailed(self) -> None:
		"""A termination error remains a failure even when the host is confirmed gone."""
		self.controller.terminate.side_effect = OSError("termination failed")
		self.controller.poll.return_value = 0
		self.runShutdown()
		self.controller.poll.assert_called_once_with()
		self.assertOperationFailure(ShutdownOperation.TERMINATE_HOST, "termination failed")

	def test_terminationErrorPreservesEarlierFailure(self) -> None:
		"""Cleanup errors must not replace the failure that initiated cleanup."""
		originalFailure = StopTimeoutFailure(_SHORT_GRACE)
		self.session._fail(originalFailure, stopHost=False)
		self.controller.terminate.side_effect = OSError("termination failed")
		self.controller.poll.return_value = 0
		self.runShutdown()
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertIs(self.session.failure, originalFailure)

	def test_blockedConnectionCloseDoesNotHoldStopCaller(self) -> None:
		"""Once exit is confirmed, stop returns even while connection cleanup is blocked."""
		closeEntered = threading.Event()
		releaseClose = threading.Event()
		stopWaiting = threading.Event()
		workerErrors: list[Exception] = []
		self.controller.poll.return_value = 0
		realWaitFor = self.session._stateChanged.wait_for

		def close() -> None:
			closeEntered.set()
			releaseClose.wait()

		def waitFor[R](predicate: Callable[[], R], timeout: float | None = None) -> R:
			# The cleanup worker starts only after stop reaches this wait in STOPPING.
			stopWaiting.set()
			return realWaitFor(predicate, timeout)

		def stop() -> None:
			try:
				self.session.stop()
			except Exception as error:  # noqa: BLE001 -- report worker errors on the test thread.
				workerErrors.append(error)

		def shutdown() -> None:
			try:
				self.session._doShutdown(_SHORT_GRACE)
			except Exception as error:  # noqa: BLE001 -- report worker errors on the test thread.
				workerErrors.append(error)

		self.conn.close.side_effect = close
		stopper = threading.Thread(target=stop, name="test stop during cleanup", daemon=True)
		worker = threading.Thread(target=shutdown, name="test blocked connection close", daemon=True)
		with patch.object(self.session._stateChanged, "wait_for", side_effect=waitFor):
			stopper.start()
			try:
				self.assertTrue(stopWaiting.wait(_TIMEOUT), "Stop did not reach its state wait")
				worker.start()
				self.assertTrue(closeEntered.wait(_TIMEOUT), "Cleanup did not reach connection closure")
				assertThreadsStopped(self, stopper)
				self.assertIs(self.session.state, SessionState.STOPPED)
				self.assertIsNone(self.session.failure)
				self.assertTrue(worker.is_alive(), "Connection closure was not still blocked")
				self.controller.terminate.assert_called_once_with()
				self.controller.poll.assert_called_once_with()
			finally:
				releaseClose.set()
				if worker.ident is not None:
					assertThreadsStopped(self, worker)
				assertThreadsStopped(self, stopper)
		self.assertEqual(workerErrors, [])
		self.conn.close.assert_called_once_with()

	def failConnectionClose(self) -> Never:
		"""Record the close attempt for runShutdown, then simulate its failure."""
		self.connectionClosed.set()
		raise OSError("connection close failed")

	def test_connectionCloseErrorPreservesSuccessfulShutdown(self) -> None:
		"""A connection cleanup error is logged without changing a successful host exit."""
		self.controller.wait.return_value = 0
		self.controller.poll.return_value = 0
		self.conn.close.side_effect = self.failConnectionClose
		with (
			patch("_art.session.addonSession.rpyc.async_", return_value=MagicMock()),
			patch.object(self.session._log, "exception") as logException,
			patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())),
		):
			self.runShutdown()
		logException.assert_called_once_with("Failed to close ART control connection")
		self.assertIs(self.session.state, SessionState.STOPPED)
		self.assertIsNone(self.session.failure)

	def test_connectionCloseErrorPreservesFailedShutdown(self) -> None:
		"""A connection cleanup error is logged without replacing the original failure."""
		originalFailure = StopTimeoutFailure(_SHORT_GRACE)
		self.session._fail(originalFailure, stopHost=False)
		self.controller.poll.return_value = 0
		self.conn.close.side_effect = self.failConnectionClose
		with patch.object(self.session._log, "exception") as logException:
			self.runShutdown()
		logException.assert_called_once_with("Failed to close ART control connection")
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertIs(self.session.failure, originalFailure)

	def test_exitConfirmationFailureStillClosesConnection(self) -> None:
		"""An exit-confirmation error cannot skip closure or establish a final state."""
		self.controller.poll.side_effect = OSError("exit confirmation failed")
		self.runShutdown()
		self.controller.poll.assert_called_once_with()
		self.assertIs(self.session.state, SessionState.FAILING)
		failure = cast("ShutdownOperationFailure", self.session.failure)
		self.assertIsInstance(failure, ShutdownOperationFailure)
		self.assertIs(failure.operation, ShutdownOperation.CONFIRM_EXIT)
		self.assertEqual("exit confirmation failed", str(failure.error))


class TestCleanupRetry(unittest.TestCase):
	"""Explicit cleanup retries retain failure information and have a single owner."""

	def setUp(self) -> None:
		self.controller = MagicMock(spec_set=("name", "started", "terminate", "poll", "wait"))
		self.controller.started = True
		self.controller.poll.return_value = 0
		self.conn = MagicMock(spec_set=("closed", "close"))
		self.conn.closed = False
		self.session = AddonSession(self.controller)
		self.session._conn = self.conn
		self.enterContext(patch.object(self.session, "_hostRoot", new=SimpleNamespace(shutdown=MagicMock())))
		self.failure = StopTimeoutFailure(_SHORT_GRACE)
		self.workerEntered = threading.Event()
		self.releaseWorker = threading.Event()
		self.threads: list[threading.Thread] = []
		self.results: list[bool] = []
		self.errors: list[Exception] = []
		self.addCleanup(self.finishThreads)

	def markFailing(self) -> None:
		with self.session._stateChanged:
			self.session._setState(SessionState.STARTING)
		self.session._fail(self.failure, stopHost=False)

	def finishThreads(self) -> None:
		self.releaseWorker.set()
		assertThreadsStopped(self, *self.threads)
		self.assertEqual(self.errors, [])

	def blockedTerminate(self) -> None:
		self.workerEntered.set()
		self.releaseWorker.wait()

	def retry(self) -> None:
		try:
			self.results.append(self.session.retryCleanup())
		except Exception as error:  # noqa: BLE001 -- report worker errors on the test thread.
			self.errors.append(error)

	def delayedShutdown(self, timeout: float) -> None:
		self.threads.append(threading.current_thread())
		self.workerEntered.set()
		self.releaseWorker.wait()
		try:
			self.realShutdown(timeout)
		except Exception as error:  # noqa: BLE001 -- report worker errors on the test thread.
			self.errors.append(error)

	def test_retryRejectsStatesOtherThanFailing(self) -> None:
		"""Retry is recovery for FAILING, not another way to stop or reopen a session."""
		for state in SessionState:
			if state is SessionState.FAILING:
				continue
			with self.subTest(state=state), patch.object(self.session, "_state", state):
				with self.assertRaises(RuntimeError):
					self.session.retryCleanup()
				self.assertIs(self.session.state, state)
				self.assertFalse(self.session._cleanupClaimed)
				self.assertFalse(self.session._stopClaimed)
				self.assertIs(self.session._conn, self.conn)
		self.controller.terminate.assert_not_called()
		self.conn.close.assert_not_called()

	def test_retryRejectsExistingCleanupReservation(self) -> None:
		"""An owner such as an unfinished launch retains exclusive cleanup rights."""
		self.markFailing()
		with self.session._stateChanged:
			self.session._cleanupClaimed = True
		with self.assertRaises(RuntimeError):
			self.session.retryCleanup()
		self.assertTrue(self.session._cleanupClaimed)
		self.assertIs(self.session._conn, self.conn)
		self.assertIs(self.session.failure, self.failure)
		self.controller.terminate.assert_not_called()
		self.conn.close.assert_not_called()

	def test_retryRecoversFromCleanupWorkerStartFailure(self) -> None:
		"""A failed worker launch releases ownership and leaves its resources for retry."""
		with self.session._stateChanged:
			self.session._setState(SessionState.STARTING)
			self.session._setState(SessionState.READY)
		with (
			patch.object(threading.Thread, "start", side_effect=OSError("cleanup worker start failed")),
			self.assertRaises(HostShutdownError) as raised,
		):
			self.session.stop()
		failure = cast("ShutdownOperationFailure", self.session.failure)
		self.assertIsInstance(failure, ShutdownOperationFailure)
		self.assertIs(failure.operation, ShutdownOperation.START_CLEANUP_WORKER)
		self.assertIs(raised.exception.failure, failure)
		self.assertIs(self.session.state, SessionState.FAILING)
		self.assertFalse(self.session._cleanupClaimed)
		self.assertFalse(self.session._stopClaimed)
		self.assertIs(self.session._conn, self.conn)
		self.controller.terminate.assert_not_called()
		self.assertTrue(self.session.retryCleanup())
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertIs(self.session.failure, failure)
		self.assertIsNone(self.session._conn)
		self.assertIsNone(self.session._hostRoot)
		self.assertTrue(self.session._stopClaimed)
		self.assertFalse(self.session._cleanupClaimed)
		self.controller.terminate.assert_called_once_with()
		self.conn.close.assert_called_once_with()

	def test_unsuccessfulRetryAllowsAnotherAttempt(self) -> None:
		"""Failure to terminate returns False and releases ownership for a later retry."""
		self.markFailing()
		self.controller.terminate.side_effect = [OSError("termination failed"), None]
		self.controller.poll.side_effect = [None, 0]
		self.assertFalse(self.session.retryCleanup())
		self.assertIs(self.session.state, SessionState.FAILING)
		self.assertFalse(self.session._cleanupClaimed)
		self.assertIs(self.session.failure, self.failure)
		self.assertTrue(self.session.retryCleanup())
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertFalse(self.session._cleanupClaimed)
		self.assertIs(self.session.failure, self.failure)
		self.assertEqual(self.controller.terminate.call_count, 2)
		self.conn.close.assert_called_once_with()

	def test_unexpectedCleanupExceptionReleasesRetryOwnership(self) -> None:
		"""Unexpected exceptions propagate without leaving the retry permanently claimed."""
		self.markFailing()
		error = RuntimeError("unexpected cleanup failure")
		with (
			patch.object(self.session, "_doCleanup", side_effect=error),
			self.assertRaises(RuntimeError) as raised,
		):
			self.session.retryCleanup()
		self.assertIs(raised.exception, error)
		self.assertFalse(self.session._cleanupClaimed)
		self.assertIs(self.session.state, SessionState.FAILING)
		self.assertIs(self.session.failure, self.failure)

	def test_activeRetryExcludesOtherRetryAndOutstandingStop(self) -> None:
		"""A retry owns both cleanup and the outstanding automatic stop path."""
		self.markFailing()
		self.session._shutdownTimeout = _SHORT_GRACE
		self.controller.terminate.side_effect = self.blockedTerminate
		worker = threading.Thread(target=self.retry, name="test cleanup retry", daemon=True)
		self.threads.append(worker)
		worker.start()
		self.assertTrue(self.workerEntered.wait(_TIMEOUT), "Retry did not reach termination")
		self.assertIsNone(self.session._conn)
		self.assertIsNone(self.session._hostRoot)
		with self.assertRaises(RuntimeError):
			self.session.retryCleanup()
		with patch.object(self.session, "_doShutdown") as shutdown:
			# Simulate a stop caller resuming after retry took over from its failed worker launch.
			self.session._stopHost()
			shutdown.assert_not_called()
		self.assertTrue(self.session._cleanupClaimed)
		self.releaseWorker.set()
		assertThreadsStopped(self, worker)
		self.assertEqual(self.results, [True])
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertIs(self.session.failure, self.failure)
		self.controller.terminate.assert_called_once_with()
		self.conn.close.assert_called_once_with()

	def test_retryCannotOvertakeScheduledCleanupWorker(self) -> None:
		"""Cleanup is reserved before the worker enters the actual shutdown implementation."""
		with self.session._stateChanged:
			self.session._setState(SessionState.STARTING)
		self.realShutdown = self.session._doShutdown
		with patch.object(self.session, "_doShutdown", side_effect=self.delayedShutdown):
			self.session._fail(self.failure)
			self.assertTrue(self.workerEntered.wait(_TIMEOUT), "Cleanup worker was not scheduled")
			with self.assertRaises(RuntimeError):
				self.session.retryCleanup()
			self.controller.terminate.assert_not_called()
			self.releaseWorker.set()
			assertThreadsStopped(self, *self.threads)
		self.assertIs(self.session.state, SessionState.FAILED)
		self.assertFalse(self.session._cleanupClaimed)
		self.assertIs(self.session.failure, self.failure)
		self.controller.terminate.assert_called_once_with()
		self.conn.close.assert_called_once_with()


class TestLifecycleProcessConformance(unittest.TestCase):
	"""Lifecycle facts checked against a real host process."""

	def test_realHostBecomesReady(self) -> None:
		"""A real host becomes ready and exits successfully after cooperative shutdown."""
		controller = SubprocessHostController("name")
		self.addCleanup(controller.terminate)
		session = AddonSession(controller)
		addStopSessionToCleanup(self, session)
		startWithin(self, session)
		self.assertIs(session.state, SessionState.READY)
		self.assertEqual(session.hostRoot.ping(), "pong")
		session.stop()
		self.assertIs(session.state, SessionState.STOPPED)
		self.assertIsNone(session.failure)
		# Windows TerminateProcess gives status 1; status 0 proves a graceful process exit.
		self.assertEqual(controller.wait(_TIMEOUT), 0)

	def test_hostIgnoringShutdownIsKilledAfterGrace(self) -> None:
		"""A real process that ignores shutdown is killed after exhausting its grace."""
		controller = SubprocessHostController(
			"name",
			command=fakeHostCommand("exitDetection.py", "ignoreShutdown"),
		)
		self.addCleanup(controller.terminate)
		session = AddonSession(controller)
		addStopSessionToCleanup(self, session)
		startWithin(self, session)
		self.assertEqual(session.hostRoot.ping(), "pong")
		terminationTimes: list[float] = []
		hostStatusAtTermination: list[int | None] = []
		cleanupThreads: list[threading.Thread] = []
		stopErrors: list[Exception] = []
		realTerminate = controller.terminate

		def terminate() -> None:
			cleanupThreads.append(threading.current_thread())
			terminationTimes.append(time.monotonic())
			hostStatusAtTermination.append(controller.poll())
			realTerminate()

		def stop() -> None:
			try:
				session.stop(timeout=_SHORT_GRACE)
			except Exception as error:  # noqa: BLE001 -- assert caller errors on the test thread.
				stopErrors.append(error)

		stopper = threading.Thread(target=stop, name="test uncooperative process stop", daemon=True)
		with patch.object(controller, "terminate", side_effect=terminate) as terminateHost:
			stopRequested = time.monotonic()
			stopper.start()
			try:
				assertThreadsStopped(self, stopper)
				self.assertTrue(waitForState(session, SessionState.FAILED))
				self.assertEqual(controller.wait(_TIMEOUT), 1)
				assertThreadsStopped(self, *cleanupThreads)
				terminateHost.assert_called_once_with()
			finally:
				realTerminate()
				assertThreadsStopped(self, stopper, *cleanupThreads)
		self.assertEqual(hostStatusAtTermination, [None])
		self.assertGreaterEqual(terminationTimes[0] - stopRequested, _SHORT_GRACE)
		self.assertEqual(session.failure, StopTimeoutFailure(_SHORT_GRACE))
		self.assertEqual(len(stopErrors), 1)
		self.assertIsInstance(stopErrors[0], HostShutdownError)
		self.assertIs(cast("HostShutdownError", stopErrors[0]).failure, session.failure)


class TestStartupTimeout(unittest.TestCase):
	"""Startup deadlines against hosts that are slow to signal readiness or service the control connection."""

	def requireStopBeforeReportingTimeout(self, session: AddonSession) -> None:
		"""Let the stop caller join startup before its timeout is reported as failure."""
		realWait = session._waitForStartupStep

		def wait(predicate: Callable[[], bool], deadline: float) -> None:
			try:
				return realWait(predicate, deadline)
			except TimeoutError:
				# The startup code holds this condition; waiting releases it for stop().
				self.assertTrue(
					session._stateChanged.wait_for(lambda: session.state is SessionState.STOPPING, _TIMEOUT),
					"Stop did not join startup before failure",
				)
				raise

		self.enterContext(patch.object(session, "_waitForStartupStep", new=wait))

	def makeSession(self, run: Callable[[Stream], None], timeout: float = 0.2) -> AddonSession:
		self.controller = ThreadHostController(name="name", run=run)
		session = AddonSession(self.controller)
		session.start = partial(session.start, timeout=timeout)
		realTerminate = self.controller.terminate

		def terminate() -> None:
			self.release.set()
			realTerminate()
			assert self.controller._thread is not None
			self.controller._thread.join(timeout=_TIMEOUT)
			self.assertFalse(self.controller._thread.is_alive(), "host thread did not end in time.")

		self.controller.terminate = terminate
		addStopSessionToCleanup(self, session)
		return session

	def makeBody(self, signalReadiness: bool, timeout: float = _TIMEOUT) -> Callable[[Stream], None]:
		self.release = threading.Event()
		self.addCleanup(self.release.set)

		def body(conn: Connection) -> None:
			if signalReadiness:
				entrypoint._signalReadiness(conn)
			self.release.wait(timeout)

		return makeHostRun(body, serve=False)

	def assertTimedOut(self, session: AddonSession) -> None:
		with self.assertRaisesRegex(HostLaunchError, "startup did not complete within") as raised:
			startWithin(self, session)
		self.assertIsInstance(raised.exception.__cause__, TimeoutError)
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		self.assertIsInstance(session.failure, StartTimeoutFailure)
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertIsNotNone(self.controller.poll(), "Timed-out host was left running")
		self.assertIsNone(session._conn)
		with self.assertRaises(RuntimeError):
			_ = session.hostRoot

	def test_invalidTimeoutIsRejectedBeforeLaunch(self) -> None:
		"""Nonpositive and infinite timeouts are rejected."""
		controller = MagicMock()
		session = AddonSession(controller)
		for timeout in INVALID_TIMEOUTS:
			with self.subTest(timeout=timeout):
				with self.assertRaises(ValueError):
					session.start(timeout=timeout)
				controller.start.assert_not_called()
				self.assertIs(session.state, SessionState.NEW)

	def test_hostThatNeverReportsReadinessIsKilled(self) -> None:
		"""A host that fails to report readiness is killed promptly."""
		self.assertTimedOut(self.makeSession(self.makeBody(signalReadiness=False)))

	def test_readyHostThatNeverServesRootIsKilled(self) -> None:
		"""A host that reports readiness but fails to serve the control connection is killed promptly."""
		session = self.makeSession(self.makeBody(signalReadiness=True))
		self.assertTimedOut(session)
		self.assertTrue(session._readinessReported)

	def test_blockedLaunchTimesOutAndDisposesOfLateResources(self) -> None:
		"""Timeout releases callers; a launch that finishes later must clean up its resources.

		Block either controller.start() or Connection construction. After timeout, let that
		operation either succeed or raise. Repeat with a concurrent stop() waiting for startup.
		"""
		for stage, failAfterRelease in (
			("controller", False),
			("controller", True),
			("connection", False),
			("connection", True),
		):
			for stopDuringLaunch in (False, True):
				with self.subTest(
					stage=stage,
					failAfterRelease=failAfterRelease,
					stopDuringLaunch=stopDuringLaunch,
				):
					self.checkBlockedLaunch(
						stage=stage,
						failAfterRelease=failAfterRelease,
						stopDuringLaunch=stopDuringLaunch,
					)

	@staticmethod
	def doBlockedOperation(
		blockedOperationStarted: threading.Event,
		release: threading.Event,
		failAfterRelease: bool,
		blockedOperation: Mock,
	) -> Callable[..., object]:
		def inner(*args: object, **kwargs: object) -> object:
			blockedOperationStarted.set()
			release.wait(_TIMEOUT)
			if failAfterRelease:
				raise OSError("late launch failure")
			return blockedOperation.return_value

		return inner

	def checkBlockedLaunch(self, *, stage: str, failAfterRelease: bool, stopDuringLaunch: bool) -> None:
		"""Hold a launch operation open until start() (and optionally stop()) has returned.

		``stage`` is "controller" for controller.start(), or "connection" for Connection(...).
		``failAfterRelease`` makes that operation raise instead of returning its resource.
		The session must time out first, then dispose of whatever the late operation produced.
		"""
		blockedOperationStarted = threading.Event()
		release = threading.Event()
		hostTerminated = threading.Event()
		controlConnectionClosed = threading.Event()
		controller = MagicMock(name="controller")
		stream = MagicMock(name="control stream")
		conn = MagicMock(name="control connection")
		conn.closed = False
		conn.close.side_effect = controlConnectionClosed.set
		controller.start.return_value = stream
		controller.terminate.side_effect = hostTerminated.set
		session = AddonSession(controller)
		session.start = partial(session.start, timeout=0.2)
		stopErrors: list[Exception] = []
		if stopDuringLaunch:
			self.requireStopBeforeReportingTimeout(session)

		def stop() -> None:
			if blockedOperationStarted.wait(_TIMEOUT):
				try:
					session.stop()
				except Exception as e:  # noqa: BLE001 -- assert the outcome on the test thread.
					stopErrors.append(e)

		with patch("_art.session.addonSession.Connection", return_value=conn) as connectionFactory:
			blockedOperation = controller.start if stage == "controller" else connectionFactory
			blockedOperation.side_effect = self.doBlockedOperation(
				blockedOperationStarted,
				release,
				failAfterRelease,
				blockedOperation,
			)

			try:
				if stopDuringLaunch:
					stopper = threading.Thread(
						target=stop,
						daemon=True,
					)
					stopper.start()
				# Neither caller may wait for the blocked operation to finish.
				with self.assertRaisesRegex(HostLaunchError, "startup did not complete within") as raised:
					startWithin(self, session, timeout=2.0)
				self.assertIsInstance(raised.exception.__cause__, TimeoutError)
				self.assertTrue(blockedOperationStarted.is_set())
				self.assertIs(session.state, SessionState.FAILING)
				self.assertIsNone(session._conn)
				# Terminating a controller while it is creating resources would race launch.
				controller.terminate.assert_not_called()
				if stopDuringLaunch:
					stopper.join(2.0)
					self.assertFalse(stopper.is_alive(), "Stop waited for the blocked launch")
					self.assertFalse(release.is_set())
					self.assertEqual(len(stopErrors), 1)
					self.assertIsInstance(stopErrors[0], HostShutdownError)
					self.assertIsInstance(session.failure, StartTimeoutFailure)
			finally:
				# Release even if an assertion fails, so the worker can clean up.
				release.set()
				self.assertTrue(hostTerminated.wait(_TIMEOUT), "Late host was not stopped")
				if stopDuringLaunch:
					assertThreadsStopped(self, stopper)

		# Success produces a connection; failed construction leaves only the raw stream.
		# If controller.start() raised, it never handed a resource to the session.
		if not failAfterRelease:
			self.assertTrue(controlConnectionClosed.wait(_TIMEOUT), "Control connection was not closed")
			conn.close.assert_called_once()
		elif stage == "connection":
			stream.close.assert_called_once()
		# A late result or exception must not replace the timeout or revive the session.
		self.assertIsNone(session._conn)
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		self.assertIsInstance(session.failure, StartTimeoutFailure)
		self.assertTrue(waitForState(session, SessionState.FAILED))

	def test_stopDuringStartupCannotWaitForever(self) -> None:
		"""Stopping a starting session does not block indefinitely."""
		session = self.makeSession(self.makeBody(signalReadiness=False))
		self.requireStopBeforeReportingTimeout(session)
		stopErrors: list[Exception] = []

		def stop() -> None:
			if waitForState(session, SessionState.STARTING, SessionState.FAILED):
				try:
					session.stop()
				except Exception as e:  # noqa: BLE001 -- assert the outcome on the test thread.
					stopErrors.append(e)

		stopper = threading.Thread(target=stop, daemon=True)
		stopper.start()
		try:
			self.assertTimedOut(session)
		finally:
			self.release.set()
			assertThreadsStopped(self, stopper)
		self.assertEqual(len(stopErrors), 1)
		self.assertIsInstance(stopErrors[0], HostShutdownError)
		self.assertIsInstance(session.failure, StartTimeoutFailure)

	def test_stopDuringRootLookupCannotWaitForever(self) -> None:
		"""A stop while fetching the root shares the startup timeout and its exception cause."""
		session = self.makeSession(self.makeBody(signalReadiness=True))
		self.requireStopBeforeReportingTimeout(session)
		stopErrors: list[Exception] = []
		fetch = session._fetchHostRoot
		fetching = threading.Event()

		def fetchRoot(deadline: float) -> HostRootService:
			fetching.set()
			return fetch(deadline)

		def stop() -> None:
			if fetching.wait(_TIMEOUT):
				try:
					session.stop()
				except Exception as e:  # noqa: BLE001 -- assert the outcome on the test thread.
					stopErrors.append(e)

		stopper = threading.Thread(target=stop, daemon=True)
		with patch.object(session, "_fetchHostRoot", side_effect=fetchRoot):
			stopper.start()
			try:
				self.assertTimedOut(session)
			finally:
				self.release.set()
				assertThreadsStopped(self, stopper)
		self.assertEqual(len(stopErrors), 1)
		self.assertIsInstance(stopErrors[0], HostShutdownError)
		self.assertIsInstance(session.failure, StartTimeoutFailure)

	def test_startupWaitUsesRemainingTime(self) -> None:
		"""At t=107, a startup deadline of t=110 allows only three more seconds."""
		session = AddonSession(MagicMock())
		ready = MagicMock(return_value=False)
		with (
			patch("_art.session.addonSession.time.monotonic", return_value=107.0),
			patch.object(session._stateChanged, "wait_for", return_value=False) as wait,
			session._stateChanged,
		):
			with self.assertRaises(TimeoutError):
				session._waitForStartupStep(ready, deadline=110.0)
			wait.assert_called_once_with(ready, 3.0)


class TestChildExitDetection(unittest.TestCase):
	"""Noticing a host that goes away without being asked to, over the thread-backed controller."""

	def setUp(self) -> None:
		# Released at cleanup, so that no test leaves a host thread blocked.
		self.release = threading.Event()
		self.addCleanup(self.release.set)

	def makeSession(self, run: Callable[[Stream], None], **kwargs: object) -> AddonSession:
		self.controller = ThreadHostController(name="name", run=run)
		session = AddonSession(self.controller, **kwargs)  # ty: ignore[invalid-argument-type]
		addStopSessionToCleanup(self, session)
		return session

	def exitAfterReady(
		self,
		exitWith: BaseException | None = None,
		serve: bool = True,
	) -> Callable[[Stream], None]:
		"""A host half that signals readiness, then finishes once :attr:`release` is set.

		:param exitWith: Raised to finish, or ``None`` to return normally.
		:param serve: Whether to serve the control connection after signalling readiness.
		"""

		def body(conn: Connection) -> None:
			entrypoint._signalReadiness(conn)
			if serve:
				threading.Thread(target=conn.eventLoop, daemon=True).start()
			self.release.wait(_TIMEOUT)
			if exitWith is not None:
				raise exitWith

		return makeHostRun(body, serve=False)

	def test_hostExitingAfterReadyFailsTheSession(self) -> None:
		"""A host that finishes of its own accord, even cleanly, has failed."""
		session = self.makeSession(self.exitAfterReady())
		startWithin(self, session)
		self.release.set()
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertIs(session.state, SessionState.FAILED)
		self.assertIsInstance(session.failure, UnexpectedHostExitFailure)
		self.assertEqual(cast("UnexpectedHostExitFailure", session.failure).exitStatus, 0)
		self.assertEqual(session.exitStatus, 0)

	def test_hostCrashingAfterReadyFailsTheSession(self) -> None:
		"""A host that dies of an exception has failed, with a failure status."""
		session = self.makeSession(self.exitAfterReady(RuntimeError("host crashed")))
		startWithin(self, session)
		self.release.set()
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertIs(session.state, SessionState.FAILED)
		self.assertEqual(session.exitStatus, 1)

	def test_hostExitingDuringLaunchFailsItPromptly(self) -> None:
		"""A host that finishes before signalling readiness ends launch, rather than leaving ``start`` waiting."""
		session = self.makeSession(makeHostRun(lambda conn: None, serve=False))
		with self.assertRaises(HostLaunchError) as cm:
			startWithin(self, session)
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		self.assertIn("exited unexpectedly", str(cm.exception))
		self.assertTrue(waitForState(session, SessionState.FAILED))

	def test_hostExitingBetweenReadyAndServingFailsPromptly(self) -> None:
		"""Test that a host that exits after signalling readiness but never starts serving the control connection fails, rather than leaving start waiting."""
		session = self.makeSession(self.exitAfterReady(serve=False))

		def setRelease() -> None:
			with session._stateChanged:
				session._stateChanged.wait_for(
					lambda: session._readinessReported or session._state.isFinal,
					timeout=_TIMEOUT,
				)
			self.release.set()

		threading.Thread(target=setRelease, daemon=True).start()
		with self.assertRaises(HostLaunchError) as cm:
			startWithin(self, session)
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		self.assertIn("exited unexpectedly", str(cm.exception))
		self.assertTrue(waitForState(session, SessionState.FAILED))

	def test_closedConnectionIsNotTakenAsProofOfExit(self) -> None:
		"""A host that drops the connection but keeps running is stopped, and the session failed."""

		def body(conn: Connection) -> None:
			entrypoint._signalReadiness(conn)
			conn.bgEventLoop(daemon=True)
			self.release.wait(_TIMEOUT)
			conn.close()
			# A thread cannot be killed, so lingering here stands in for a process that will not exit.
			self.lingerDone.wait(_TIMEOUT)

		self.lingerDone = threading.Event()
		self.addCleanup(self.lingerDone.set)
		terminated = threading.Event()
		session = self.makeSession(makeHostRun(body, serve=False), exitConfirmGrace=_SHORT_GRACE)
		realTerminate = self.controller.terminate

		def terminate() -> None:
			terminated.set()
			realTerminate()

		self.controller.terminate = terminate
		startWithin(self, session)
		self.release.set()
		self.assertTrue(waitForState(session, SessionState.FAILING))
		self.assertIsInstance(session.failure, ControlConnectionLostFailure)
		self.assertTrue(terminated.wait(_SHORT_GRACE))
		self.assertIsNone(session.exitStatus)
		self.lingerDone.set()
		self.assertTrue(waitForState(session, SessionState.FAILED))

	def test_closingIsNotAFailure(self) -> None:
		"""The host going away because core closed the session is expected."""
		session = self.makeSession(entrypoint.run)
		startWithin(self, session)
		session.stop()
		self.assertIsNotNone(self.controller.wait(_TIMEOUT))
		self.assertIs(session.state, SessionState.STOPPED)
		self.assertIsNone(session.failure)

	def test_stoppingDuringLaunchEndsLaunch(self) -> None:
		"""Closing a session that is still waiting for readiness makes ``start`` give up, without a failure."""

		def body(conn: Connection[HostRootService, CoreRootService]) -> None:
			self.assertTrue(waitForState(session, SessionState.STOPPING))
			entrypoint._signalReadiness(conn)

		session = self.makeSession(makeHostRun(body))
		startError: list[BaseException] = []

		def start() -> None:
			try:
				session.start()
			except BaseException as e:  # noqa: BLE001
				startError.append(e)

		starter = threading.Thread(target=start, daemon=True)
		starter.start()
		# Anything other than ``NEW`` means launch has begun.
		self.assertTrue(waitForState(session, SessionState.STARTING))
		session.stop()
		starter.join(_TIMEOUT)
		self.assertFalse(starter.is_alive(), "start did not return after the session was closed")
		self.assertIsInstance(startError[0], HostLaunchError)
		self.assertIsNone(session.failure)
		self.assertIs(session.state, SessionState.STOPPED)

	def test_exitStatusIsNoneBeforeStart(self) -> None:
		"""There is no exit status for a host that was never started."""
		session = self.makeSession(entrypoint.run)
		self.assertIsNone(session.exitStatus)

	def test_connectionLossAfterCallingStopBeforeReadinessDoesNotBlock(self) -> None:
		self.started = threading.Event()
		self.addCleanup(self.started.set)

		def body(conn: Connection) -> None:
			self.started.set()
			self.release.wait(_TIMEOUT)

		session = self.makeSession(makeHostRun(body, serve=False), exitConfirmGrace=_SHORT_GRACE)
		stopErrors: list[Exception] = []

		def stopper() -> None:
			self.started.wait(_TIMEOUT)
			try:
				session.stop()
			except Exception as e:  # noqa: BLE001 -- assert the outcome on the test thread.
				stopErrors.append(e)

		def releaser() -> None:
			waitForState(session, SessionState.STOPPING)
			self.release.set()

		stopperThread = threading.Thread(target=stopper, daemon=True)
		releaserThread = threading.Thread(target=releaser, daemon=True)
		stopperThread.start()
		releaserThread.start()
		try:
			with self.assertRaises(HostLaunchError) as cm:
				startWithin(self, session)
		finally:
			self.started.set()
			self.release.set()
			assertThreadsStopped(self, stopperThread, releaserThread)
		self.assertIn(session.state, (SessionState.FAILING, SessionState.FAILED))
		self.assertIn("exited unexpectedly", str(cm.exception))
		self.assertEqual(len(stopErrors), 1)
		self.assertIsInstance(stopErrors[0], HostShutdownError)
		self.assertIsInstance(session.failure, UnexpectedHostExitFailure)
		self.assertTrue(waitForState(session, SessionState.FAILED))


class TestChildExitDetectionProcessConformance(unittest.TestCase):
	"""Exit detection against real host processes, which can die in ways a thread cannot."""

	def makeSession(self, *command: str, **kwargs: object) -> AddonSession:
		self.controller = SubprocessHostController(
			"name",
			command=fakeHostCommand("exitDetection.py", *command),
		)
		session = AddonSession(self.controller, **kwargs)  # ty: ignore[invalid-argument-type]
		addStopSessionToCleanup(self, session)
		return session

	def test_hostDyingAfterReadyIsDetected(self) -> None:
		"""A host process that dies abruptly closes its pipe, and core records how it died."""
		session = self.makeSession("instrumented")
		startWithin(self, session)
		rpyc.async_(session.hostRoot._crash)(3)  # ty: ignore[missing-attribute] -- Added by the fake host
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertIsInstance(session.failure, UnexpectedHostExitFailure)
		self.assertEqual(cast("UnexpectedHostExitFailure", session.failure).exitStatus, 3)
		self.assertEqual(session.exitStatus, 3)

	def test_hostIsADirectChildOfCore(self) -> None:
		"""The process the controller holds is the host itself, not a launcher standing between them.

		A launcher would hold its own copies of the host's pipes, hiding a host that closes its end,
		and would be the process that handles for dependent connections are duplicated into.
		"""
		session = self.makeSession("instrumented")
		startWithin(self, session)
		assert self.controller._process is not None
		self.assertEqual(
			session.hostRoot._getPid(),  # ty: ignore[missing-attribute] -- Added by the fake host
			self.controller._process.pid,
		)

	def test_hostDyingDuringLaunchFailsItPromptly(self) -> None:
		"""A host process that dies before signalling readiness ends launch straight away."""
		session = self.makeSession("exitBeforeReady", "4")
		with self.assertRaises(HostLaunchError):
			startWithin(self, session)
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertEqual(session.exitStatus, 4)

	def test_hostDyingBeforeServingFailsLaunch(self) -> None:
		"""A host process that dies between signalling readiness and serving the controll connection ends launch."""
		session = self.makeSession("exitBeforeServe", "5")
		session._onReady = MagicMock(wraps=session._onReady)
		with self.assertRaises(HostLaunchError):
			startWithin(self, session)
		session._onReady.assert_called_once_with(None)
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertEqual(session.exitStatus, 5)

	def test_lingeringHostIsStopped(self) -> None:
		"""A host process that closes its pipe but keeps running is stopped, rather than left behind."""
		session = self.makeSession("closeAndLinger", exitConfirmGrace=_SHORT_GRACE)
		with self.assertRaises(HostLaunchError):
			startWithin(self, session)
		self.assertIsInstance(session.failure, ControlConnectionLostFailure)
		self.assertIsNotNone(self.controller.wait(_TIMEOUT))


class TestHeartbeat(unittest.TestCase):
	"""Noticing when a host has frozen."""

	def test_invalidHeartbeatIntervalIsRejected(self) -> None:
		"""Passing a non-positive or infinite value of ``heartbeatInterval`` to ``AddonSession()`` fails."""
		controller = MagicMock()
		for heartbeatInterval in INVALID_TIMEOUTS:
			with self.subTest(heartbeatInterval=heartbeatInterval), self.assertRaises(ValueError):
				AddonSession(controller, heartbeatInterval=heartbeatInterval)

	def test_invalidConsecutiveHeartbeatMissLimitIsRejected(self) -> None:
		"""Passing a non-positive or non-integer value of ``consecutiveHeartbeatMissLimit`` to ``AddonSession()`` fails."""
		controller = MagicMock()
		for consecutiveHeartbeatMissLimit in (0, -42):
			with (
				self.subTest(consecutiveHeartbeatMissLimit=consecutiveHeartbeatMissLimit),
				self.assertRaises(ValueError),
			):
				AddonSession(controller, consecutiveHeartbeatMissLimit=consecutiveHeartbeatMissLimit)
		for consecutiveHeartbeatMissLimit in (3.14, float("inf"), float("-inf"), float("nan")):
			with (
				self.subTest(consecutiveHeartbeatMissLimit=consecutiveHeartbeatMissLimit),
				self.assertRaises(TypeError),
			):
				AddonSession(controller, consecutiveHeartbeatMissLimit=consecutiveHeartbeatMissLimit)  # ty: ignore[invalid-argument-type]

	def test_stateTransitionsNotifyHeartbeadCond(self) -> None:
		"""Moving from ``READY`` to another state should notify the heartbeat condition."""
		session = AddonSession(MagicMock())
		session._heartbeatCond = MagicMock(wraps=session._heartbeatCond)
		for old, new, notify in (
			(SessionState.NEW, SessionState.STARTING, False),
			(SessionState.NEW, SessionState.STOPPED, False),
			(SessionState.STARTING, SessionState.READY, False),
			(SessionState.STARTING, SessionState.STOPPING, False),
			(SessionState.STARTING, SessionState.FAILING, False),
			(SessionState.READY, SessionState.STOPPING, True),
			(SessionState.READY, SessionState.FAILING, True),
			(SessionState.STOPPING, SessionState.STOPPED, False),
			(SessionState.STOPPING, SessionState.FAILING, False),
			(SessionState.FAILING, SessionState.FAILED, False),
		):
			session._state = old
			with self.subTest(old=old, new=new):
				with session._stateChanged:
					session._setState(new)
				if notify:
					session._heartbeatCond.notify_all.assert_called_once()
				else:
					session._heartbeatCond.notify_all.assert_not_called()
			session._heartbeatCond.reset_mock()

	@staticmethod
	def sideEffectFactory[**FP, **RP, RR](
		factory: Callable[FP, Callable[RP, RR]],
		sideEffect: Callable[[], Any],
	) -> Callable[FP, Callable[RP, RR]]:
		"""Add a side effect to a callable returned from a factory function.

		:factory: A callable that returns a callable.
		:sideEffect: The side-effect to attach to the return from ``factory``.
		:returns: A callable with the same call signature as ``factory``.
			When called, it returns a callable with the same call signature as that returned from ``factory``, but which executes ``sideEffect`` before returning the original result.
		"""

		def outer(*args: FP.args, **kwargs: FP.kwargs) -> Callable[RP, RR]:
			orig = factory(*args, **kwargs)

			def inner(*args: RP.args, **kwargs: RP.kwargs) -> RR:
				res = orig(*args, **kwargs)
				sideEffect()
				return res

			return inner

		return outer

	@staticmethod
	def ignorePings[T](after: int = 0) -> Callable[[rpyc.core.protocol.Connection, T], T | None]:
		"""Build an RPyC ping handler that temporarily responds correctly before returning ``None``.

		:param after: the number of pings after which to begin returning ``None``.
		:returns: A ping handler that returns the data it receives until ``after`` pings have been responded to,
			at which point it responds ``None`` to all subsequent pings.
		"""
		pingNum = 0

		def handlePing[T](self: rpyc.core.protocol.Connection, data: T) -> T | None:
			nonlocal pingNum
			if pingNum < after:
				pingNum += 1
				return data
			return None

		return handlePing

	@staticmethod
	def dropEverySecondPing[T](
		event: threading.Event,
		setAfter: int,
	) -> Callable[[rpyc.core.protocol.Connection, T], T | None]:
		"""Build an RPyC ping handler that alternates responding correctly and returning ``None``.

		:param event: A :class:`threading.Event` to set after a certain number of ping requests have been received.
		:param setAfter:  The number of ping requests after which to set ``event``.
		:returns: A ping handler that alternates whether it responds correctly to requests. Counting from 0:
			* On request ``setAfter`` it sets ``event``; and
			* On even-numbered requests it returns the received data; or
			* On odd-numbered requests it returns ``None``.
		"""
		pingNum = -1

		def handlePing[T](self: rpyc.core.protocol.Connection, data: T) -> T | None:
			nonlocal pingNum
			pingNum += 1
			if pingNum == setAfter:
				event.set()
			if pingNum % 2 == 0:
				return data
			return None

		return handlePing

	@staticmethod
	def freezeAfterPings[T](
		after: int,
		event: threading.Event,
		timeout: float = _TIMEOUT,
	) -> Callable[[rpyc.core.protocol.Connection, T], T]:
		"""Build an RPyC ping handler that responds correctly then freezes.

		:param after: the number of pings after which to freeze.
		:event: Event to wait for when freezing.
		:timeout: How long to wait for the event.
		:returns: A ping handler that returns the data it receives immediately until ``after`` pings have been responded to,
			at which point it waits on ``event``  for ``timeout`` seconds before doing so.
		"""
		pingNum = 0

		def handlePing[T](self: rpyc.core.protocol.Connection, data: T) -> T:
			nonlocal pingNum
			pingNum += 1
			if pingNum > after:
				event.wait(timeout)
			return data

		return handlePing

	def makeBody[T](
		self,
		pingHandler: Callable[[rpyc.core.protocol.Connection, T], Any],
	) -> Callable[[Connection], None]:
		self.release = threading.Event()
		self.addCleanup(self.release.set)

		def body(conn: Connection[HostRootService, CoreRootService]) -> None:
			assert conn._conn is not None
			assert conn._localService is not None
			assert conn._localService._conn is not None
			conn._conn._HANDLERS[rpyc.core.consts.HANDLE_PING] = pingHandler
			realClose = conn._localService._conn.close

			def close() -> None:
				self.release.set()
				return realClose()

			conn._localService._conn.close = close
			entrypoint._signalReadiness(conn)
			conn.bgEventLoop(daemon=True)
			self.release.wait(timeout=_TIMEOUT)

		return body

	def makeSession[T](
		self,
		body: Callable[[rpyc.core.protocol.Connection, T], Any],
		*,
		wakeImmediatelyAfterSending: int | None = None,
		serve: bool = False,
		heartbeatInterval: float = 1,
		consecutiveHeartbeatMissLimit: int = 2,
	) -> AddonSession:
		session = AddonSession(
			ThreadHostController(name="name", run=makeHostRun(self.makeBody(body), serve=serve)),
			heartbeatInterval=heartbeatInterval,
			consecutiveHeartbeatMissLimit=consecutiveHeartbeatMissLimit,
		)
		mockMonotonic = MagicMock(spec_set=time.monotonic, return_value=0)
		realWaitFor = session._heartbeatCond.wait_for

		def waitForHeartbeat(predicate: Callable[[], bool], timeout: float | None = None) -> bool:
			if timeout is None:
				return realWaitFor(predicate)
			deadline = mockMonotonic() + timeout
			realWaitFor(
				lambda: predicate() or mockMonotonic() >= deadline,
				timeout=timeout,
			)
			# An elapsed simulated deadline is a timeout, not a satisfied predicate.
			return predicate()

		session._heartbeatCond.wait_for = waitForHeartbeat

		def incAndNotify() -> None:
			with session._heartbeatCond:
				mockMonotonic.return_value += heartbeatInterval
				session._heartbeatCond.notify_all()

		session._heartbeatCallbackFactory = MagicMock(
			side_effect=self.sideEffectFactory(session._heartbeatCallbackFactory, incAndNotify),
		)
		# Leave the shared time module and threading's timeout clock untouched.
		self.enterContext(
			patch("_art.session.addonSession.time", new=SimpleNamespace(monotonic=mockMonotonic)),
		)
		if wakeImmediatelyAfterSending is not None:

			class Queue(queue.Queue):
				def __init__(self, *args: object, **kwargs: object) -> None:
					self.__countGet: int = 0
					super().__init__(*args, **kwargs)  # ty: ignore[invalid-argument-type]

				def get(self, *args: object, **kwargs: object) -> object:
					if self.__countGet <= wakeImmediatelyAfterSending:
						self.__countGet += 1
					else:
						incAndNotify()
					return super().get(*args, **kwargs)  # ty: ignore[invalid-argument-type]

			realStartWatchdog = session._startWatchdog

			def startWatchdog() -> None:
				with patch("_art.session.addonSession.queue.Queue", new=Queue):
					realStartWatchdog()

			session._startWatchdog = startWatchdog

		return session

	def test_consecutiveHeartbeatFailuresFailSession(self) -> None:
		"""A session that responds to a ping request with the wrong value multiple times consecutively fails the session."""
		session = self.makeSession(self.ignorePings(after=1), consecutiveHeartbeatMissLimit=2)
		startWithin(self, session)
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertIsInstance(session.failure, HostUnresponsiveFailure)
		# 1 for the successful ping, and 2 for the subsequent failed ones.
		self.assertEqual(session._heartbeatCallbackFactory.call_count, 3)  # ty: ignore[missing-attribute]
		assert session._heartbeatWatcher is not None
		assert session._heartbeatSender is not None
		assertThreadsStopped(self, session._heartbeatWatcher, session._heartbeatSender)

	def test_intermittentHeartbeatFailuresAreDisregarded(self) -> None:
		"""A session that responds to a ping request with the wrong value multiple times with correct responses between them does not fail the session."""
		release = threading.Event()
		self.addCleanup(release.set)
		# success, failure, success, failure, success
		# Ensures that the second success resets the accumulated misses, otherwise the 5th ping wouldn't be sent.
		session = self.makeSession(
			self.dropEverySecondPing(event=release, setAfter=5),
			consecutiveHeartbeatMissLimit=2,
		)

		def stop() -> None:
			release.wait(timeout=_TIMEOUT)
			session.stop()

		stopper = threading.Thread(target=stop, daemon=True)
		stopper.start()
		startWithin(self, session)
		self.assertTrue(waitForState(session, SessionState.STOPPED))
		self.assertIsNone(session.failure)
		# We can't guarantee that the stopper thread stopped the session before the 6th or subsequent pings were sent, but 5 must have been sent.
		self.assertGreaterEqual(session._heartbeatCallbackFactory.call_count, 5)  # ty: ignore[missing-attribute]
		assert session._heartbeatWatcher is not None
		assert session._heartbeatSender is not None
		assertThreadsStopped(self, session._heartbeatWatcher, session._heartbeatSender)

	def test_unresponsiveHostIsStopped(self) -> None:
		"""A session that stops responding to ping requests is stopped."""
		release = threading.Event()
		session = self.makeSession(
			self.freezeAfterPings(after=1, event=release),
			wakeImmediatelyAfterSending=1,
			consecutiveHeartbeatMissLimit=2,
		)
		startWithin(self, session)
		self.assertTrue(waitForState(session, SessionState.FAILING))
		self.assertIsInstance(session.failure, HostUnresponsiveFailure)
		# 1 for the successful ping, and 2 for the subsequent failed ones.
		self.assertEqual(session._heartbeatCallbackFactory.call_count, 3)  # ty: ignore[missing-attribute]
		assert session._heartbeatWatcher is not None
		assert session._heartbeatSender is not None
		release.set()
		assertThreadsStopped(self, session._heartbeatWatcher, session._heartbeatSender)
		self.assertTrue(waitForState(session, SessionState.FAILED))

	@staticmethod
	def subclassedResponsePings(
		event: threading.Event,
	) -> Callable[[rpyc.core.protocol.Connection, int], int]:
		class PingResponse(int):
			def exposed___eq__(self, other: object) -> bool:
				event.set()
				return super().__eq__(other)

		def handlePing(self: rpyc.core.protocol.Connection, data: int) -> int:
			return PingResponse(data)

		return handlePing

	def test_remoteEqualityCheckNotCalled(self) -> None:
		"""The watchdog must never call a remote equality check, as doing so may block."""
		remoteEqCalled = threading.Event()
		session = self.makeSession(
			self.subclassedResponsePings(event=remoteEqCalled),
			consecutiveHeartbeatMissLimit=1,
		)
		startWithin(self, session)
		self.assertTrue(waitForState(session, SessionState.FAILED))
		self.assertIsInstance(session.failure, HostUnresponsiveFailure)
		self.assertFalse(remoteEqCalled.is_set(), "Remote equality function must not be called.")
		self.assertEqual(session._heartbeatCallbackFactory.call_count, 1)  # ty: ignore[missing-attribute]
		assert session._heartbeatWatcher is not None
		assert session._heartbeatSender is not None
		assertThreadsStopped(self, session._heartbeatWatcher, session._heartbeatSender)
