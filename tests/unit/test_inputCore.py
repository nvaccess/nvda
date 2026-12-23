# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2023-2026 NV Access Limited, Babbage B.V., Leonard de Ruijter, Cary-rowen
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the inputCore module."""

import os
import unittest
from unittest.mock import MagicMock, call, patch

import addonHandler
import globalCommands
import inputCore
import keyboardHandler
from gui import blockAction

from .extensionPointTestHelpers import deciderTester


class TestInputHelpAddonName(unittest.TestCase):
	def setUp(self) -> None:
		self.manager = inputCore.InputManager()
		self.gesture = keyboardHandler.KeyboardInputGesture.fromName("NVDA+c")
		self.gesture.script = self.script_test
		addonPath = os.path.dirname(os.path.abspath(__file__))
		self.enterContext(
			patch("addonHandler._getDefaultAddonPaths", return_value=[os.path.dirname(addonPath)]),
		)
		addons = {addonPath: MagicMock(manifest={"summary": "Test add-on"})}
		self.enterContext(patch.dict(addonHandler._availableAddons, addons))
		self.speakMessage = self.enterContext(patch("speech.speakMessage"))
		self.enterContext(patch("speech.speakText"))
		self.brailleMessage = self.enterContext(patch("braille.handler.message"))

	@blockAction.when(blockAction.Context.SECURE_MODE)
	def script_test(self, gesture: inputCore.InputGesture) -> None:
		"""Copies text."""
		self.fail("Input help must not execute the command")

	def test_wrappedAddonCommandReportedAfterDescription(self) -> None:
		self.manager._handleInputHelp(self.gesture)
		self.assertEqual(self.speakMessage.call_args_list, [call("Copies text."), call("From Test add-on")])
		self.brailleMessage.assert_called_once_with(
			f"{self.gesture.displayName}\t\tCopies text.\t\tFrom Test add-on",
		)

	def test_inheritedCoreCommandHasNoAddonName(self) -> None:
		class Plugin(globalCommands.GlobalCommands):
			pass

		self.gesture.script = Plugin().script_reportClipboardText
		self.manager._handleInputHelp(self.gesture)
		self.speakMessage.assert_called_once_with(self.gesture.script.__doc__)
		self.brailleMessage.assert_called_once_with(
			f"{self.gesture.displayName}\t\t{self.gesture.script.__doc__}",
		)


class TestInputManagerExtensionPoints(unittest.TestCase):
	"""A test for the extension points on the input manager."""

	def setUp(self) -> None:
		inputCore.initialize()

	def tearDown(self) -> None:
		inputCore.terminate()

	def test_decide_executeGesture(self):
		gesture = keyboardHandler.KeyboardInputGesture.fromName("NVDA+T")
		with deciderTester(
			self,
			inputCore.decide_executeGesture,
			expectedDecision=False,
			gesture=gesture,
		):
			inputCore.manager.executeGesture(gesture)


class TestGlobalGestureMap(unittest.TestCase):
	"""Test to ensure that importing an exported global gesture map results in the same map.
	The gesture map for the Hims braille display driver is used for reference."""

	def test_exportAndUpdateAreEqual(self):
		from brailleDisplayDrivers.hims import BrailleDisplayDriver as HimsDriver

		exported = HimsDriver.gestureMap.export()
		newMap = inputCore.GlobalGestureMap(exported)
		self.assertEqual(HimsDriver.gestureMap, newMap)
		self.assertDictEqual(HimsDriver.gestureMap._map, newMap._map)
