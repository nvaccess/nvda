# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for silencing the user-session NVDA instance on the secure desktop."""

import unittest
from unittest import mock

import braille
import eventHandler
import speech
import ui
from speech import speech as speechModule
from winAPI.secureDesktop import (
	_handleSecureDesktopChange,
	isUserSessionOnSecureDesktop,
	setUserSessionOnSecureDesktop,
)


class TestSecureDesktopSpeech(unittest.TestCase):
	def setUp(self):
		self._wasOnSecureDesktop = isUserSessionOnSecureDesktop()
		setUserSessionOnSecureDesktop(False)

	def tearDown(self):
		setUserSessionOnSecureDesktop(self._wasOnSecureDesktop)

	def test_flagStartsClearedForEachTest(self):
		self.assertFalse(isUserSessionOnSecureDesktop())

	def test_userSessionHandlerSilencesAfterSecureDesktopAnnouncement(self):
		spoken = []

		def recordMessage(text, speechPriority=None, brailleText=None):
			spoken.append(text)
			self.assertFalse(isUserSessionOnSecureDesktop())

		with (
			mock.patch("utils.security.isRunningOnSecureDesktop", return_value=False),
			mock.patch("ui.message", side_effect=recordMessage),
			mock.patch("speech.speech.cancelSpeech"),
			mock.patch("api.setFocusObject"),
			mock.patch("keyboardHandler.currentModifiers") as modifiers,
		):
			modifiers.clear = mock.Mock()
			_handleSecureDesktopChange()

		self.assertEqual(spoken, ["Secure Desktop"])
		self.assertTrue(isUserSessionOnSecureDesktop())

	def test_secureScreenHandlerDoesNotSilenceItself(self):
		with (
			mock.patch("utils.security.isRunningOnSecureDesktop", return_value=True),
			mock.patch("ui.message"),
			mock.patch("speech.speech.cancelSpeech"),
			mock.patch("api.setFocusObject"),
			mock.patch("keyboardHandler.currentModifiers") as modifiers,
		):
			modifiers.clear = mock.Mock()
			_handleSecureDesktopChange()

		self.assertFalse(isUserSessionOnSecureDesktop())

	def test_returningToUserDesktopAllowsSpeechAgain(self):
		from IAccessibleHandler import _handleUserDesktop

		setUserSessionOnSecureDesktop(True)
		focus = mock.Mock()
		desktop = mock.Mock()
		desktop.objectWithFocus.return_value = focus
		with (
			mock.patch("api.getDesktopObject", return_value=desktop),
			mock.patch("eventHandler.queueEvent") as queueEvent,
		):
			_handleUserDesktop()

		self.assertFalse(isUserSessionOnSecureDesktop())
		queueEvent.assert_called_once_with("gainFocus", focus)

	def test_eventsAreDroppedWhileUserSessionIsOnSecureDesktop(self):
		obj = mock.Mock()
		obj.sleepMode = False
		obj.focusRedirect = None
		setUserSessionOnSecureDesktop(True)
		with mock.patch("eventHandler._EventExecuter") as executer:
			eventHandler.executeEvent("alert", obj)
		executer.assert_not_called()

	def test_eventsRunAgainAfterLeavingSecureDesktop(self):
		obj = mock.Mock()
		obj.sleepMode = False
		obj.focusRedirect = None
		setUserSessionOnSecureDesktop(False)
		with mock.patch("eventHandler._EventExecuter") as executer:
			eventHandler.executeEvent("alert", obj)
		executer.assert_called_once()

	def test_queuedEventsAreDroppedWhileUserSessionIsOnSecureDesktop(self):
		obj = mock.Mock()
		setUserSessionOnSecureDesktop(True)
		with mock.patch("queueHandler.queueFunction") as queueFunction:
			eventHandler.queueEvent("alert", obj)
		queueFunction.assert_not_called()

	def test_speechIsDroppedWhileUserSessionIsOnSecureDesktop(self):
		setUserSessionOnSecureDesktop(True)
		with mock.patch.object(speechModule._manager, "speak") as managerSpeak:
			speechModule.speak(["notification"])
		managerSpeak.assert_not_called()

	def test_speechRunsAgainAfterLeavingSecureDesktop(self):
		setUserSessionOnSecureDesktop(False)
		with mock.patch.object(speechModule._manager, "speak") as managerSpeak:
			speechModule.speak(["notification"])
		managerSpeak.assert_called_once()

	def test_uiMessageIsDroppedWhileUserSessionIsOnSecureDesktop(self):
		setUserSessionOnSecureDesktop(True)
		with (
			mock.patch.object(speech, "speakMessage") as speakMessage,
			mock.patch.object(braille.handler, "message") as brailleMessage,
		):
			ui.message("battery low")
		speakMessage.assert_not_called()
		brailleMessage.assert_not_called()

	def test_uiMessageRunsAgainAfterLeavingSecureDesktop(self):
		setUserSessionOnSecureDesktop(False)
		with (
			mock.patch.object(speech, "speakMessage") as speakMessage,
			mock.patch.object(braille.handler, "message") as brailleMessage,
		):
			ui.message("battery low")
		speakMessage.assert_called_once()
		brailleMessage.assert_called_once()
