# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Deterministic checks for overlapping ART pipe closure."""

import threading
import unittest
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING
from unittest.mock import Mock, call, patch

if TYPE_CHECKING:
	from collections.abc import Callable, Generator

	from pywintypes import HANDLEType

	type _Handle = int | HANDLEType

import win32file
import win32pipe
from _art.transport.stream import PipeStream

_TIMEOUT = 3.0


@contextmanager
def _mockHandleOperation(
	handles: tuple[_Handle, _Handle],
	name: str,
	sideEffect: Callable[[_Handle], None] | BaseException | None = None,
) -> Generator[Mock]:
	"""Mock only this fixture's handles; other ART threads may still be unwinding."""
	original = getattr(win32file, name)
	operation = Mock(side_effect=sideEffect)

	def dispatch(handle: _Handle, *args: object) -> object:
		if handle in handles:
			return operation(handle, *args)
		return original(handle, *args)

	with patch.object(win32file, name, side_effect=dispatch):
		yield operation


class _ObservedLock:
	"""Signal contention before blocking on the stream's real lock."""

	def __init__(self, lock: threading.Lock) -> None:
		self.lock = lock
		self.contended = threading.Event()

	def __enter__(self) -> None:
		if not self.lock.acquire(blocking=False):
			self.contended.set()
			self.lock.acquire()

	def __exit__(self, *args: object) -> None:
		self.lock.release()


class TestPipeStream(unittest.TestCase):
	def makeStream(self, integerHandles: bool) -> PipeStream:
		# Use real PyHANDLE objects, but mock stream closure. Their owners release
		# the handles after the test, so no synthetic value can close a live handle.
		incoming, outgoing = win32pipe.CreatePipe(None, 0)
		self.addCleanup(incoming.Close)
		self.addCleanup(outgoing.Close)
		if integerHandles:
			return PipeStream(int(incoming), int(outgoing))
		return PipeStream(incoming, outgoing)

	def test_repeatedClose(self) -> None:
		for integerHandles in (False, True):
			with self.subTest(integerHandles=integerHandles):
				stream = self.makeStream(integerHandles)
				handles = (stream.incoming, stream.outgoing)
				with _mockHandleOperation(handles, "CloseHandle") as close:
					stream.close()
					stream.close()
				self.assertTrue(stream.closed)
				self.assertEqual(close.call_args_list, [call(handle) for handle in handles])

	def test_overlappingClose(self) -> None:
		# Pause at either native close. The outgoing pause also proves that a
		# second close cannot return while the first is still releasing that handle.
		for integerHandles in (False, True):
			for pausedHandle in (0, 1):
				with self.subTest(integerHandles=integerHandles, pausedHandle=pausedHandle):
					self.checkOverlappingClose(integerHandles, pausedHandle)

	def checkOverlappingClose(
		self,
		integerHandles: bool,
		pausedHandle: int,
		ioOperation: str | None = None,
	) -> None:
		stream = self.makeStream(integerHandles)
		handles = (stream.incoming, stream.outgoing)
		assert isinstance(stream._closeLock, threading.Lock)
		observedLock = _ObservedLock(stream._closeLock)
		stream._closeLock = observedLock
		insideClose = threading.Event()
		releaseClose = threading.Event()
		secondFinished = threading.Event()
		errors: list[str | BaseException] = []

		def nativeClose(handle: _Handle) -> None:
			if handle == handles[pausedHandle]:
				insideClose.set()
				if not releaseClose.wait(_TIMEOUT):
					errors.append("Timed out waiting to release native close")

		def secondClose() -> None:
			try:
				if ioOperation is None:
					stream.close()
				else:
					with self.assertRaises(EOFError):
						if ioOperation == "ReadFile":
							stream.read(1)
						else:
							stream.write(b"x")
			except BaseException as error:  # noqa: BLE001 -- report worker failures on the test thread.
				errors.append(error)
			finally:
				secondFinished.set()

		first = threading.Thread(target=stream.close, daemon=True)
		second = threading.Thread(target=secondClose, daemon=True)
		with ExitStack() as stack:
			close = stack.enter_context(_mockHandleOperation(handles, "CloseHandle", nativeClose))
			if ioOperation is not None:
				stack.enter_context(
					_mockHandleOperation(
						handles,
						ioOperation,
						win32file.error(109, ioOperation, "broken pipe"),
					),
				)
			try:
				first.start()
				self.assertTrue(insideClose.wait(_TIMEOUT), "First close never reached native closure")
				second.start()
				self.assertTrue(
					observedLock.contended.wait(_TIMEOUT),
					"Second close did not wait for the lock",
				)
				self.assertFalse(secondFinished.is_set())
				self.assertEqual(close.call_count, pausedHandle + 1)
			finally:
				releaseClose.set()
				first.join(_TIMEOUT)
				if second.ident is not None:
					second.join(_TIMEOUT)
				stream.close()
			self.assertFalse(first.is_alive())
			self.assertFalse(second.is_alive())
			self.assertEqual(errors, [])
			self.assertTrue(stream.closed)
			self.assertEqual(close.call_args_list, [call(handle) for handle in handles])

	def test_ioFailureOverlapsClose(self) -> None:
		for integerHandles in (False, True):
			for operation in ("ReadFile", "WriteFile"):
				with self.subTest(integerHandles=integerHandles, operation=operation):
					self.checkOverlappingClose(integerHandles, 0, operation)

	def test_createPairUsesArtStreams(self) -> None:
		first, second = PipeStream.create_pair()
		self.addCleanup(first.close)
		self.addCleanup(second.close)
		self.assertIsInstance(first, PipeStream)
		self.assertIsInstance(second, PipeStream)
		self.assertIsNot(first._closeLock, second._closeLock)
		first.write(b"x")
		self.assertEqual(second.read(1), b"x")
