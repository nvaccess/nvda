# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Leonard de Ruijter
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the keyboardHandler module."""

import ctypes
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, PropertyMock, patch

import inputCore
import keyboardHandler
import vkCodes
import winInputHook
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


class TestDiscardReleasedModifiers(unittest.TestCase):
	"""Tests that modifiers whose key up was never received stop being tracked (#21083)."""

	LEFT_CONTROL = (winUser.VK_LCONTROL, False)
	RIGHT_SHIFT = (winUser.VK_RSHIFT, False)
	NVDA_KEY = (winUser.VK_INSERT, True)

	def setUp(self) -> None:
		#: The virtual key codes Windows reports as being held down.
		self.keysDownInWindows: set[int] = set()
		self.manager = MagicMock(isInputHelpActive=False, lastModifierWasInSayAll=False)
		self.manager.executeGesture.side_effect = inputCore.NoInputGestureAction
		self.watchdogObserver = MagicMock(isAttemptingRecovery=False)
		for target, name, value in (
			(inputCore, "manager", self.manager),
			(keyboardHandler, "_watchdogObserver", self.watchdogObserver),
			(keyboardHandler, "passKeyThroughCount", -1),
			(keyboardHandler.api, "getFocusObject", MagicMock(return_value=None)),
			(keyboardHandler, "currentModifiers", set()),
			(keyboardHandler, "trappedKeys", set()),
			(keyboardHandler, "stickyNVDAModifier", None),
			(keyboardHandler, "stickyNVDAModifierLocked", False),
			(keyboardHandler, "lastNVDAModifier", None),
			(keyboardHandler, "lastNVDAModifierReleaseTime", None),
			(keyboardHandler, "bypassNVDAModifier", False),
			(keyboardHandler, "keyCounter", 0),
			(keyboardHandler, "ignoreInjected", False),
			(keyboardHandler.winUser, "getAsyncKeyState", self._getAsyncKeyState),
			# The result must not depend on whether Sticky Keys is enabled on the machine running the tests.
			(keyboardHandler.winUser, "getSystemStickyKeys", MagicMock(return_value=MagicMock(dwFlags=0))),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def _getAsyncKeyState(self, vkCode: int) -> int:
		# GetAsyncKeyState returns a SHORT, so its most significant bit makes the value negative.
		return -0x8000 if vkCode in self.keysDownInWindows else 0

	def test_releasedModifierDiscarded(self) -> None:
		# The low bit only means the key was pressed since an earlier query, not that it is still down.
		for state in (0, 1):
			with (
				self.subTest(state=state),
				patch.object(keyboardHandler.winUser, "getAsyncKeyState", return_value=state),
			):
				keyboardHandler.currentModifiers.add(self.LEFT_CONTROL)
				keyboardHandler._discardReleasedModifiers()
				self.assertEqual(keyboardHandler.currentModifiers, set())

	def test_heldModifierKept(self) -> None:
		keyboardHandler.currentModifiers.add(self.LEFT_CONTROL)
		self.keysDownInWindows.add(winUser.VK_LCONTROL)
		keyboardHandler._discardReleasedModifiers()
		self.assertEqual(keyboardHandler.currentModifiers, {self.LEFT_CONTROL})

	def test_onlyReleasedModifiersDiscarded(self) -> None:
		keyboardHandler.currentModifiers.update((self.LEFT_CONTROL, self.RIGHT_SHIFT))
		self.keysDownInWindows.add(winUser.VK_RSHIFT)
		keyboardHandler._discardReleasedModifiers()
		self.assertEqual(keyboardHandler.currentModifiers, {self.RIGHT_SHIFT})

	def test_trappedModifierKept(self) -> None:
		"""Windows never sees a key NVDA trapped, so it reporting the key as up means nothing."""
		keyboardHandler.currentModifiers.add(self.NVDA_KEY)
		keyboardHandler.trappedKeys.add(self.NVDA_KEY)
		keyboardHandler._discardReleasedModifiers()
		self.assertEqual(keyboardHandler.currentModifiers, {self.NVDA_KEY})

	def test_stickyNVDAModifierKept(self) -> None:
		"""A latched NVDA modifier is intentionally tracked after its key has been released."""
		keyboardHandler.currentModifiers.add(self.NVDA_KEY)
		keyboardHandler.stickyNVDAModifier = self.NVDA_KEY
		keyboardHandler._discardReleasedModifiers()
		self.assertEqual(keyboardHandler.currentModifiers, {self.NVDA_KEY})

	def test_sayAllStateClearedOnlyWhenLastModifierReleased(self) -> None:
		"""A missed release must not make the next navigation command resume say all."""
		for held in (False, True):
			with self.subTest(held=held):
				keyboardHandler.currentModifiers.add(self.LEFT_CONTROL)
				if held:
					self.keysDownInWindows.add(winUser.VK_LCONTROL)
				self.manager.lastModifierWasInSayAll = True
				keyboardHandler._discardReleasedModifiers()
				self.assertEqual(self.manager.lastModifierWasInSayAll, held)

	def test_releasedModifierDiscardedWhenKeyDownReceivedPromptly(self) -> None:
		keyboardHandler.currentModifiers.add(self.LEFT_CONTROL)
		with patch.object(keyboardHandler.winInputHook, "_getCurrentKeyEventDelay", return_value=0):
			keyboardHandler._discardReleasedModifiers()
		self.assertEqual(keyboardHandler.currentModifiers, set())

	def test_modifierKeptWhenKeyDownReceivedLate(self) -> None:
		"""Windows has moved on from a key down received late, so its current state proves nothing."""
		keyboardHandler.currentModifiers.add(self.LEFT_CONTROL)
		with patch.object(
			keyboardHandler.winInputHook,
			"_getCurrentKeyEventDelay",
			return_value=keyboardHandler._MAX_KEY_DOWN_DELAY_TO_CHECK_MODIFIERS_MS + 1,
		):
			keyboardHandler._discardReleasedModifiers()
		self.assertEqual(keyboardHandler.currentModifiers, {self.LEFT_CONTROL})

	def test_keyDownDoesNotUseModifierWhoseKeyUpWasMissed(self) -> None:
		"""A key pressed after a missed modifier release must not be treated as modified."""
		# Control goes down, but NVDA will ignore its injected release.
		keyboardHandler.internal_keyDownEvent(winUser.VK_LCONTROL, 0, False, False)
		self.keysDownInWindows.add(winUser.VK_LCONTROL)
		self.assertEqual(keyboardHandler.currentModifiers, {self.LEFT_CONTROL})
		# An injected release during send() is ignored by NVDA, but still reaches Windows.
		with patch.object(keyboardHandler, "ignoreInjected", True):
			self.assertTrue(keyboardHandler.internal_keyUpEvent(winUser.VK_LCONTROL, 0, False, True))
		self.keysDownInWindows.discard(winUser.VK_LCONTROL)
		self.assertEqual(keyboardHandler.currentModifiers, {self.LEFT_CONTROL})
		keyboardHandler.internal_keyDownEvent(ord("A"), 0, False, False)
		gesture = self.manager.executeGesture.call_args.args[0]
		self.assertEqual(gesture.vkCode, ord("A"))
		self.assertEqual(gesture.modifiers, set())
		self.assertEqual(keyboardHandler.currentModifiers, set())

	def test_modifierKeptIfStateQueryFinishesAfterHookTimeout(self) -> None:
		"""A stall during the Windows query must not strip Ctrl from a delayed Ctrl+C."""
		keyboardHandler.currentModifiers.add(self.LEFT_CONTROL)
		event = winInputHook.KBDLLHOOKSTRUCT(vkCode=ord("C"), time=1000)
		with (
			patch.object(winInputHook, "keyDownCallback", keyboardHandler.internal_keyDownEvent),
			patch.object(winInputHook.kernel32, "GetTickCount", return_value=1000) as tickCount,
			patch.object(winInputHook.user32, "CallNextHookEx", return_value=0),
			patch.object(keyboardHandler.winUser, "getAsyncKeyState") as getState,
		):

			def getStateAfterStall(vkCode: int) -> int:
				# Windows processed the later Ctrl release while the hook thread was stalled.
				tickCount.return_value = 3000
				return 0

			getState.side_effect = getStateAfterStall
			winInputHook.keyboardHook(winInputHook.HC_ACTION, 0, ctypes.addressof(event))
		self.assertEqual(self.manager.executeGesture.call_args.args[0].modifiers, {self.LEFT_CONTROL})
		self.assertEqual(keyboardHandler.currentModifiers, {self.LEFT_CONTROL})

	def test_lateKeyDownKeepsModifierUntilNextPromptKeyDown(self) -> None:
		"""A delayed Ctrl+C keeps Ctrl; the next timely key clears the missed release."""
		keyboardHandler.currentModifiers.add(self.LEFT_CONTROL)
		event = winInputHook.KBDLLHOOKSTRUCT(vkCode=ord("C"), time=1000)
		with (
			patch.object(winInputHook, "keyDownCallback", keyboardHandler.internal_keyDownEvent),
			patch.object(winInputHook.kernel32, "GetTickCount", return_value=3400),
			patch.object(winInputHook.user32, "CallNextHookEx", return_value=0),
		):
			winInputHook.keyboardHook(winInputHook.HC_ACTION, 0, ctypes.addressof(event))
			self.assertEqual(self.manager.executeGesture.call_args.args[0].modifiers, {self.LEFT_CONTROL})
			event.vkCode = ord("A")
			event.time = 3400
			winInputHook.keyboardHook(winInputHook.HC_ACTION, 0, ctypes.addressof(event))
			self.assertEqual(self.manager.executeGesture.call_args.args[0].modifiers, set())
		self.assertEqual(keyboardHandler.currentModifiers, set())

	def test_modifierStateAcrossWatchdogRecovery(self) -> None:
		"""Recovery preserves held modifiers and repairs missed releases without executing scripts."""
		for released, keyUpDelivered in ((False, False), (True, False), (True, True)):
			with self.subTest(released=released, keyUpDelivered=keyUpDelivered):
				keyboardHandler.currentModifiers.clear()
				self.keysDownInWindows.clear()
				keyboardHandler.internal_keyDownEvent(winUser.VK_LCONTROL, 0, False, False)
				self.keysDownInWindows.add(winUser.VK_LCONTROL)
				self.watchdogObserver.isAttemptingRecovery = True
				self.manager.executeGesture.reset_mock()
				if released:
					if keyUpDelivered:
						self.assertTrue(
							keyboardHandler.internal_keyUpEvent(winUser.VK_LCONTROL, 0, False, False),
						)
					self.keysDownInWindows.discard(winUser.VK_LCONTROL)
				self.assertTrue(keyboardHandler.internal_keyDownEvent(ord("B"), 0, False, False))
				self.manager.executeGesture.assert_not_called()
				self.watchdogObserver.isAttemptingRecovery = False
				keyboardHandler.internal_keyDownEvent(ord("A"), 0, False, False)
				expectedModifiers = set() if released else {self.LEFT_CONTROL}
				self.assertEqual(self.manager.executeGesture.call_args.args[0].modifiers, expectedModifiers)


class TestInsertOvertypeAnnouncement(unittest.TestCase):
	def setUp(self):
		self.focus = Mock(spec=EditableTextBase)
		self.focus._overtypeModeBeforeInsert = None
		self.focus._OVERTYPE_CHECK_INTERVAL_MS = EditableTextBase._OVERTYPE_CHECK_INTERVAL_MS
		self.focus._OVERTYPE_CHECK_TIMEOUT_SEC = EditableTextBase._OVERTYPE_CHECK_TIMEOUT_SEC
		self.focus._checkOvertypeModeChange.side_effect = lambda: EditableTextBase._checkOvertypeModeChange(
			self.focus,
		)
		self.gesture = Mock()
		self.now = 1.0
		self.timers = []
		self.getFocus = self.enterContext(
			patch("NVDAObjects.behaviors.api.getFocusObject", return_value=self.focus),
		)
		self.message = self.enterContext(patch("NVDAObjects.behaviors.ui.message"))
		self.enterContext(patch("NVDAObjects.behaviors.time.monotonic", side_effect=lambda: self.now))
		self.enterContext(patch("NVDAObjects.behaviors.core.callLater", side_effect=self._schedule))

	def _schedule(self, delay, callback):
		self.timers.append((self.now + delay / 1000, callback))

	def _advance(self, delay):
		target = self.now + delay / 1000
		for _ in range(20):
			if not self.timers or self.timers[0][0] > target:
				break
			self.assertEqual(len(self.timers), 1)
			self.now, callback = self.timers.pop()
			callback()
		else:
			self.fail("The check did not stop scheduling callbacks")
		self.now = target

	def _press(self):
		EditableTextBase.script_reportOvertypeMode(self.focus, self.gesture)

	def test_passesInsertWhenModeIsUnknown(self):
		self.focus.isOvertypeMode = None
		self._press()
		self.gesture.send.assert_called_once_with()
		self.assertFalse(self.timers)
		self.message.assert_not_called()

	def test_passesInsertEvenIfTheStateQueryFails(self):
		type(self.focus).isOvertypeMode = PropertyMock(side_effect=RuntimeError)
		with self.assertRaises(RuntimeError):
			self._press()
		self.gesture.send.assert_called_once_with()
		self.assertFalse(self.timers)

	def test_reportsBothKnownChanges(self):
		for old, new, announcement in ((False, True, "overtype on"), (True, False, "overtype off")):
			with self.subTest(old=old, new=new):
				self.message.reset_mock()
				self.focus.isOvertypeMode = old
				self._press()
				self.focus.isOvertypeMode = new
				self._advance(60)
				self.message.assert_called_once_with(announcement)
				self.assertFalse(self.timers)

	def test_reportsChangeWhenEditorProcessesInsertAfter100ms(self):
		self.focus.isOvertypeMode = False
		self._press()
		self._advance(150)
		self.message.assert_not_called()
		self.focus.isOvertypeMode = True
		self._advance(60)
		self.message.assert_called_once_with("overtype on")
		self.assertFalse(self.timers)

	def test_fastPressesOnlyScheduleOneCheck(self):
		self.focus.isOvertypeMode = False
		self._press()
		self._advance(40)
		self._press()
		self.assertEqual(len(self.timers), 1)
		self.assertEqual(self.gesture.send.call_count, 2)
		self._advance(30)
		self.focus.isOvertypeMode = True
		self.message.assert_not_called()
		self._advance(400)
		self.message.assert_called_once_with("overtype on")
		self.assertFalse(self.timers)

	def test_fastPressesThatReturnToOriginalModeDoNotAnnounce(self):
		self.focus.isOvertypeMode = False
		self._press()
		self._advance(40)
		self._press()
		self.focus.isOvertypeMode = True
		self._advance(30)
		self.focus.isOvertypeMode = False
		self._advance(400)
		self.message.assert_not_called()
		self.assertFalse(self.timers)

	def test_timesOutAndCanThenHandleAnotherPress(self):
		self.focus.isOvertypeMode = True
		self._press()
		self.focus.isOvertypeMode = None
		self._advance(350)
		self.message.assert_not_called()
		self.assertFalse(self.timers)
		self.assertIsNone(self.focus._overtypeModeBeforeInsert)
		self.focus.isOvertypeMode = True
		self._press()
		self.focus.isOvertypeMode = False
		self._advance(60)
		self.message.assert_called_once_with("overtype off")

	def test_stopsCheckingWhenFocusMoves(self):
		self.focus.isOvertypeMode = False
		self._press()
		self.getFocus.return_value = object()
		self.focus.isOvertypeMode = True
		self._advance(60)
		self.message.assert_not_called()
		self.assertFalse(self.timers)
		self.assertIsNone(self.focus._overtypeModeBeforeInsert)

	def test_doesNotQueryStaleFocusBeforeSending(self):
		self.getFocus.return_value = object()
		getMode = PropertyMock(side_effect=RuntimeError)
		type(self.focus).isOvertypeMode = getMode
		self._press()
		self.gesture.send.assert_called_once_with()
		getMode.assert_not_called()
		self.assertFalse(self.timers)

	def test_doesNotReportIfFocusMovesDuringQuery(self):
		self.focus.isOvertypeMode = False
		self._press()

		def getMode():
			self.getFocus.return_value = object()
			return True

		type(self.focus).isOvertypeMode = PropertyMock(side_effect=getMode)
		self._advance(60)
		self.message.assert_not_called()
		self.assertFalse(self.timers)

	def test_newPressDuringStateQueryDoesNotReportIntermediateMode(self):
		self.focus.isOvertypeMode = False
		self._press()

		def getMode():
			self._press()
			return True

		getModeMock = PropertyMock(side_effect=getMode)
		type(self.focus).isOvertypeMode = getModeMock
		self._advance(60)
		getModeMock.side_effect = None
		getModeMock.return_value = False
		self._advance(350)
		self.message.assert_not_called()
		self.assertFalse(self.timers)
		self.assertEqual(self.gesture.send.call_count, 2)

	def test_clearsPendingStateIfDelayedQueryFails(self):
		self.focus.isOvertypeMode = False
		self._press()
		type(self.focus).isOvertypeMode = PropertyMock(side_effect=RuntimeError)
		with self.assertRaises(RuntimeError):
			self._advance(60)
		self.assertIsNone(self.focus._overtypeModeBeforeInsert)
		self.message.assert_not_called()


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
