# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Leonard de Ruijter
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the keyboardHandler module."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import inputCore
import keyboardHandler
import vkCodes
import winUser
from keyboardHandler import KeyboardInputGesture, getNVDAModifierKeys
from NVDAObjects.behaviors import EditableTextBase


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


class TestInsertOvertypeAnnouncement(unittest.TestCase):
	def setUp(self):
		self.focus = Mock(spec=EditableTextBase)
		self.gesture = Mock()

	def test_passesInsertAndSchedulesStateCheck(self):
		self.focus.isOvertypeMode = False
		with patch("NVDAObjects.behaviors.core.callLater") as callLater:
			EditableTextBase.script_reportOvertypeMode(self.focus, self.gesture)
		self.gesture.send.assert_called_once_with()
		callLater.assert_called_once_with(100, self.focus._reportOvertypeModeChange, False)

	def test_passesInsertWhenModeIsUnknown(self):
		self.focus.isOvertypeMode = None
		with patch("NVDAObjects.behaviors.core.callLater") as callLater:
			EditableTextBase.script_reportOvertypeMode(self.focus, self.gesture)
		self.gesture.send.assert_called_once_with()
		callLater.assert_not_called()

	def test_passesInsertEvenIfTheStateQueryFails(self):
		type(self.focus).isOvertypeMode = PropertyMock(side_effect=RuntimeError)
		with self.assertRaises(RuntimeError):
			EditableTextBase.script_reportOvertypeMode(self.focus, self.gesture)
		self.gesture.send.assert_called_once_with()

	def test_reportsOnlyKnownChangedState(self):
		for old, new, announcement in (
			(False, True, "overtype on"),
			(True, False, "overtype off"),
			(False, False, None),
			(True, True, None),
			(True, None, None),
		):
			with (
				self.subTest(old=old, new=new),
				patch("NVDAObjects.behaviors.api.getFocusObject", return_value=self.focus),
				patch("NVDAObjects.behaviors.ui.message") as message,
			):
				self.focus.isOvertypeMode = new
				EditableTextBase._reportOvertypeModeChange(self.focus, old)
				if announcement is None:
					message.assert_not_called()
				else:
					message.assert_called_once_with(announcement)

	def test_ignoresDelayedReportAfterFocusChanges(self):
		self.focus.isOvertypeMode = True
		with (
			patch("NVDAObjects.behaviors.api.getFocusObject", return_value=object()),
			patch("NVDAObjects.behaviors.ui.message") as message,
		):
			EditableTextBase._reportOvertypeModeChange(self.focus, False)
		message.assert_not_called()


class TestDoublePressPassThrough(unittest.TestCase):
	def test_passThroughSettingOnlyAffectsDoublePressOfNVDAModifier(self):
		key = (winUser.VK_INSERT, False)
		for enabled, isModifier, expectedPass in (
			(False, True, False),
			(True, True, True),
			(False, False, True),
		):
			with self.subTest(enabled=enabled, isModifier=isModifier):
				gesture = SimpleNamespace(isNVDAModifierKey=isModifier, isModifier=False)
				with (
					patch.multiple(
						keyboardHandler,
						lastNVDAModifier=key if isModifier else None,
						lastNVDAModifierReleaseTime=100,
						bypassNVDAModifier=False,
						passKeyThroughCount=-1,
						stickyNVDAModifier=None,
						keyCounter=0,
						currentModifiers=set(),
						trappedKeys=set(),
					),
					patch.object(keyboardHandler.time, "time", return_value=100.1),
					patch.object(keyboardHandler, "KeyboardInputGesture", return_value=gesture),
					patch.object(keyboardHandler, "shouldUseToUnicodeEx", return_value=False),
					patch.object(winUser, "getSystemStickyKeys", return_value=SimpleNamespace(dwFlags=0)),
					patch.object(
						keyboardHandler, "_watchdogObserver", SimpleNamespace(isAttemptingRecovery=False)
					),
					patch.object(inputCore.decide_handleRawKey, "decide", return_value=True),
					patch.object(
						inputCore.manager,
						"executeGesture",
						side_effect=inputCore.NoInputGestureAction,
					),
					patch.object(
						keyboardHandler.config,
						"conf",
						{
							"keyboard": {
								"passNVDAModifierThroughOnDoublePress": enabled,
								"multiPressTimeout": 500,
							},
						},
					),
				):
					passed = keyboardHandler.internal_keyDownEvent(key[0], 0x52, key[1], False)
					self.assertEqual(passed, expectedPass)
					self.assertEqual(gesture.isNVDAModifierKey, not expectedPass)
