# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Cary-rowen
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Deliver wx window restores before a nested COM message loop can discard them."""

import ctypes
from ctypes.wintypes import MSG

import winUser
import wx
from logHandler import log
from winAPI.messageWindow import WindowMessage
from winBindings import kernel32, user32

_hook: int | None = None
_restoringWindows: set[int] = set()


def _dispatchRestore(message: MSG) -> None:
	"""Restore an available wx top-level window, consuming the command exactly once."""
	for window in wx.GetTopLevelWindows():
		if (
			not window
			or window.IsBeingDeleted()
			or window.GetHandle() != message.hWnd
			or not window.IsShown()
			or not window.IsEnabled()
		):
			continue
		hwnd: int = message.hWnd
		restore: MSG = MSG.from_buffer_copy(message)
		# The caller must not dispatch this command again after the hook returns.
		message.message = winUser.WM_NULL
		# shortcut: COM accepts SC_TASKLIST without beeping; revisit if its dispatch policy changes.
		message.wParam = user32.SC.TASKLIST
		if hwnd in _restoringWindows:
			return
		_restoringWindows.add(hwnd)
		try:
			user32.DispatchMessage(ctypes.byref(restore))
		finally:
			_restoringWindows.remove(hwnd)
		return


@user32.HOOKPROC
def _getMessageHook(code: int, flags: int, address: int) -> int:
	# Let existing hooks inspect or change the message before consuming it.
	result: int = user32.CallNextHookEx(None, code, flags, address)
	if code != user32.HC.ACTION or not flags & winUser.PM_REMOVE or _hook is None:
		return result
	try:
		message: MSG = MSG.from_address(address)
		if (
			message.message == WindowMessage.SYSTEM_COMMAND
			and message.wParam & user32.SYSCOMMAND_MASK == user32.SC.RESTORE
		):
			_dispatchRestore(message)
	except Exception:
		log.exception("Error dispatching a window restore command")
	return result


def initialize() -> None:
	"""Install the restore hook on the GUI thread.

	Failure is logged rather than raised, so that NVDA can still start without this fix.
	"""
	global _hook
	assert wx.IsMainThread()
	if _hook is not None:
		raise RuntimeError("GUI window restore hook already initialized")
	hook: int | None = user32.SetWindowsHookEx(
		user32.WH.GETMESSAGE,
		_getMessageHook,
		None,
		kernel32.GetCurrentThreadId(),
	)
	if not hook:
		log.error(f"Could not register the GUI window restore hook: {ctypes.WinError()}")
		return
	_hook = hook


def terminate() -> None:
	"""Remove the restore hook from the GUI thread.

	Failure is logged and the handle is kept, so that the rest of GUI termination can continue.
	"""
	global _hook
	assert wx.IsMainThread()
	if _hook is None:
		return
	if not user32.UnhookWindowsHookEx(_hook):
		log.error(f"Could not unregister the GUI window restore hook: {ctypes.WinError()}")
		return
	_hook = None
