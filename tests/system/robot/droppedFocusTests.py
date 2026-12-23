# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, nibarAhmed
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Tests that NVDA follows a window switch even when it drops the focus events for it (#20822).

Windows can report a focus or foreground change late, so NVDA drops the focus events that come with it.
These tests make that happen on purpose, so they don't depend on the timing of a particular Windows version.
"""

# imported methods start with underscore (_) so they don't get imported into robot files as keywords
import os as _os
import re as _re
import tempfile as _tempfile
import typing as _typing

import NvdaLib as _NvdaLib
from robot.libraries.BuiltIn import BuiltIn as _BuiltIn
from robot.libraries.Process import Process as _ProcessLib
from SystemTestSpy import _blockUntilConditionMet, _getLib
from SystemTestSpy.windows import CloseWindow as _closeWindow
from SystemTestSpy.windows import GetForegroundHwnd as _getForegroundHwnd
from SystemTestSpy.windows import GetForegroundWindowTitle as _getForegroundWindowTitle
from SystemTestSpy.windows import GetVisibleWindowTitles as _getVisibleWindowTitles
from SystemTestSpy.windows import GetWindowWithTitle as _getWindowWithTitle
from SystemTestSpy.windows import Window as _Window

if _typing.TYPE_CHECKING:
	from ..libraries.SystemTestSpy.speechSpyGlobalPlugin import NVDASpyLib

_builtIn: _BuiltIn = _BuiltIn()
_process: _ProcessLib = _getLib("Process")

_MARKERS: tuple[str, str] = ("droppedFocusFirst", "droppedFocusSecond")
"""Text in each Notepad window's title, so NVDA's announcement of the window can be recognized."""

_SWITCHES: int = 6
"""How many times to switch between the two windows."""

_MAX_SETUP_SWITCHES: int = 6
"""How many times to switch without dropping focus events, to get NVDA to follow, before giving up."""

_DROP_SECONDS: float = 0.7
"""Long enough to drop every focus event of a switch, but short enough for NVDA to still be watching."""

_SPEECH_SECONDS: float = 5
"""How long NVDA gets to announce the window after a switch."""


def _spoken(text: str) -> str:
	"""Reduce text to lowercase letters and digits.

	The speech spy keeps speech as the synth gets it, so "fooBar.txt" is "foo Bar dot txt" there.
	"""
	return _re.sub(r"[^a-z0-9]", "", text.lower())


def _waitForSpoken(marker: str, startIndex: int, maxWaitSeconds: float) -> None:
	"""Wait until NVDA says marker in speech from startIndex on, or the time is up.

	:param marker: The text to wait for, compared as by :func:`_spoken`.
	:param startIndex: The index of the first speech to look in.
	:param maxWaitSeconds: How long to wait before giving up.
	"""
	spy: NVDASpyLib = _NvdaLib.getSpyLib()
	_blockUntilConditionMet(
		getValue=lambda: spy.get_speech_at_index_until_now(startIndex),
		giveUpAfterSeconds=maxWaitSeconds,
		shouldStopEvaluator=lambda speech: _spoken(marker) in _spoken(speech),
		intervalBetweenSeconds=0.1,
		errorMessage=None,
	)


def _findWindow(marker: str) -> _Window | None:
	"""Find the Notepad window with marker at the start of its title, if there is one."""
	return _getWindowWithTitle(_re.compile(marker), lambda m: _builtIn.log(m, "DEBUG"))


def _startNotepad(folder: str, marker: str) -> _Window:
	"""Open a new text file in Notepad.

	:param folder: The folder to create the file in.
	:param marker: The name of the file, without its extension.
	:return: The new Notepad window.
	"""
	path: str = _os.path.join(folder, f"{marker}.txt")
	with open(path, "w", encoding="UTF-8") as f:
		f.write("Plain text body\n")
	_process.start_process(f'start notepad "{path}"', shell=True)
	_, window = _blockUntilConditionMet(
		getValue=lambda: _findWindow(marker),
		giveUpAfterSeconds=10,
		shouldStopEvaluator=lambda w: w is not None,
		intervalBetweenSeconds=0.5,
		errorMessage=None,
	)
	if window is None:
		_builtIn.fatal_error(f"No window for {marker}. Visible windows: {_getVisibleWindowTitles()}")
	return window


def _markerOf(window: _Window) -> str:
	"""Get the marker in the title of a test window."""
	return next(m for m in _MARKERS if m in window.title)


def _switchTo(window: _Window, dropSeconds: float = 0) -> str:
	"""Bring a test window to the front, dropping focus events for a while.

	:param window: The window to switch to.
	:param dropSeconds: How long to drop focus events for, or 0 to not drop any.
	:return: What NVDA said after the switch.
	"""
	spy: NVDASpyLib = _NvdaLib.getSpyLib()
	startIndex: int = spy.get_next_speech_index()
	if dropSeconds:
		spy.dropFocusEvents(dropSeconds)
	spy.setForegroundWindow(window.hwndVal)
	isInForeground, _ = _blockUntilConditionMet(
		getValue=_getForegroundHwnd,
		giveUpAfterSeconds=3,
		shouldStopEvaluator=lambda hwnd: hwnd == window.hwndVal,
		intervalBetweenSeconds=0.1,
		errorMessage=None,
	)
	if not isInForeground:
		raise AssertionError(
			f"Couldn't bring {window.title!r} to the front, it's {_getForegroundWindowTitle()!r}",
		)
	_waitForSpoken(_markerOf(window), startIndex, maxWaitSeconds=_SPEECH_SECONDS)
	spy.wait_for_speech_to_finish()
	return spy.get_speech_at_index_until_now(startIndex)


def _isAnnounced(window: _Window, speech: str) -> bool:
	"""Check whether NVDA announced a test window in the given speech."""
	return _spoken(_markerOf(window)) in _spoken(speech)


def _switchUntilAnnounced(windows: list[_Window]) -> int:
	"""Switch between the test windows, without dropping focus events, until NVDA announces one.

	Opening a window can leave NVDA's focus on a different window than the one in the foreground.
	Windows sometimes fires the foreground event for a new window without bringing it to the front,
	and then fires no events for the next switch to it.

	:param windows: The windows to switch between.
	:return: The index in windows of the announced window, which now has NVDA's focus.
	"""
	for attempt in range(_MAX_SETUP_SWITCHES):
		index: int = attempt % len(windows)
		if _isAnnounced(windows[index], _switchTo(windows[index])):
			return index
		_builtIn.log(f"NVDA didn't announce {windows[index].title!r} during setup, on attempt {attempt}")
	raise AssertionError(
		f"NVDA announced no window in {_MAX_SETUP_SWITCHES} switches without dropped focus events",
	)


def test_switchWithDroppedFocusEvents() -> None:
	"""Check that NVDA announces each window switched to, even when it drops the focus events for it."""
	folder: str = _tempfile.mkdtemp()
	windows: list[_Window] = [_startNotepad(folder, marker) for marker in _MARKERS]
	startIndex: int = _switchUntilAnnounced(windows)
	silent: list[int] = []
	for attempt in range(_SWITCHES):
		window: _Window = windows[(startIndex + attempt + 1) % len(windows)]
		speech: str = _switchTo(window, dropSeconds=_DROP_SECONDS)
		isAnnounced: bool = _isAnnounced(window, speech)
		if not isAnnounced:
			silent.append(attempt)
		_builtIn.log(f"Switch {attempt} to {window.title!r}, announced: {isAnnounced}, speech: {speech!r}")
	if silent:
		raise AssertionError(f"NVDA stayed silent after switches {silent} of {_SWITCHES}")


def closeTestWindows() -> None:
	"""Close the Notepad windows opened by the test."""
	for marker in _MARKERS:
		window: _Window | None = _findWindow(marker)
		if window is not None:
			_closeWindow(window)
