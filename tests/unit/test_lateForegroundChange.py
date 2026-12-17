# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, nibarAhmed
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Tests for recovering focus after a focus winEvent is dropped too early (#20822)."""

import unittest
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import eventHandler
import IAccessibleHandler
import NVDAObjects
import NVDAObjects.window
import winUser
from IAccessibleHandler import _droppedFocus
from IAccessibleHandler._droppedFocus import DroppedFocusRecovery

OLD_WINDOW: int = 100
NEW_WINDOW: int = 200
OTHER_WINDOW: int = 300


class TestRecoverDroppedFocus(unittest.TestCase):
	"""Tests when :class:`DroppedFocusRecovery` moves NVDA's focus, and when it leaves it alone."""

	def setUp(self) -> None:
		"""Start with NVDA's focus and the real focus in the old window, with Windows and the clock faked."""
		self.recovery: DroppedFocusRecovery = DroppedFocusRecovery()
		self.foreground: int = OLD_WINDOW
		self.realFocusWindow: int = OLD_WINDOW
		# Windows NVDA would accept a focus event for. By default, those in the foreground.
		self.isAccepted: Callable[[int], bool] = lambda window: window == self.foreground
		self.now: float = 1000.0
		self.focus: NVDAObjects.window.Window = self._windowObject(OLD_WINDOW)
		self.realFocus: object | None = object()
		self.hungWindows: set[int] = set()
		self.hiddenWindows: set[int] = set()
		patches: list[Any] = [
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
				lambda eventName, windowHandle: self.isAccepted(windowHandle),
			),
			patch.object(_droppedFocus.time, "monotonic", lambda: self.now),
			patch.object(NVDAObjects.NVDAObject, "objectWithFocus", lambda: self.realFocus),
			patch.object(eventHandler, "lastQueuedFocusObject", self.focus),
		]
		for p in patches:
			p.start()
			self.addCleanup(p.stop)
		self.requestPump: MagicMock = self._startMock(_droppedFocus.core, "requestPump")
		self.queueEvent: MagicMock = self._startMock(eventHandler, "queueEvent")

	def _startMock(self, target: object, attribute: str) -> MagicMock:
		"""Replace an attribute with a mock until the end of the test."""
		patcher: Any = patch.object(target, attribute)
		self.addCleanup(patcher.stop)
		return patcher.start()

	@staticmethod
	def _windowObject(windowHandle: int) -> NVDAObjects.window.Window:
		"""Create an object for a window, without looking up the window."""
		obj: NVDAObjects.window.Window = object.__new__(NVDAObjects.window.Window)
		obj.windowHandle = windowHandle
		return obj

	def _pump(self, seconds: float = 0.0) -> None:
		"""Let some time pass, then do what each core pump does."""
		self.now += seconds
		self.recovery.recover()

	def _pumpPastGrace(self) -> None:
		"""Pump, then pump again once NVDA's focus could have been left behind long enough."""
		self._pump(0.01)
		self._pump(self.recovery._LEFT_BEHIND_GRACE)

	def _switch(self) -> None:
		"""Move the foreground and the real focus to the new window, as Windows does in a switch."""
		self.foreground = NEW_WINDOW
		self.realFocusWindow = NEW_WINDOW

	def test_doesNothingWithoutDroppedEvents(self) -> None:
		"""A switch without dropped winEvents is left to the app's own focus event."""
		self._switch()
		self._pump(0.01)
		self.requestPump.assert_not_called()
		self.queueEvent.assert_not_called()

	def test_movesFocusWhenForegroundCatchesUp(self) -> None:
		"""GetForegroundWindow reported the switch after the new window's focus winEvent was dropped."""
		self.recovery.noteDroppedWinEvent()
		self.realFocusWindow = NEW_WINDOW
		self._pump(0.01)
		# The old window is still the foreground, so NVDA's focus is fine for now. Keep watching.
		self.requestPump.assert_called()
		self.queueEvent.assert_not_called()
		self.foreground = NEW_WINDOW
		self._pump(0.01)
		# Give the app's own focus event a chance first.
		self.queueEvent.assert_not_called()
		self._pump(self.recovery._LEFT_BEHIND_GRACE)
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)
		# Only recovered once.
		self.requestPump.reset_mock()
		self._pump(0.01)
		self.requestPump.assert_not_called()
		self.queueEvent.assert_called_once()

	def test_movesFocusWhenFocusWindowIsAttachedLate(self) -> None:
		"""The foreground was already right, but the focus window wasn't part of it yet.

		This happens when Chromium moves a document window into its new top-level window.
		"""
		self.foreground = NEW_WINDOW
		# Still attached to a hidden window.
		self.realFocusWindow = OTHER_WINDOW
		self.recovery.noteDroppedWinEvent()
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()
		self.realFocusWindow = NEW_WINDOW
		self._pumpPastGrace()
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)

	def test_waitsForAppsOwnFocusEvent(self) -> None:
		"""Apps often report their own focus a little late, such as through UI Automation.

		Don't announce the focus a second time before then.
		"""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		self._pump(0.01)
		eventHandler.lastQueuedFocusObject = self._windowObject(NEW_WINDOW)
		self._pump(self.recovery._LEFT_BEHIND_GRACE)
		self.queueEvent.assert_not_called()

	def test_waitsAgainWhenFocusIsLeftBehindAgain(self) -> None:
		"""The wait counts from when NVDA's focus was last left behind, not from the first time."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		self._pump(0.01)
		eventHandler.lastQueuedFocusObject = self._windowObject(NEW_WINDOW)
		self._pump(0.01)
		eventHandler.lastQueuedFocusObject = self.focus
		step: float = self.recovery._LEFT_BEHIND_GRACE * 0.6
		self._pump(step)
		self._pump(step)
		# Longer than the wait since first left behind, but not since left behind again.
		self.queueEvent.assert_not_called()
		self._pump(step)
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)

	def test_waitsForAppsOwnFocusEventWhileGettingFocus(self) -> None:
		"""Getting the focus can be slow, and the app may report its own focus meanwhile."""
		self.recovery.noteDroppedWinEvent()
		self._switch()

		def objectWithFocus() -> object | None:
			"""Report the app's own focus before returning."""
			eventHandler.lastQueuedFocusObject = self._windowObject(NEW_WINDOW)
			return self.realFocus

		with patch.object(NVDAObjects.NVDAObject, "objectWithFocus", objectWithFocus):
			self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_triesAgainWhenFocusIsUnavailable(self) -> None:
		"""During a switch, getting the focus can briefly fail."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		realFocus: object | None = self.realFocus
		self.realFocus = None
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()
		self.realFocus = realFocus
		self._pump(0.01)
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)

	def test_honorsUIAFocusSuppression(self) -> None:
		"""Such as the task switching frame, which the explorer app module ignores focus for."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		self.realFocus = SimpleNamespace(shouldAllowUIAFocusEvent=False)
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_validatesFocusLikeAnAppsFocusEvent(self) -> None:
		"""Such as dropping IAccessible focus events an object doesn't allow."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		with patch.object(_droppedFocus, "processFocusNVDAEvent") as processFocusNVDAEvent:
			self._pumpPastGrace()
		processFocusNVDAEvent.assert_called_once_with(self.realFocus)

	def test_keepsFocusThatWouldStillBeAccepted(self) -> None:
		"""Such as a menu, which isn't inside the foreground window."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		self.isAccepted = lambda window: window in (NEW_WINDOW, OLD_WINDOW)
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_movesFocusFromHiddenWindowThatWouldStillBeAccepted(self) -> None:
		"""Such as the hidden, but topmost, window Windows focuses during alt+tab."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		self.isAccepted = lambda window: window in (NEW_WINDOW, OLD_WINDOW)
		self.hiddenWindows.add(OLD_WINDOW)
		self._pumpPastGrace()
		self.queueEvent.assert_called_once_with("gainFocus", self.realFocus)

	def test_keepsFocusWhenRealFocusIsHidden(self) -> None:
		"""Such as the topmost window Windows focuses during alt+tab, which NVDA would accept."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		self.isAccepted = lambda window: window == NEW_WINDOW
		self.hiddenWindows.add(NEW_WINDOW)
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_keepsFocusWithoutRealFocus(self) -> None:
		"""There is nothing to move to when no window has the focus."""
		self.recovery.noteDroppedWinEvent()
		self.foreground = NEW_WINDOW
		self.realFocusWindow = 0
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_keepsFocusWhenRealFocusIsHung(self) -> None:
		"""Getting the focus of a hung app would block NVDA."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		self.hungWindows.add(NEW_WINDOW)
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_waitsWhileThereIsNoForeground(self) -> None:
		"""During a switch, there can briefly be no foreground window."""
		self.recovery.noteDroppedWinEvent()
		self.foreground = 0
		self.realFocusWindow = NEW_WINDOW
		self.isAccepted = lambda window: window == NEW_WINDOW
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()
		self.requestPump.assert_called()

	def test_doesNotQueueNVDAsOwnFocus(self) -> None:
		"""The real focus is what NVDA already has, so it isn't announced again."""
		self.recovery.noteDroppedWinEvent()
		self._switch()
		self.realFocus = self.focus
		self._pumpPastGrace()
		self.queueEvent.assert_not_called()

	def test_stopsWatchingAfterTimeout(self) -> None:
		"""A switch long after the dropped winEvent isn't recovered, and the core isn't kept pumping."""
		self.recovery.noteDroppedWinEvent()
		self._pump(self.recovery._TIMEOUT + 0.1)
		self._switch()
		self.requestPump.reset_mock()
		self._pump(0.01)
		self.requestPump.assert_not_called()
		self.queueEvent.assert_not_called()


class TestDroppedFocusWinEvents(unittest.TestCase):
	"""Tests that dropping a winEvent in IAccessibleHandler starts the recovery."""

	def test_foregroundWinEventForBackgroundWindowStartsWatching(self) -> None:
		"""Such as when GetForegroundWindow reports the switch late."""
		recovery: DroppedFocusRecovery = DroppedFocusRecovery()
		with (
			patch.object(IAccessibleHandler, "_getDroppedFocusRecovery", lambda: recovery),
			patch.object(winUser, "getForegroundWindow", lambda: OLD_WINDOW),
		):
			self.assertFalse(
				IAccessibleHandler.processForegroundWinEvent(NEW_WINDOW, winUser.OBJID_CLIENT, 0),
			)
			self.assertTrue(recovery._deadline)
