# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the ART host entry point, root services, and host controllers."""

import io
import msvcrt
import os
import pathlib
import subprocess
import sys
import threading
import unittest
import weakref
from typing import IO, TYPE_CHECKING, cast, override
from unittest.mock import MagicMock, patch

import globalVars
from _art._winHandles import claimHandleFromDescriptor
from _art.exceptions import CapabilityDeniedError, CapabilityUnavailableError, PermissionNotGrantedError
from _art.host.entrypoint import CONTROL_CONNECTION_NAME
from _art.host.rootService import HostRootService
from _art.session.hostController import (
	HostController,
	SubprocessHostController,
	claimProcessControlStream,
)
from _art.session.rootService import CoreRootService
from _art.transport import Connection, PipeStream, Service

from .threadHostController import ThreadHostController

#: Bound on anything involving a real process, in seconds.
_PROCESS_TIMEOUT: float = 30.0


def getProbePath(filename: str) -> str:
	return str(pathlib.Path(__file__).parent / "probes" / filename)


class TestRootServices(unittest.TestCase):
	"""Exercise both root services over an in-process pipe pair.

	The transport is identical whether or not a process is involved, so the contracts themselves
	are cheapest to test without one.
	"""

	@override
	def setUp(self) -> None:
		coreStream, hostStream = PipeStream.create_pair()
		self.coreService = CoreRootService()
		self.hostService = HostRootService()
		self.coreConn = Connection(coreStream, self.coreService, name="test core")
		self.hostConn = Connection(hostStream, self.hostService, name="test host")
		self.coreConn.bgEventLoop(daemon=True)
		self.hostConn.bgEventLoop(daemon=True)

	@override
	def tearDown(self) -> None:
		self.hostConn.close()
		self.coreConn.close()

	def test_corePingsHost(self) -> None:
		"""Core can confirm the host is serving."""
		self.assertEqual(self.coreConn.remoteService.ping(), "pong")

	def test_hostPingsCore(self) -> None:
		"""The host can confirm core is serving, over the same connection."""
		self.assertEqual(self.hostConn.remoteService.ping(), "pong")

	def test_hostReachesCoreThroughItsRootService(self) -> None:
		"""Host-side code reaches core via ``HostRootService.coreRoot``.

		This is the route every capability request will take, so it is worth proving that the
		connection captured in ``on_connect`` resolves to core's root.
		"""
		self.assertEqual(self.hostService.coreRoot.ping(), "pong")

	def test_coreRootIsNotExposedAcrossTheBoundary(self) -> None:
		"""``coreRoot`` is for host-side code only; core must not reach it back over the wire."""
		with self.assertRaises(AttributeError):
			_ = self.coreConn.remoteService.coreRoot

	def test_loadComponentIsNotImplementedYet(self) -> None:
		"""Component loading refuses clearly until there is a manifest to drive it."""
		with self.assertRaises(NotImplementedError):
			self.coreConn.remoteService.loadComponent("someFeature")

	def test_requestCapabilityIsDeniedByDefault(self) -> None:
		"""Nothing is granted until there is a broker; denial is the safe default."""
		with self.assertRaises(PermissionNotGrantedError):
			self.hostConn.remoteService.requestCapability("audio")

	def test_capabilityErrorsKeepTheirTypeAcrossTheBoundary(self) -> None:
		"""An add-on can catch a denial by its base class, not just its exact type.

		The failure taxonomy exists to be caught across the boundary, which only works while
		``instantiate_custom_exceptions`` is set. Without it rpyc rebuilds remote exceptions as
		opaque stand-ins that keep the name and nothing else, and every ``except`` clause below
		stops matching while the tests that assert on exact types keep passing.

		This runs in-process, so the taxonomy is already resident and rpyc can always find the real classes.
		:class:`TestExceptionTaxonomyAcrossProcess` ensures that the taxonomy is imported by the host entry point.
		"""
		with self.assertRaises(CapabilityDeniedError):
			self.hostConn.remoteService.requestCapability("audio")
		with self.assertRaises(CapabilityUnavailableError):
			self.hostConn.remoteService.requestCapability("audio")


class TestHostRootShutdown(unittest.TestCase):
	"""Host shutdown finalizes services before releasing the control connection."""

	def setUp(self) -> None:
		self.service = HostRootService()
		self.conn = MagicMock(spec_set=("closed", "close"))
		self.conn.closed = False
		self.service.on_connect(self.conn)
		self.addCleanup(self.service.terminate)

	def assertFinalizedBeforeClose(self) -> None:
		self.assertTrue(self.service.terminated)
		self.assertTrue(self.child.terminated, "Connection closed before dependent service finalization")
		self.assertIsNone(self.service._conn)

	def test_shutdownFinalizesDependentServiceBeforeClosingConnection(self) -> None:
		"""The shutdown entry point runs the service cascade before closing its connection."""
		self.child = Service()
		# Register the child as an exposed service would, retaining a strong reference for the test.
		self.service._dependantServices.append(weakref.ref(self.child))
		self.conn.close.side_effect = self.assertFinalizedBeforeClose
		self.service.shutdown()
		self.conn.close.assert_called_once_with()
		self.assertTrue(self.child.terminated)
		self.assertIsNone(self.service._conn)

	def test_shutdownClosesConnectionWhenTerminationRaises(self) -> None:
		"""A termination exception is propagated after connection cleanup is attempted."""
		error = OSError("service termination failed")
		with (
			patch.object(self.service, "terminate", side_effect=error) as terminate,
			self.assertRaises(OSError) as raised,
		):
			self.service.shutdown()
		terminate.assert_called_once_with()
		self.assertIs(raised.exception, error)
		self.conn.close.assert_called_once_with()
		self.assertIsNone(self.service._conn)

	def test_shutdownSkipsClosingAnAlreadyClosedConnection(self) -> None:
		"""An already-closed connection does not prevent service termination."""
		self.conn.closed = True
		self.service.shutdown()
		self.assertTrue(self.service.terminated)
		self.conn.close.assert_not_called()
		self.assertIsNone(self.service._conn)


if TYPE_CHECKING:
	_TestCaseBase = unittest.TestCase
else:
	# Simply using object results in
	# TypeError: Cannot create a consistent method resolution order (MRO) for bases object, Generic
	# So dynamically create the equivalent of object.
	_TestCaseBase = type("_TestCaseBase", (), {})


class HostControllerConformanceMixin[T: HostController[object]](_TestCaseBase):
	"""Behaviour every :class:`HostController` implementation must exhibit.

	Written once and run against both implementations, because conformance to a single protocol is
	the entire point of the seam.
	Not a ``TestCase`` itself, so it is not collected on its own.
	"""

	def makeController(self) -> T:
		"""Build the controller under test."""
		raise NotImplementedError

	@override
	def setUp(self) -> None:
		self.controller: T = self.makeController()
		self.addCleanup(self.controller.terminate)
		self.conn: Connection[CoreRootService, HostRootService] | None = None

	def startHost(self) -> Connection[CoreRootService, HostRootService]:
		"""Start the host and return core's control connection."""
		stream = self.controller.start()
		self.assertIsInstance(stream, PipeStream)
		self.conn = Connection(stream, CoreRootService(), name="test core control")
		self.addCleanup(self.conn.close)
		self.conn.bgEventLoop(daemon=True)
		return self.conn

	def test_pingRoundTrip(self) -> None:
		"""A host started by this controller answers a ping."""
		conn = self.startHost()
		self.assertEqual(conn.remoteService.ping(), "pong")

	def test_pollBeforeStartIsRefused(self) -> None:
		"""Polling a host that was never started is an error, not a silent ``None``."""
		self.assertFalse(self.controller.started)
		with self.assertRaises(RuntimeError):
			self.controller.poll()

	def test_waitBeforeStartIsRefused(self) -> None:
		"""Waiting on a host that was never started is an error, not a silent ``None``."""
		self.assertFalse(self.controller.started)
		with self.assertRaises(RuntimeError):
			self.controller.wait(_PROCESS_TIMEOUT)

	def test_pollIsNoneWhileTheHostRuns(self) -> None:
		"""A running host has no exit status yet."""
		self.assertFalse(self.controller.started)
		conn = self.startHost()
		self.assertTrue(self.controller.started)
		# Ping first, so we know the host is genuinely up rather than merely not yet started.
		self.assertEqual(conn.remoteService.ping(), "pong")
		self.assertIsNone(self.controller.poll())

	def test_terminateStopsTheHost(self) -> None:
		"""After ``terminate``, the host finishes and reports an exit status."""
		self.assertFalse(self.controller.started)
		conn = self.startHost()
		self.assertTrue(self.controller.started)
		self.assertEqual(conn.remoteService.ping(), "pong")
		self.controller.terminate()
		self.assertTrue(self.controller.started)
		self.assertIsNotNone(self.controller.wait(_PROCESS_TIMEOUT))
		self.assertIsNotNone(self.controller.poll())

	def test_terminateIsSafeOnAStoppedHost(self) -> None:
		"""Terminating twice is not an error."""
		self.assertFalse(self.controller.started)
		self.startHost()
		self.assertTrue(self.controller.started)
		self.controller.terminate()
		self.assertTrue(self.controller.started)
		self.controller.wait(_PROCESS_TIMEOUT)
		self.controller.terminate()
		self.assertTrue(self.controller.started)

	def test_startingTwiceIsRefused(self) -> None:
		"""A controller drives one host, not a series of them."""
		self.assertFalse(self.controller.started)
		self.startHost()
		self.assertTrue(self.controller.started)
		with self.assertRaises(RuntimeError):
			self.controller.start()
		self.assertTrue(self.controller.started)


class TestThreadHostController(HostControllerConformanceMixin[ThreadHostController], unittest.TestCase):
	"""The thread-backed fake, which is the default substrate for tests."""

	@override
	def makeController(self) -> ThreadHostController:
		return ThreadHostController("name")

	def test_createPipePairGivesTwoUsableEnds(self) -> None:
		"""A dependent connection can be built over the pair, in this process."""
		self.startHost()
		coreEnd, hostEnd = self.controller.createPipePair()
		self.assertIsInstance(coreEnd, PipeStream)
		self.assertIsInstance(hostEnd, PipeStream)
		coreEnd.close()
		hostEnd.close()


class TestSubprocessHostController(
	HostControllerConformanceMixin[SubprocessHostController],
	unittest.TestCase,
):
	"""The real implementation, driving a genuine child process.

	These are the tests a thread cannot stand in for.
	"""

	@override
	def makeController(self) -> SubprocessHostController:
		return SubprocessHostController("name")

	def test_hostRunsInADifferentProcess(self) -> None:
		"""The ping is answered by another process, not this one."""
		self.startHost()
		assert self.controller._process is not None
		self.assertNotEqual(self.controller._process.pid, os.getpid())

	def test_createPipePairRequiresARunningHost(self) -> None:
		"""There is nothing to duplicate handles into before the host starts."""
		with self.assertRaises(RuntimeError):
			self.controller.createPipePair()

	def test_createPipePairDuplicatesHandlesIntoTheHost(self) -> None:
		"""Core gets a stream, and the host gets two handle values valid in its own process.

		The host does not consume these until dependent connections exist, so this checks only
		that the ends are manufactured, not that traffic flows over them.
		"""
		self.startHost()
		coreEnd, hostEnd = self.controller.createPipePair()
		readHandle, writeHandle = hostEnd
		self.assertIsInstance(coreEnd, PipeStream)
		self.assertIsInstance(readHandle, int)
		self.assertIsInstance(writeHandle, int)
		self.assertNotEqual(readHandle, 0)
		self.assertNotEqual(writeHandle, 0)
		coreEnd.close()

	def test_stderrIsForwardedToTheLog(self) -> None:
		"""Whatever the host writes to standard error is surfaced in NVDA's log.

		Leaving the host's standard error unconnected is what makes an unhandled traceback vanish
		in the 32-bit synth driver host; this is the drain that stops that happening here.
		"""
		stderr = io.BytesIO(b"Traceback (most recent call last):\nValueError: boom\n")
		with patch("_art.session.hostController.log", new=MagicMock()) as mockLog:
			SubprocessHostController._drainStderr("name", stderr)
		logged = " ".join(str(call) for call in mockLog.warning.call_args_list)
		self.assertIn("ValueError: boom", logged)
		self.assertIn("Traceback", logged)

	def test_drainSurvivesUndecodableOutput(self) -> None:
		"""A host writing non-UTF-8 bytes must not kill the drain thread."""
		stderr = io.BytesIO(b"\xff\xfe not valid utf-8\n")
		with patch("_art.session.hostController.log", new=MagicMock()) as mockLog:
			SubprocessHostController._drainStderr("name", stderr)
		self.assertTrue(mockLog.warning.called)

	def test_drainClosesItsEndOfThePipe(self) -> None:
		"""A finished drain must close core's read end.

		An open but undrained pipe blocks the host's next write forever;
		closing turns that hang into a fast failure.
		"""
		stderr = io.BytesIO(b"anything\n")
		self.assertFalse(stderr.closed)
		# test_stderrIsForwardedToTheLog asserts that what is written to stderr reaches the log,
		# mocking log here keeps the runner's log clean.
		with patch("_art.session.hostController.log", new=MagicMock()):
			SubprocessHostController._drainStderr("name", stderr)
		self.assertTrue(stderr.closed)


class TestHostStandardStreams(unittest.TestCase):
	"""The entry point's defence of the control connection, and its diagnostic channel."""

	def test_strayStdoutDoesNotCorruptTheControlStream(self) -> None:
		"""Output written to standard output after boot must not reach the wire.

		The control connection is carried on the host's standard output, so a stray ``print`` is
		enough to desynchronise rpyc's framing. The entry point folds standard output into
		standard error to prevent exactly this, and this is the test that says so.
		"""
		process = subprocess.Popen(
			[sys.executable, getProbePath("standardStreams.py")],
			stdin=subprocess.PIPE,
			stdout=subprocess.PIPE,
			stderr=subprocess.DEVNULL,  # We don't care, and a pipe buffer could fill and block
			cwd=globalVars.appDir,
			creationflags=subprocess.CREATE_NO_WINDOW,
		)
		self.addCleanup(process.wait)
		self.addCleanup(process.kill)
		conn = Connection(
			claimProcessControlStream(process),
			CoreRootService(),
			name=f"test {CONTROL_CONNECTION_NAME}",
		)
		self.addCleanup(conn.close)
		conn.bgEventLoop(daemon=True)
		# If the print had reached the wire, this would fail to deserialize rather than answer.
		self.assertEqual(conn.remoteService.ping(), "pong")


class TestControlStreamHandleOwnership(unittest.TestCase):
	"""Exactly one owner of each handle carrying the control connection.

	``PipeStream`` closes the handles it is built from.
	Anything that owns them as well -- a C runtime descriptor, or a Python file object over one --
	closes them a second time.
	Since Windows recycles handle values, that second close may land on an unrelated object rather
	than failing, so these tests assert on ownership rather than on an error.
	"""

	def test_claimingADescriptorLeavesOneOwner(self) -> None:
		"""The descriptor is released, and its handle survives for the caller to use."""
		readFd, writeFd = os.pipe()
		self.addCleanup(os.close, writeFd)
		handle = claimHandleFromDescriptor(readFd)
		with self.assertRaises(OSError):
			# The descriptor is gone, so it cannot close the handle a second time.
			os.fstat(readFd)
		# Ownership moved, rather than the object dying with the descriptor.
		message = b"still open"
		os.write(writeFd, message)
		claimed = msvcrt.open_osfhandle(handle, os.O_RDONLY)
		self.addCleanup(os.close, claimed)
		self.assertEqual(os.read(claimed, len(message)), message)

	def test_bootReleasesTheDescriptorsItDuplicates(self) -> None:
		"""``_claimControlStream`` gives its descriptors to the stream and keeps none back.

		Reading a handle out of a descriptor does not transfer ownership.
		A descriptor left behind holds a second claim, which the system closes at process
		teardown, long after the stream has closed the handle.

		The check runs in a child process, since ``_claimControlStream`` takes over the standard
		streams of whichever process calls it.
		"""
		process = subprocess.Popen(
			[sys.executable, getProbePath("controlStream.py")],
			stdin=subprocess.PIPE,
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			cwd=globalVars.appDir,
			creationflags=subprocess.CREATE_NO_WINDOW,
		)
		self.addCleanup(process.kill)
		_stdout, stderr = process.communicate(timeout=_PROCESS_TIMEOUT)
		self.assertEqual(
			process.returncode,
			0,
			f"Host boot kept a claim on its control descriptors: {stderr.decode(errors='replace')}",
		)

	def assertFailedBootStrandsNothing(self, failingClaim: int) -> None:
		"""Fail the ``failingClaim``-th descriptor claim during boot, and assert the unwind is complete.

		Runs in a child process for the same reason as
		:meth:`test_bootReleasesTheDescriptorsItDuplicates`.

		:param failingClaim: One-based index of the claim to fail.
		"""
		process = subprocess.Popen(
			[sys.executable, getProbePath("controlStreamCleanup.py"), str(failingClaim)],
			stdin=subprocess.PIPE,
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			cwd=globalVars.appDir,
			creationflags=subprocess.CREATE_NO_WINDOW,
		)
		self.addCleanup(process.kill)
		_stdout, stderr = process.communicate(timeout=_PROCESS_TIMEOUT)
		self.assertEqual(
			process.returncode,
			0,
			f"Failed host boot did not unwind cleanly: {stderr.decode(errors='replace')}",
		)

	def test_failingTheFirstClaimClosesBothDescriptors(self) -> None:
		"""A boot that fails before claiming anything still owns both descriptors, and closes both.

		Nothing has become a handle yet, so this is the case that says the descriptor half of the unwind runs.
		"""
		self.assertFailedBootStrandsNothing(1)

	def test_failingTheSecondClaimReleasesTheDescriptorAndTheHandle(self) -> None:
		"""A boot that fails after one claim owns a descriptor and a handle, and releases both.

		This is the only point where the boot path holds a descriptor and a handle,
		which are closed in different ways.
		"""
		self.assertFailedBootStrandsNothing(2)


class TestExceptionTaxonomyAcrossProcess(unittest.TestCase):
	"""An ART exception keeps its type when it crosses into a real, freshly booted host.

	``rpyc`` rebuilds a remote exception as its real class
	only when that class's module is resident in the receiving process.
	A host process does not import :mod:`_art.exceptions` just by booting,
	so unless the transport makes the taxonomy resident, a denial raised by core arrives at the host as a ``GenericException`` subclass.
	The check runs in a child process that deliberately avoids importing the taxonomy before the boundary call.
	"""

	def test_deniedCapabilityArrivesAsItsRealClass(self) -> None:
		"""A denial raised by core is catchable by its taxonomy classes in a fresh host."""
		process = subprocess.Popen(
			[sys.executable, getProbePath("exceptionTaxonomy.py")],
			stdin=subprocess.PIPE,
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			cwd=globalVars.appDir,
			creationflags=subprocess.CREATE_NO_WINDOW,
		)
		self.addCleanup(cast("IO[bytes]", process.stderr).close)
		self.addCleanup(process.kill)
		conn = Connection(
			claimProcessControlStream(process),
			CoreRootService(),
			name=f"test {CONTROL_CONNECTION_NAME}",
		)
		self.addCleanup(conn.close)
		conn.bgEventLoop(daemon=True)
		try:
			process.wait(timeout=_PROCESS_TIMEOUT)
		except subprocess.TimeoutExpired:
			process.kill()
			raise
		# The probe writes a short diagnostic and never fills the pipe, so reading after it exits
		# cannot deadlock.
		diagnostic = cast("IO[bytes]", process.stderr).read().decode(errors="replace")
		self.assertEqual(
			process.returncode,
			0,
			f"A denial raised by core reached the host as the wrong type: {diagnostic}",
		)


class TestHostLoggingIsolation(unittest.TestCase):
	"""The host process logs without importing NVDA core.

	Shared transport code logs through :mod:`_art._log`, which resolves to NVDA's ``log`` in core
	but to a stdlib logger in the host, so the host never imports ``logHandler`` (and core with it).
	The choice is made once, at import time, from the host marker,
	so it can only be observed in a process that boots as the host does.
	"""

	def test_hostDoesNotImportLogHandler(self) -> None:
		"""A host process reaches the transport without ``logHandler`` becoming resident."""
		process = subprocess.run(
			[sys.executable, getProbePath("logIsolation.py")],
			cwd=globalVars.appDir,
			creationflags=subprocess.CREATE_NO_WINDOW,
			capture_output=True,
			timeout=_PROCESS_TIMEOUT,
			check=False,
		)
		diagnostic = process.stderr.decode(errors="replace")
		self.assertEqual(
			process.returncode,
			0,
			f"The host did not stay isolated from core: {diagnostic}",
		)


class TestHostRootServiceDisconnect(unittest.TestCase):
	"""The host root service cleans up when core drops the control connection."""

	def test_onDisconnectClearsConnectionAndTerminates(self) -> None:
		"""After ``on_disconnect``, ``coreRoot`` is unavailable again and the service is terminated."""
		service = HostRootService()
		conn = MagicMock()
		service.on_connect(conn)
		# Sanity: while connected, coreRoot reaches core through the connection.
		self.assertIs(service.coreRoot, conn.root)

		service.on_disconnect(conn)

		self.assertTrue(service.terminated)
		with self.assertRaises(RuntimeError):
			_ = service.coreRoot


class TestThreadHostControllerFailureReporting(unittest.TestCase):
	"""The thread-backed controller must not report a crashed host thread as a clean exit."""

	def test_finishedThreadWithoutAStatusIsAFailure(self) -> None:
		"""A finished host thread that recorded no status died abnormally; poll reports failure, not 0."""
		controller = ThreadHostController("name")
		finished = threading.Thread(target=lambda: None)
		finished.start()
		finished.join()
		# Stand in for ``_run`` dying from a ``BaseException`` its ``except Exception`` did not catch:
		# the thread is finished, but no exit status was recorded.
		controller._thread = finished
		controller._exitStatus = None

		self.assertIsNotNone(controller.poll())
		self.assertNotEqual(controller.poll(), 0)
