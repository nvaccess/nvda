# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Leonard de Ruijter
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the keyboardHandler module."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import keyboardHandler
import vkCodes
import winUser
from keyboardHandler import KeyboardInputGesture, getNVDAModifierKeys


class TestFromName(unittest.TestCase):
	"""Tests for KeyboardInputGesture.fromName."""

	def test_mainKeyLast(self):
		gesture = KeyboardInputGesture.fromName("control+alt+upArrow")
		vk, ext = vkCodes.byName["uparrow"]
		self.assertEqual(gesture.vkCode, vk)
		self.assertEqual(gesture.isExtended, ext)
		self.assertEqual(
			gesture.modifiers,
			{(winUser.VK_CONTROL, False), (winUser.VK_MENU, False)},
		)

	def test_mainKeyNotLast(self):
		gesture = KeyboardInputGesture.fromName("alt+b+control")
		self.assertEqual(gesture.vkCode, ord("B"))
		self.assertEqual(
			gesture.modifiers,
			{(winUser.VK_CONTROL, False), (winUser.VK_MENU, False)},
		)

	def test_mainKeyFirst(self):
		gesture = KeyboardInputGesture.fromName("upArrow+control+alt")
		vk, ext = vkCodes.byName["uparrow"]
		self.assertEqual(gesture.vkCode, vk)
		self.assertEqual(gesture.isExtended, ext)
		self.assertEqual(
			gesture.modifiers,
			{(winUser.VK_CONTROL, False), (winUser.VK_MENU, False)},
		)

	def test_sameGestureRegardlessOfOrder(self):
		self.assertEqual(
			KeyboardInputGesture.fromName("alt+control+b").normalizedIdentifiers,
			KeyboardInputGesture.fromName("alt+b+control").normalizedIdentifiers,
		)

	def test_modifiersOnly(self):
		gesture = KeyboardInputGesture.fromName("control+alt")
		self.assertEqual(gesture.vkCode, winUser.VK_MENU)
		self.assertEqual(gesture.modifiers, {(winUser.VK_CONTROL, False)})

	def test_singleModifier(self):
		gesture = KeyboardInputGesture.fromName("alt")
		self.assertEqual(gesture.vkCode, winUser.VK_MENU)
		self.assertEqual(gesture.modifiers, set())

	def test_nvdaModifierWithMainKey(self):
		gesture = KeyboardInputGesture.fromName("NVDA+b")
		self.assertEqual(gesture.vkCode, ord("B"))
		self.assertIn(getNVDAModifierKeys()[0], gesture.modifiers)

	def test_multipleMainKeys(self):
		with self.assertRaises(ValueError):
			KeyboardInputGesture.fromName("control+b+c")

	def test_duplicateMainKey(self):
		with self.assertRaises(ValueError):
			KeyboardInputGesture.fromName("control+b+b")

	def test_unknownKeyName(self):
		with self.assertRaises(ValueError):
			KeyboardInputGesture.fromName("control+bogus")

	def test_emptyName(self):
		with self.assertRaises(ValueError):
			KeyboardInputGesture.fromName("")


class TestKeyDownEvent(unittest.TestCase):
	def setUp(self):
		self.gesture = Mock(
			isNVDAModifierKey=False,
			isModifier=False,
			speechEffectWhenExecuted=None,
			SPEECHEFFECT_PAUSE="pause",
			SPEECHEFFECT_RESUME="resume",
		)
		self.decide = self.enterContext(
			patch.object(
				keyboardHandler.inputCore.decide_handleRawKey,
				"decide",
				return_value=True,
			),
		)
		self.executeGesture = Mock()
		self.enterContext(
			patch.object(
				keyboardHandler.inputCore,
				"manager",
				SimpleNamespace(executeGesture=self.executeGesture),
			),
		)
		self.queueTypedCharacter = self.enterContext(
			patch.object(keyboardHandler, "_queueTypedCharacter"),
		)
		self.enterContext(
			patch.object(keyboardHandler, "KeyboardInputGesture", return_value=self.gesture),
		)
		self.enterContext(
			patch.object(
				keyboardHandler.winUser,
				"getSystemStickyKeys",
				return_value=SimpleNamespace(dwFlags=0),
			),
		)
		self.enterContext(
			patch.multiple(
				keyboardHandler,
				_watchdogObserver=SimpleNamespace(isAttemptingRecovery=False),
				ignoreInjected=False,
				_lastInjectedKeyUp=None,
				passKeyThroughCount=-1,
				lastPassThroughKeyDown=None,
				lastNVDAModifier=None,
				lastNVDAModifierReleaseTime=None,
				bypassNVDAModifier=False,
				currentModifiers=set(),
				keyCounter=0,
				stickyNVDAModifier=None,
				stickyNVDAModifierLocked=False,
				trappedKeys=set(),
			),
		)

	def test_decisionCanBlockEvent(self):
		self.decide.return_value = False

		self.assertFalse(keyboardHandler.internal_keyDownEvent(ord("A"), 1, False, False))

		self.executeGesture.assert_not_called()
		self.queueTypedCharacter.assert_not_called()

	def test_executedGestureIsTrapped(self):
		keyCode = (ord("A"), False)

		self.assertFalse(keyboardHandler.internal_keyDownEvent(keyCode[0], 1, keyCode[1], False))

		self.executeGesture.assert_called_once_with(self.gesture)
		self.assertIn(keyCode, keyboardHandler.trappedKeys)
		self.queueTypedCharacter.assert_called_once_with(ord("A"), 1, False, True)

	def test_unhandledGesturePassesThrough(self):
		self.executeGesture.side_effect = keyboardHandler.inputCore.NoInputGestureAction()

		self.assertTrue(keyboardHandler.internal_keyDownEvent(ord("A"), 1, False, False))

		self.assertNotIn((ord("A"), False), keyboardHandler.trappedKeys)
		self.queueTypedCharacter.assert_called_once_with(ord("A"), 1, False, False)

	def test_unhandledNVDAModifierIsTrapped(self):
		self.gesture.isNVDAModifierKey = True
		self.gesture.isModifier = True
		self.executeGesture.side_effect = keyboardHandler.inputCore.NoInputGestureAction()
		keyCode = (ord("A"), False)

		self.assertFalse(keyboardHandler.internal_keyDownEvent(keyCode[0], 1, keyCode[1], False))

		self.assertIn(keyCode, keyboardHandler.trappedKeys)

	def test_injectedEventCanBeIgnored(self):
		with patch.object(
			keyboardHandler.config,
			"conf",
			{"keyboard": {"handleInjectedKeys": False}},
		):
			self.assertTrue(keyboardHandler.internal_keyDownEvent(ord("A"), 1, False, True))

		self.executeGesture.assert_not_called()
		self.queueTypedCharacter.assert_called_once_with(ord("A"), 1, False, False)

	def test_repeatedPassThroughKeyIsNotCountedTwice(self):
		keyboardHandler.passKeyThroughCount = 0
		keyCode = (ord("A"), False)

		self.assertTrue(keyboardHandler.internal_keyDownEvent(keyCode[0], 1, keyCode[1], False))
		self.assertTrue(keyboardHandler.internal_keyDownEvent(keyCode[0], 1, keyCode[1], False))

		self.assertEqual(keyboardHandler.passKeyThroughCount, 1)
		self.executeGesture.assert_not_called()

	def test_recoveryPassesThroughWithoutExecutingGesture(self):
		keyboardHandler._watchdogObserver.isAttemptingRecovery = True

		self.assertTrue(keyboardHandler.internal_keyDownEvent(ord("A"), 1, False, False))

		self.executeGesture.assert_not_called()
		self.queueTypedCharacter.assert_not_called()

	def test_processingExceptionPassesThroughAndLogs(self):
		self.executeGesture.side_effect = RuntimeError("test")
		with patch.object(keyboardHandler.log, "error") as logError:
			self.assertTrue(keyboardHandler.internal_keyDownEvent(ord("A"), 1, False, False))

		logError.assert_called_once()
		self.queueTypedCharacter.assert_called_once_with(ord("A"), 1, False, False)

	def test_stickyNVDAModifierLocksAndUnlocks(self):
		keyboardHandler.winUser.getSystemStickyKeys.return_value.dwFlags = (
			winUser.SKF_STICKYKEYSON | winUser.SKF_TRISTATE
		)
		self.gesture.isNVDAModifierKey = True
		self.gesture.isModifier = True
		keyCode = (ord("A"), False)

		self.assertFalse(keyboardHandler.internal_keyDownEvent(keyCode[0], 1, keyCode[1], False))
		self.assertEqual(keyboardHandler.stickyNVDAModifier, keyCode)
		self.assertFalse(keyboardHandler.stickyNVDAModifierLocked)

		self.assertFalse(keyboardHandler.internal_keyDownEvent(keyCode[0], 1, keyCode[1], False))
		self.assertTrue(keyboardHandler.stickyNVDAModifierLocked)

		self.assertFalse(keyboardHandler.internal_keyDownEvent(keyCode[0], 1, keyCode[1], False))
		self.assertIsNone(keyboardHandler.stickyNVDAModifier)
		self.assertFalse(keyboardHandler.stickyNVDAModifierLocked)
		self.executeGesture.assert_called_once_with(self.gesture)


class TestQueueTypedCharacter(unittest.TestCase):
	def test_characterIsQueued(self):
		focus = Mock(windowThreadID=42)

		def toUnicodeEx(*args):
			charBuffer = args[3]
			charBuffer[0] = "A"
			return 1

		with (
			patch.object(keyboardHandler.api, "getFocusObject", return_value=focus),
			patch.object(keyboardHandler, "shouldUseToUnicodeEx", return_value=True),
			patch.object(keyboardHandler, "isNVDAModifierKey", return_value=False),
			patch.object(keyboardHandler.user32, "GetKeyState", return_value=0),
			patch.object(keyboardHandler.user32, "GetKeyboardLayout", return_value=1),
			patch.object(keyboardHandler, "_toUnicodeEx", side_effect=toUnicodeEx) as translate,
			patch.object(keyboardHandler.eventHandler, "queueEvent") as queueEvent,
		):
			keyboardHandler._queueTypedCharacter(ord("A"), 1, False, False)

		translate.assert_called_once()
		queueEvent.assert_called_once_with("typedCharacter", focus, ch="A")

	def test_characterIsNotQueuedAfterExecutedGesture(self):
		focus = Mock(windowThreadID=42)
		with (
			patch.object(keyboardHandler.api, "getFocusObject", return_value=focus),
			patch.object(keyboardHandler, "shouldUseToUnicodeEx", return_value=True),
			patch.object(keyboardHandler, "_toUnicodeEx") as translate,
		):
			keyboardHandler._queueTypedCharacter(ord("A"), 1, False, True)

		translate.assert_not_called()
