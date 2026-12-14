# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later.
# For more details see: https://www.gnu.org/licenses/gpl-2.0.html

"""Tests that NVDA follows a window switch even when it drops the focus events for it (#20822).
Windows can report a focus or foreground change late, so NVDA drops the focus events that come with it.
These tests make that happen on purpose, so they don't depend on the timing of a particular Windows version.
"""

# imported methods start with underscore (_) so they don't get imported into robot files as keywords
import os as _os
import re as _re
import tempfile as _tempfile

import NvdaLib as _NvdaLib
from robot.libraries.BuiltIn import BuiltIn as _BuiltIn
from robot.libraries.Process import Process as _ProcessLib
from SystemTestSpy import _blockUntilConditionMet, _getLib
from SystemTestSpy.windows import CloseWindow as _closeWindow
from SystemTestSpy.windows import GetForegroundHwnd as _getForegroundHwnd
from SystemTestSpy.windows import GetForegroundWindowTitle as _getForegroundWindowTitle
from SystemTestSpy.windows import GetVisibleWindowTitles as _getVisibleWindowTitles
from SystemTestSpy.windows import GetWindowWithTitle as _getWindowWithTitle

_builtIn = _BuiltIn()
_process: _ProcessLib = _getLib("Process")

_MARKERS = ("droppedFocusFirst", "droppedFocusSecond")
"""Text in each Notepad window's title, so NVDA's announcement of the window can be recognized."""
_SWITCHES = 6
"""How many times to switch between the two windows."""
_DROP_SECONDS = 0.7
"""Long enough to drop every focus event of a switch, short enough for NVDA to still be watching afterwards."""
_windows = []
"""The Notepad windows opened by the test, closed in the teardown."""


def _spoken(text: str) -> str:
	"""Text reduced to lowercase letters and digits.
	The speech spy keeps speech as the synth gets it, so "fooBar.txt" is "foo Bar dot txt" there.
	"""
	return _re.sub(r"[^a-z0-9]", "", text.lower())


def _waitForSpoken(marker: str, startIndex: int, maxWaitSeconds: float) -> bool:
	"""Wait until NVDA says marker, in speech from startIndex on."""
	spy = _NvdaLib.getSpyLib()
	success, _ = _blockUntilConditionMet(
		getValue=lambda: spy.get_speech_at_index_until_now(startIndex),
		giveUpAfterSeconds=maxWaitSeconds,
		shouldStopEvaluator=lambda speech: _spoken(marker) in _spoken(speech),
		intervalBetweenSeconds=0.1,
		errorMessage=None,
	)
	return success


def _startNotepad(folder: str, marker: str) -> None:
	path = _os.path.join(folder, f"{marker}.txt")
	with open(path, "w", encoding="UTF-8") as f:
		f.write("Plain text body\n")
	_process.start_process(f'start notepad "{path}"', shell=True)
	success, window = _blockUntilConditionMet(
		getValue=lambda: _getWindowWithTitle(_re.compile(marker), lambda m: _builtIn.log(m, "DEBUG")),
		giveUpAfterSeconds=10,
		shouldStopEvaluator=lambda w: w is not None,
		intervalBetweenSeconds=0.5,
		errorMessage=None,
	)
	if not success:
		_builtIn.fatal_error(f"No window for {marker}. Visible windows: {_getVisibleWindowTitles()}")
	_windows.append(window)


def _markerOf(window) -> str:
	return next(m for m in _MARKERS if m in window.title)


def _switchTo(window, dropSeconds: float = 0) -> str:
	"""Bring a test window to the front, dropping focus events for dropSeconds.
	@return: what NVDA said within 5 seconds of the switch.
	"""
	spy = _NvdaLib.getSpyLib()
	startIndex = spy.get_next_speech_index()
	if dropSeconds:
		spy.drop_focus_events(dropSeconds)
	spy.set_foreground_window(window.hwndVal)
	success, _ = _blockUntilConditionMet(
		getValue=_getForegroundHwnd,
		giveUpAfterSeconds=3,
		shouldStopEvaluator=lambda hwnd: hwnd == window.hwndVal,
		intervalBetweenSeconds=0.1,
		errorMessage=None,
	)
	if not success:
		raise AssertionError(
			f"Couldn't bring {window.title!r} to the front, it's {_getForegroundWindowTitle()!r}",
		)
	_waitForSpoken(_markerOf(window), startIndex, maxWaitSeconds=5)
	spy.wait_for_speech_to_finish()
	return spy.get_speech_at_index_until_now(startIndex)


def test_switchWithDroppedFocusEvents() -> None:
	folder = _tempfile.mkdtemp()
	for marker in _MARKERS:
		_startNotepad(folder, marker)
	_switchTo(_windows[0])
	silent = []
	for attempt in range(_SWITCHES):
		window = _windows[(attempt + 1) % 2]
		speech = _switchTo(window, dropSeconds=_DROP_SECONDS)
		announced = _spoken(_markerOf(window)) in _spoken(speech)
		if not announced:
			silent.append(attempt)
		_builtIn.log(f"Switch {attempt} to {window.title!r}, announced: {announced}, speech: {speech!r}")
	if silent:
		raise AssertionError(f"NVDA stayed silent after switches {silent} of {_SWITCHES}")


def close_test_windows() -> None:
	while _windows:
		_closeWindow(_windows.pop())
