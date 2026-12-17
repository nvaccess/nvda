# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, nibarAhmed
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Recovering NVDA's focus after a focus winEvent is dropped too early (#20822).

A focus winEvent is dropped when its window doesn't look like part of the foreground window yet.
For example, GetForegroundWindow can report a switch late,
or Chromium can fire focus for a document window before moving it into its new top-level window.
Nothing fires again once things settle, so NVDA is left on the old focus.
So after dropping one, watch for a moment when the real focus is visible and would be accepted
but NVDA's focus is hidden or would not be accepted, and move NVDA's focus to the real focus.
Hidden windows don't count, such as the topmost one Windows focuses during alt+tab.
"""

import time

import core
import eventHandler
import NVDAObjects
import NVDAObjects.window
import winUser
from logHandler import log

# Lazy, as this package imports this module.
lazy from . import processFocusNVDAEvent


class DroppedFocusRecovery:
	"""Moves NVDA's focus to the real focus when it is left behind after a dropped winEvent.

	Call :meth:`noteDroppedWinEvent` when dropping a focus or foreground winEvent,
	and :meth:`recover` each time the core pumps.
	"""

	_TIMEOUT: float = 2.0
	"""How long to keep watching after a focus or foreground winEvent is dropped, in seconds."""

	_LEFT_BEHIND_GRACE: float = 0.5
	"""How long NVDA's focus must stay left behind before recovering, in seconds.

	Apps often report their own focus a little later, such as through UI Automation.
	Recovering before then would announce the focus twice.
	"""

	def __init__(self) -> None:
		"""Start out not watching."""
		self._deadline: float = 0.0
		"""When to stop watching, or 0 if not watching."""

		self._leftBehindSince: float = 0.0
		"""When NVDA's focus was first seen left behind while watching, or 0 if it isn't."""

	def noteDroppedWinEvent(self) -> None:
		"""Start or extend the watch, after a focus or foreground winEvent was dropped."""
		self._deadline = time.monotonic() + self._TIMEOUT

	def _isFocusLeftBehind(self) -> bool:
		"""Check whether NVDA's focus is left behind while the real focus is elsewhere.

		The real focus must be visible and NVDA would accept a focus event for it,
		but NVDA's own focus is hidden or would not be accepted.
		"""
		realFocusWindow: int | None = winUser.getGUIThreadInfo(0).hwndFocus
		if (
			not realFocusWindow
			# Getting the focus of a hung app would block the core, as for its winEvents.
			or winUser.isHungAppWindow(realFocusWindow)
			or not winUser.isWindowVisible(realFocusWindow)
			or not eventHandler.shouldAcceptEvent("gainFocus", windowHandle=realFocusWindow)
		):
			return False
		focus: NVDAObjects.NVDAObject | None = eventHandler.lastQueuedFocusObject
		return not (
			isinstance(focus, NVDAObjects.window.Window)
			and winUser.isWindowVisible(focus.windowHandle)
			and eventHandler.shouldAcceptEvent("gainFocus", windowHandle=focus.windowHandle)
		)

	def recover(self) -> None:
		"""Move NVDA's focus to the real focus if it stays left behind while watching.

		It must have been left behind for :attr:`_LEFT_BEHIND_GRACE` first.
		Keeps the core pumping while watching.
		"""
		if not self._deadline:
			return
		now: float = time.monotonic()
		if now > self._deadline:
			self._deadline = self._leftBehindSince = 0.0
			return
		foregroundWindow: int | None = winUser.getForegroundWindow()
		# During a switch, there can briefly be no foreground window.
		if not foregroundWindow or not self._isFocusLeftBehind():
			self._leftBehindSince = 0.0
			core.requestPump()
			return
		# Give the app's own focus event a chance to arrive first.
		if not self._leftBehindSince:
			self._leftBehindSince = now
		if now - self._leftBehindSince < self._LEFT_BEHIND_GRACE:
			core.requestPump()
			return
		obj: NVDAObjects.NVDAObject | None = NVDAObjects.NVDAObject.objectWithFocus()
		# Getting the focus can be slow, and the app may have reported its own focus meanwhile.
		if not self._isFocusLeftBehind() or obj == eventHandler.lastQueuedFocusObject:
			self._deadline = self._leftBehindSince = 0.0
			return
		# During a switch, the focus can briefly be unavailable.
		if not obj:
			core.requestPump()
			return
		self._deadline = self._leftBehindSince = 0.0
		# As for a focus event from the app, the object can choose to ignore it.
		if not getattr(obj, "shouldAllowUIAFocusEvent", True):
			return
		log.debugWarning(
			"A focus winEvent was dropped and NVDA's focus was left behind in foreground window "
			f"{foregroundWindow} ({winUser.getClassName(foregroundWindow)}), "
			"moving focus to the real focus",
		)
		processFocusNVDAEvent(obj)
