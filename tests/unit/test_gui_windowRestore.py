# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Cary-rowen
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Exercise native restore messages, hook chaining, and teardown on the GUI thread."""

import ctypes
import unittest
from collections.abc import Callable
from ctypes.wintypes import DWORD, HANDLE, MSG
from typing import Any
from unittest.mock import patch

import winUser
import wx
from comtypes.client import PumpEvents
from gui import _windowRestore
from winBindings import kernel32, ole32, user32


class TestWindowRestore(unittest.TestCase):
	def setUp(self) -> None:
		self.app: wx.AppConsole = wx.GetApp() or wx.App(False)
		self._callbacks: list[Callable[[int, int, int], int]] = []
		self.addCleanup(_windowRestore.terminate)

	def _window(self, windowType: type[wx.TopLevelWindow] = wx.Frame) -> wx.TopLevelWindow:
		style: int = (
			wx.DEFAULT_DIALOG_STYLE | wx.MINIMIZE_BOX if windowType is wx.Dialog else wx.DEFAULT_FRAME_STYLE
		)
		window: wx.TopLevelWindow = windowType(None, style=style)
		self.addCleanup(lambda: window.Destroy() if window and not window.IsBeingDeleted() else None)
		window.ShowWithoutActivating()
		window.Iconize(True)
		wx.Yield()
		self.assertTrue(window.IsIconized())
		return window

	def _post(self, window: wx.TopLevelWindow, command: int = user32.SC_RESTORE) -> int:
		return user32.PostMessage(window.GetHandle(), user32.WM_SYSCOMMAND, command, 0)

	def _peek(self, window: wx.TopLevelWindow, remove: bool = True) -> MSG:
		message: MSG = MSG()
		self.assertTrue(
			user32.PeekMessage(
				ctypes.byref(message),
				window.GetHandle(),
				user32.WM_SYSCOMMAND,
				user32.WM_SYSCOMMAND,
				winUser.PM_REMOVE if remove else 0,
			),
		)
		return message

	def _installHook(self, callback: Callable[[int, int, int], int]) -> None:
		hook: int = user32.SetWindowsHookEx(
			user32.WH_GETMESSAGE,
			callback,
			None,
			kernel32.GetCurrentThreadId(),
		)
		self.assertTrue(hook)
		self._callbacks.append(callback)
		self.addCleanup(user32.UnhookWindowsHookEx, hook)

	def test_framesAndDialogsRestoreDuringComWait(self) -> None:
		windows: list[wx.TopLevelWindow] = [self._window(kind) for kind in (wx.Frame, wx.Dialog)]
		restored: int = kernel32.CreateEvent(None, False, False, None)
		self.assertTrue(restored)
		self.addCleanup(kernel32.CloseHandle, restored)

		def onIconize(event: wx.IconizeEvent) -> None:
			if not event.IsIconized():
				kernel32.SetEvent(restored)
			event.Skip()

		_windowRestore.initialize()
		for window in windows:
			window.Bind(wx.EVT_ICONIZE, onIconize)
			self.addCleanup(window.Unbind, wx.EVT_ICONIZE, handler=onIconize)
			self.assertTrue(self._post(window))
			# Wait for the restore event, not a fixed interval on a busy CI runner.
			ole32.CoWaitForMultipleHandles(0, 1000, 1, (HANDLE * 1)(restored), ctypes.byref(DWORD()))
			self.assertFalse(window.IsIconized())

	def test_multipleRestoresAreDeliveredOrRemainQueued(self) -> None:
		windows: list[wx.TopLevelWindow] = [self._window(kind) for kind in (wx.Frame, wx.Dialog)]
		_windowRestore.initialize()
		for window in windows:
			self.assertTrue(self._post(window))
		PumpEvents(0.02)
		for window in windows:
			if window.IsIconized():
				self._peek(window)
			self.assertFalse(window.IsIconized())

	def test_restorePostedAfterComStartsRetrievingMessages(self) -> None:
		window: wx.TopLevelWindow = self._window()
		posted: int | None = None

		@user32.HOOKPROC
		def postRestore(code: int, flags: int, address: int) -> int:
			nonlocal posted
			if code == user32.HC_ACTION and flags & winUser.PM_REMOVE and posted is None:
				posted = self._post(window)
			return user32.CallNextHookEx(None, code, flags, address)

		self._installHook(postRestore)
		_windowRestore.initialize()
		self.assertTrue(user32.PostMessage(window.GetHandle(), winUser.WM_NULL, 0, 0))
		PumpEvents(0.02)
		self.assertTrue(posted)
		# COM may return before retrieving the newly posted restore.
		if window.IsIconized():
			self._peek(window)
		self.assertFalse(window.IsIconized())

	def test_normalRemovalRestoresOnceButInspectionDoesNot(self) -> None:
		window: wx.TopLevelWindow = self._window()
		_windowRestore.initialize()
		self.assertTrue(self._post(window))
		self.assertEqual(self._peek(window, remove=False).message, user32.WM_SYSCOMMAND)
		self.assertTrue(window.IsIconized())
		with patch.object(user32, "DispatchMessage", wraps=user32.DispatchMessage) as dispatch:
			message: MSG = self._peek(window)
			dispatch.assert_called_once()
		self.assertEqual(message.message, winUser.WM_NULL)
		self.assertFalse(window.IsIconized())

	def test_otherSystemCommandsArePreserved(self) -> None:
		window: wx.TopLevelWindow = self._window()
		_windowRestore.initialize()
		for command in (user32.SC_CLOSE, user32.SC_MINIMIZE, user32.SC_MAXIMIZE):
			with self.subTest(command=command):
				self.assertTrue(self._post(window, command))
				message: MSG = self._peek(window)
				self.assertEqual((message.message, message.wParam), (user32.WM_SYSCOMMAND, command))

	def test_hiddenAndDisabledWindowsAreIgnored(self) -> None:
		_windowRestore.initialize()
		for state in ("hidden", "disabled"):
			with self.subTest(state=state):
				window: wx.TopLevelWindow = self._window()
				if state == "hidden":
					window.Hide()
				else:
					window.Disable()
				self.assertTrue(self._post(window))
				self.assertEqual(self._peek(window).message, user32.WM_SYSCOMMAND)

	def test_nestedRestorePreservesOtherWindowsWithoutRecursingOnSameWindow(self) -> None:
		first: wx.TopLevelWindow = self._window()
		second: wx.TopLevelWindow = self._window()
		_windowRestore.initialize()
		dispatch: Callable[[Any], int] = user32.DispatchMessage
		seen: list[int | None] = []
		consumed: list[int] = []

		def nestedDispatch(pointer: Any) -> int:
			message: MSG = ctypes.cast(pointer, ctypes.POINTER(MSG)).contents
			seen.append(message.hWnd)
			if len(seen) == 1:
				for window in (first, second):
					nested: MSG = MSG.from_buffer_copy(message)
					nested.hWnd = window.GetHandle()
					_windowRestore._dispatchRestore(nested)
					consumed.append(nested.message)
			return dispatch(pointer)

		self.assertTrue(self._post(first))
		with patch.object(user32, "DispatchMessage", side_effect=nestedDispatch):
			self._peek(first)
		self.assertEqual(seen, [first.GetHandle(), second.GetHandle()])
		self.assertEqual(consumed, [winUser.WM_NULL, winUser.WM_NULL])
		self.assertFalse(first.IsIconized())
		self.assertFalse(second.IsIconized())
		self.assertFalse(_windowRestore._restoringWindows)

	def test_existingHookCanChangeMessagesAndSurvivesTermination(self) -> None:
		window: wx.TopLevelWindow = self._window()

		@user32.HOOKPROC
		def changeCommand(code: int, flags: int, address: int) -> int:
			if code == user32.HC_ACTION and flags & winUser.PM_REMOVE:
				message: MSG = MSG.from_address(address)
				if message.hWnd == window.GetHandle() and message.message == user32.WM_SYSCOMMAND:
					message.wParam = user32.SC_RESTORE
			return user32.CallNextHookEx(None, code, flags, address)

		self._installHook(changeCommand)
		_windowRestore.initialize()
		self.assertTrue(self._post(window, user32.SC_MINIMIZE))
		self.assertEqual(self._peek(window).message, winUser.WM_NULL)
		self.assertFalse(window.IsIconized())
		window.Iconize(True)
		_windowRestore.terminate()
		self.assertTrue(self._post(window, user32.SC_MINIMIZE))
		message: MSG = self._peek(window)
		self.assertEqual(
			(message.message, message.wParam),
			(user32.WM_SYSCOMMAND, user32.SC_RESTORE),
		)
		self.assertTrue(window.IsIconized())
		self.assertIsNone(_windowRestore._hook)

	def test_registrationAndRemovalFailuresAreLoggedAndKeepConsistentState(self) -> None:
		with (
			patch.object(user32, "SetWindowsHookEx", return_value=None),
			patch.object(_windowRestore.log, "error") as logError,
		):
			_windowRestore.initialize()
			logError.assert_called_once()
		self.assertIsNone(_windowRestore._hook)
		_windowRestore.initialize()
		hook: int | None = _windowRestore._hook
		with (
			patch.object(user32, "UnhookWindowsHookEx", return_value=False),
			patch.object(_windowRestore.log, "error") as logError,
		):
			_windowRestore.terminate()
			logError.assert_called_once()
		self.assertEqual(_windowRestore._hook, hook)
		with self.assertRaises(RuntimeError):
			_windowRestore.initialize()

	def test_negativeHookCodeDoesNotInspectMessage(self) -> None:
		_windowRestore.initialize()
		with (
			patch.object(user32, "CallNextHookEx", return_value=42) as nextHook,
			patch.object(_windowRestore, "MSG") as messageType,
		):
			self.assertEqual(_windowRestore._getMessageHook(-1, winUser.PM_REMOVE, 0), 42)
			nextHook.assert_called_once_with(None, -1, winUser.PM_REMOVE, 0)
			messageType.from_address.assert_not_called()

	def test_dispatchFailureDoesNotLeaveWindowMarkedAsRestoring(self) -> None:
		window: wx.TopLevelWindow = self._window()
		_windowRestore.initialize()
		self.assertTrue(self._post(window))
		with (
			patch.object(user32, "DispatchMessage", side_effect=RuntimeError("dispatch failed")),
			patch.object(_windowRestore.log, "exception") as logException,
		):
			self._peek(window)
			logException.assert_called_once()
		self.assertFalse(_windowRestore._restoringWindows)
		self.assertTrue(self._post(window))
		self._peek(window)
		self.assertFalse(window.IsIconized())
