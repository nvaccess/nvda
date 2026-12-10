# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, nibarAhmed
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Tests for recovering focus after a focus winEvent is dropped too early (#20822)."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import eventHandler
import IAccessibleHandler
import NVDAObjects
import NVDAObjects.window
import winUser

OLD_WINDOW = 100
NEW_WINDOW = 200


class TestRecoverDroppedFocus(unittest.TestCase):
	def setUp(self) -> None:
		self.foreground = OLD_WINDOW
		self.realFocusWindow = OLD_WINDOW
		# Windows NVDA would accept a focus event for. By default, those in the foreground.
		self.accepted = lambda window: window == self.foreground
		self.now = 1000.0
		self.focus = self._windowObject(OLD_WINDOW)
		self.realFocus = object()
		self.hungWindows = set()
		self.hiddenWindows = set()
		patches = [
			patch.object(winUser, "getForegroundWindow", lambda: self.foreground),
			patch.object(winUser, "getClassName", lambda hwnd: "cls"),
			patch.object(winUser, "isHungAppWindow", lambda hwnd: hwnd in self.hungWindows),
			patch.object(winUser, "isWindowVisible", lambda hwnd: hwnd not in self.hiddenWindows),
			patch.object(
				winUser,
				"getGUIThreadInfo",
				lambda threadID: SimpleNamespace(hwndFocus=self.realFocusWindow),
			),
			patch.object(
				eventHandler,
				"shouldAcceptEvent",
				lambda eventName, windowHandle=None: self.accepted(windowHandle),
			),
			patch.object(IAccessibleHandler.time, "monotonic", lambda: self.now),
			patch.object(IAccessibleHandler.core, "requestPump"),
			patch.object(NVDAObjects.NVDAObject, "objectWithFocus", lambda: self.realFocus),
			patch.object(eventHandler, "queueEvent"),
			patch.object(IAccessibleHandler, "_droppedFocusDeadline", 0.0),
			patch.object(IAccessibleHandler, "_leftBehindSince", 0.0),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)
		self.requestPump = IAccessibleHandler.core.requestPump
		self.queueEvent = eventHandler.queueEvent
		focusPatch = patch.object(eventHandler, "lastQueuedFocusObject", self.focus)
		focusPatch.start()
		self.addCleanup(focusPatch.stop)

	@staticmethod
	def _windowObject(windowHandle: int) -> NVDAObjects.window.Window:
		obj = object.__new__(NVDAObjects.window.Window)
		obj.windowHandle = windowHandle
		return obj

	def _pump(self, seconds: float = 0.0) -> None:
		self.now += seconds
		IAccessibleHandler._recoverDroppedFocus()

	def _pumpPastGrace(self) -> None:
		"""Pump, then pump again once NVDA's focus could have been left behind for LEFT_BEHIND_GRACE."""
		self._pump(0.01)
		self._pump(IAccessibleHandler.LEFT_BEHIND_GRACE)

	def _switch(self) -> None:
		"""Windows has moved the foreground and the real focus to the new window."""
		self.foreground = NEW_WINDOW
		self.realFocusWindow = NEW_WINDOW

	def test_doesNothingWithoutDroppedEvents(self) -> None:
		self._switch()
		self._pump(0.01)
		self.requestPump.assert_not_called()
		self.queueEvent.assert_not_called()

	def test_movesFocusWhenForegroundCatchesUp(self) -> None:
		"""GetForegroundWindow reported the switch after the new window's focus winEvent was dropped."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self.realFocusWindow = NEW_WINDOW
		self._pump(0.01)
		# The old window is still the foreground, so NVDA's focus is fine for now. Keep watching.
		self.requestPump.assert_called()
		self.queueEvent.assert_not_called()
		self.foreground = NEW_WINDOW
		self._pump(0.01)
		# Give the app's own focus event a chance first.
		self.queueEvent.assert_not_called()
		self._pump(IAccessibleHandler.LEFT_BEHIND_GRACE)
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)
		# Only recovered once.
		self.requestPump.reset_mock()
		self._pump(0.01)
		self.requestPump.assert_not_called()
		self.queueEvent.assert_called_once()

	def test_movesFocusWhenFocusWindowIsAttachedLate(self) -> None:
		"""The foreground was already right, but the focus window wasn't part of it yet,
		as when Chromium moves a document window into its new top-level window.
		"""
		self.foreground = NEW_WINDOW
		# Still attached to a hidden window.
		self.realFocusWindow = 300
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()
		self.realFocusWindow = NEW_WINDOW
		self._pumpPastGrace()
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)

	def test_waitsForAppsOwnFocusEvent(self) -> None:
		"""Apps often report their own focus a little late, such as through UI Automation.
		Don't announce the focus a second time before then.
		"""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		self._pump(0.01)
		eventHandler.lastQueuedFocusObject = self._windowObject(NEW_WINDOW)
		self._pump(IAccessibleHandler.LEFT_BEHIND_GRACE)
		self.queueEvent.assert_not_called()

	def test_waitsAgainWhenFocusIsLeftBehindAgain(self) -> None:
		"""The wait counts from when NVDA's focus was last left behind, not from the first time."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		self._pump(0.01)
		eventHandler.lastQueuedFocusObject = self._windowObject(NEW_WINDOW)
		self._pump(0.01)
		eventHandler.lastQueuedFocusObject = self.focus
		step = IAccessibleHandler.LEFT_BEHIND_GRACE * 0.6
		self._pump(step)
		self._pump(step)
		# Longer than the wait since first left behind, but not since left behind again.
		self.queueEvent.assert_not_called()
		self._pump(step)
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)

	def test_waitsForAppsOwnFocusEventWhileGettingFocus(self) -> None:
		"""Getting the focus can be slow, and the app may report its own focus meanwhile."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()

		def objectWithFocus():
			eventHandler.lastQueuedFocusObject = self._windowObject(NEW_WINDOW)
			return self.realFocus

		with patch.object(NVDAObjects.NVDAObject, "objectWithFocus", objectWithFocus):
			self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_triesAgainWhenFocusIsUnavailable(self) -> None:
		"""During a switch, getting the focus can briefly fail."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		realFocus = self.realFocus
		self.realFocus = None
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()
		self.realFocus = realFocus
		self._pump(0.01)
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)

	def test_honorsUIAFocusSuppression(self) -> None:
		"""Such as the task switching frame, which the explorer app module ignores focus for."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		self.realFocus = SimpleNamespace(shouldAllowUIAFocusEvent=False)
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_validatesFocusLikeAnAppsFocusEvent(self) -> None:
		"""Such as dropping IAccessible focus events an object doesn't allow."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		with patch.object(IAccessibleHandler, "processFocusNVDAEvent") as processFocusNVDAEvent:
			self._pumpPastGrace()
		processFocusNVDAEvent.assert_called_once_with(self.realFocus)

	def test_keepsFocusThatWouldStillBeAccepted(self) -> None:
		"""Such as a menu, which isn't inside the foreground window."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		self.accepted = lambda window: window in (NEW_WINDOW, OLD_WINDOW)
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_movesFocusFromHiddenWindowThatWouldStillBeAccepted(self) -> None:
		"""Such as the hidden, but topmost, window Windows focuses during alt+tab."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		self.accepted = lambda window: window in (NEW_WINDOW, OLD_WINDOW)
		self.hiddenWindows.add(OLD_WINDOW)
		self._pumpPastGrace()
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)

	def test_keepsFocusWhenRealFocusIsHidden(self) -> None:
		"""Such as the topmost window Windows focuses during alt+tab, which NVDA would accept."""
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		self.accepted = lambda window: window == NEW_WINDOW
		self.hiddenWindows.add(NEW_WINDOW)
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_keepsFocusWithoutRealFocus(self) -> None:
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self.foreground = NEW_WINDOW
		self.realFocusWindow = 0
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_keepsFocusWhenRealFocusIsHung(self) -> None:
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		self.hungWindows.add(NEW_WINDOW)
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_waitsWhileThereIsNoForeground(self) -> None:
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self.foreground = 0
		self.realFocusWindow = NEW_WINDOW
		self.accepted = lambda window: window == NEW_WINDOW
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()
		self.requestPump.assert_called()

	def test_doesNotQueueNVDAsOwnFocus(self) -> None:
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._switch()
		self.realFocus = self.focus
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_stopsWatchingAfterTimeout(self) -> None:
		IAccessibleHandler._noteDroppedFocusWinEvent()
		self._pump(IAccessibleHandler.DROPPED_FOCUS_TIMEOUT + 0.1)
		self._switch()
		self.requestPump.reset_mock()
		self._pump(0.01)
		self.requestPump.assert_not_called()
		self.queueEvent.assert_not_called()


class TestDroppedFocusWinEvents(unittest.TestCase):
	def test_foregroundWinEventForBackgroundWindowStartsWatching(self) -> None:
		with (
			patch.object(IAccessibleHandler, "_droppedFocusDeadline", 0.0),
			patch.object(winUser, "getForegroundWindow", lambda: OLD_WINDOW),
		):
			self.assertFalse(
				IAccessibleHandler.processForegroundWinEvent(NEW_WINDOW, winUser.OBJID_CLIENT, 0),
			)
			self.assertTrue(IAccessibleHandler._droppedFocusDeadline)
