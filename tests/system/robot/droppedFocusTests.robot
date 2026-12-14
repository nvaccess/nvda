# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later.
# For more details see: https://www.gnu.org/licenses/gpl-2.0.html
*** Settings ***
Documentation	NVDA reaches the new window when its focus events are dropped during a switch (#20822)
Force Tags	NVDA	smoke test	droppedFocus

# for start & quit in Test Setup and Test Test Teardown
Library	NvdaLib.py
Library	WindowsLib.py
# for test cases
Library	droppedFocusTests.py
Library	ScreenCapLibrary

Test Setup	default setup
Test Teardown	default teardown

*** Keywords ***
default teardown
	logForegroundWindowTitle
	${screenshotName}=	create_preserved_test_output_filename	failedTest.png
	Run Keyword If Test Failed	Take Screenshot	${screenShotName}
	dump_speech_to_log
	close_test_windows
	quit NVDA

default setup
	logForegroundWindowTitle
	start NVDA	standard-dontShowWelcomeDialog.ini
	logForegroundWindowTitle
	enable_verbose_debug_logging_if_requested

*** Test Cases ***
switchWithDroppedFocusEvents
	[Documentation]	Switch between two Notepad windows while NVDA drops their focus events, and expect each window to be announced.
	test_switchWithDroppedFocusEvents
