# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2023-2026 NV Access Limited, Łukasz Golonka, Cyrille Bougot
# This file may be used under the terms of the GNU General Public License, version 2 or later.
# For more details see: https://www.gnu.org/licenses/gpl-2.0.html

"""Set of unit tests veryfying behavior of scripts defined in ``globalCommands``."""

import unittest  # noqa: I001
from unittest.mock import call, patch

import config
import globalCommands
import inputCore
import speech
from characterProcessing import SymbolLevel
from speech.commands import EndUtteranceCommand
from speech.history import SpeechHistoryBuffer
from speech.priorities import Spri
import textInfos

from .textProvider import BasicTextProvider


class _FakeInputGesture(inputCore.InputGesture):
	"""An input gesture which does nothing, but can be passed to scripts."""

	def _get_identifiers(self) -> list[str] | tuple[str, ...]:
		"""Implemented just to satisfy base class requirements, where this is defined as abstract."""
		raise RuntimeError("Should not be required in tests.")


class _ReviewCopyTextProvider(BasicTextProvider):
	def __init__(
		self,
		identity: str,
		text: str = "",
		selection: tuple[int, int] = (0, 0),
	) -> None:
		self._identity = identity
		super().__init__(text=text, selection=selection)

	def _isEqual(self, other: object) -> bool:
		return isinstance(other, _ReviewCopyTextProvider) and self._identity == other._identity


class SpeechHistoryAndLastSpokenInformation(unittest.TestCase):
	"""Tests commands which use speech history and the last spoken information."""

	def setUp(self) -> None:
		self.buffer = SpeechHistoryBuffer()
		self.bufferPatcher = patch.object(
			globalCommands.speech.history,
			"speechHistoryBuffer",
			self.buffer,
		)
		self.bufferPatcher.start()
		config.conf["speechHistory"]["enabled"] = True

	def tearDown(self) -> None:
		self.bufferPatcher.stop()
		config.conf.reset()

	def test_copyLastSpokenInformation_withoutLastSpeech(self) -> None:
		with (
			patch.object(globalCommands.ui, "message") as message,
			patch.object(globalCommands.api, "copyToClip") as copyToClip,
		):
			globalCommands.commands.script_copyLastSpokenInformation(_FakeInputGesture())

		message.assert_called_once_with("Nothing to copy")
		copyToClip.assert_not_called()

	def test_copyLastSpokenInformation(self) -> None:
		self.buffer.addSequence(["first", EndUtteranceCommand(), "second"], None, Spri.NORMAL)
		with patch.object(globalCommands.api, "copyToClip") as copyToClip:
			globalCommands.commands.script_copyLastSpokenInformation(_FakeInputGesture())

		copyToClip.assert_called_once_with("first  second", notify=True)

	def test_repeatLastSpokenInformation_withoutLastSpeech(self) -> None:
		with (
			patch.object(globalCommands.ui, "message") as message,
			patch.object(globalCommands.speech, "speak") as speak,
		):
			globalCommands.commands.script_repeatLastSpokenInformation(_FakeInputGesture())

		message.assert_called_once_with("Nothing to repeat")
		speak.assert_not_called()

	def test_repeatLastSpokenInformation_singlePress(self) -> None:
		self.buffer.addSequence(["Hello", "world"], SymbolLevel.SOME, Spri.NORMAL)
		with (
			patch.object(globalCommands, "getLastScriptRepeatCount", return_value=0),
			patch.object(globalCommands.speech, "speak") as speak,
			patch.object(globalCommands.braille.handler, "message") as brailleMessage,
		):
			globalCommands.commands.script_repeatLastSpokenInformation(_FakeInputGesture())

		speak.assert_called_once_with(["Hello", "world"], symbolLevel=SymbolLevel.SOME)
		brailleMessage.assert_called_once_with("Hello  world")

	def test_repeatLastSpokenInformation_doublePress_historyEnabled(self) -> None:
		self.buffer.addSequence(["First <tag>"], None, Spri.NORMAL)
		self.buffer.addSequence(["Second"], None, Spri.NORMAL)
		with (
			patch.object(globalCommands, "getLastScriptRepeatCount", return_value=1),
			patch.object(globalCommands.ui, "browseableMessage") as browseableMessage,
		):
			globalCommands.commands.script_repeatLastSpokenInformation(_FakeInputGesture())

		browseableMessage.assert_called_once_with(
			"Second",
			"Currently reviewed item",
			copyButton=True,
			closeButton=True,
		)

	def test_repeatLastSpokenInformation_doublePress_historyDisabled(self) -> None:
		config.conf["speechHistory"]["enabled"] = False
		self.buffer.addSequence(["First"], None, Spri.NORMAL)
		self.buffer.addSequence(["Second"], None, Spri.NORMAL)
		with (
			patch.object(globalCommands, "getLastScriptRepeatCount", return_value=1),
			patch.object(globalCommands.ui, "browseableMessage") as browseableMessage,
		):
			globalCommands.commands.script_repeatLastSpokenInformation(_FakeInputGesture())

		browseableMessage.assert_called_once_with(
			"Second",
			"Last spoken information",
			copyButton=True,
			closeButton=True,
		)

	def test_reviewNavigation_historyDisabled(self) -> None:
		config.conf["speechHistory"]["enabled"] = False
		with patch.object(globalCommands.ui, "message") as message:
			globalCommands.commands.script_reviewPreviousItemInSpeechHistory(_FakeInputGesture())
			globalCommands.commands.script_reviewNextItemInSpeechHistory(_FakeInputGesture())

		expectedMsg = "Speech history is disabled. To use it, enable it in the Privacy and Security category of NVDA Settings."
		message.assert_has_calls([call(expectedMsg), call(expectedMsg)])
		self.assertEqual(message.call_count, 2)

	def test_reviewNavigation_previousAndNext(self) -> None:
		self.buffer.addSequence(["First"], None, Spri.NORMAL)
		self.buffer.addSequence(["Second"], None, Spri.NORMAL)
		with (
			patch.object(globalCommands.ui, "message") as message,
			patch.object(globalCommands.speech, "speak") as speak,
			patch.object(globalCommands.braille.handler, "message") as brailleMessage,
		):
			# Move to previous ("First")
			globalCommands.commands.script_reviewPreviousItemInSpeechHistory(_FakeInputGesture())
			speak.assert_called_with(["First"], symbolLevel=None)
			brailleMessage.assert_called_with("First")

			# At start of history -> error message
			globalCommands.commands.script_reviewPreviousItemInSpeechHistory(_FakeInputGesture())
			message.assert_called_with("No previous item")

			# Move to next ("Second")
			globalCommands.commands.script_reviewNextItemInSpeechHistory(_FakeInputGesture())
			speak.assert_called_with(["Second"], symbolLevel=None)
			brailleMessage.assert_called_with("Second")

			# At end of history -> error message
			globalCommands.commands.script_reviewNextItemInSpeechHistory(_FakeInputGesture())
			message.assert_called_with("No next item")


class ReviewCopyMarker(unittest.TestCase):
	"""Tests review cursor select-then-copy marker handling."""

	def setUp(self) -> None:
		self.commands = globalCommands.GlobalCommands()
		self.gesture = _FakeInputGesture()

	def test_startMarkerSurvivesEquivalentReviewObjectChange(self) -> None:
		startObj = _ReviewCopyTextProvider(identity="doc", text="hello world", selection=(0, 0))
		endObj = _ReviewCopyTextProvider(identity="doc", text="hello world", selection=(5, 5))
		startPosition = startObj.makeTextInfo(textInfos.POSITION_CARET)
		endPosition = endObj.makeTextInfo(textInfos.POSITION_CARET)

		with (
			patch.object(globalCommands.api, "getReviewPosition", side_effect=[startPosition, endPosition]),
			patch.object(globalCommands.ui, "message"),
		):
			self.commands.script_review_markStartForCopy(self.gesture)
			with patch.object(globalCommands, "getLastScriptRepeatCount", return_value=0):
				self.commands.script_review_copy(self.gesture)

		self.assertEqual(startObj.selectionOffsets, (0, 6))

	def test_moveToStartMarkerSurvivesEquivalentReviewObjectChange(self) -> None:
		startObj = _ReviewCopyTextProvider(identity="doc", text="hello world", selection=(0, 0))
		endObj = _ReviewCopyTextProvider(identity="doc", text="hello world", selection=(5, 5))
		startPosition = startObj.makeTextInfo(textInfos.POSITION_CARET)
		endPosition = endObj.makeTextInfo(textInfos.POSITION_CARET)

		with (
			patch.object(globalCommands.api, "getReviewPosition", side_effect=[startPosition, endPosition]),
			patch.object(globalCommands.api, "setReviewPosition", return_value=True) as setReviewPosition,
			patch.object(globalCommands.speech, "speakTextInfo"),
			patch.object(globalCommands.ui, "message"),
			patch.object(globalCommands.ui, "reviewMessage") as reviewMessage,
		):
			self.commands.script_review_markStartForCopy(self.gesture)
			self.commands.script_review_moveToStartMarkedForCopy(self.gesture)

		setReviewPosition.assert_called_once()
		reviewMessage.assert_not_called()

	def test_startMarkerIsNotUsedForDifferentReviewObject(self) -> None:
		startObj = _ReviewCopyTextProvider(identity="sourceDoc", text="hello world", selection=(0, 0))
		endObj = _ReviewCopyTextProvider(identity="otherDoc", text="hello world", selection=(5, 5))
		startPosition = startObj.makeTextInfo(textInfos.POSITION_CARET)
		endPosition = endObj.makeTextInfo(textInfos.POSITION_CARET)

		with (
			patch.object(globalCommands.api, "getReviewPosition", side_effect=[startPosition, endPosition]),
			patch.object(globalCommands.ui, "message") as message,
		):
			self.commands.script_review_markStartForCopy(self.gesture)
			with patch.object(globalCommands, "getLastScriptRepeatCount", return_value=0):
				self.commands.script_review_copy(self.gesture)

		self.assertEqual(startObj.selectionOffsets, (0, 0))
		message.assert_called_with("No start marker set")

	def test_moveToStartMarkerIsNotUsedForDifferentReviewObject(self) -> None:
		startObj = _ReviewCopyTextProvider(identity="sourceDoc", text="hello world", selection=(0, 0))
		endObj = _ReviewCopyTextProvider(identity="otherDoc", text="hello world", selection=(5, 5))
		startPosition = startObj.makeTextInfo(textInfos.POSITION_CARET)
		endPosition = endObj.makeTextInfo(textInfos.POSITION_CARET)

		with (
			patch.object(globalCommands.api, "getReviewPosition", side_effect=[startPosition, endPosition]),
			patch.object(globalCommands.api, "setReviewPosition") as setReviewPosition,
			patch.object(globalCommands.ui, "message"),
			patch.object(globalCommands.ui, "reviewMessage") as reviewMessage,
		):
			self.commands.script_review_markStartForCopy(self.gesture)
			self.commands.script_review_moveToStartMarkedForCopy(self.gesture)

		setReviewPosition.assert_not_called()
		reviewMessage.assert_called_with("No start marker set")


class SpeechModeSwitching(unittest.TestCase):
	"""Verifies that switching between speech modes with `NVDA+s` works.

	Ideally we will also ensure that name of the new speech mode is presented to the user,
	but we don't yet track calls to ``speech.speak``, so can't make any assertions on what has been spoken.
	"""

	@staticmethod
	def _getCurrSpeechMode() -> speech.SpeechMode:
		"""A convenience helper which retrieves currently set speech mode."""
		return speech.getState().speechMode

	@staticmethod
	def _setDisabledSpeechModes(modesToExclude: tuple[speech.SpeechMode, ...]) -> None:
		"""Disables given modes in the config."""
		disabledModes: list[int] = []
		for modeIndex, mode in enumerate(speech.SpeechMode):
			if mode in modesToExclude:
				disabledModes.append(modeIndex)
		if len(disabledModes) > len(speech.SpeechMode) - 2:
			raise RuntimeError("At least two modes have to be enabled.")
		config.conf["speech"]["excludedSpeechModes"] = disabledModes

	def setUp(self) -> None:
		self._origSpeechMode = speech.getState().speechMode
		self._defaultDisabledSpeechModes = config.conf["speech"]["excludedSpeechModes"]
		# The new speech mode is shown in Braille, but displaying messages requires WX to be initialized.
		# Just disable showing messages for these tests.
		self._oldShowBraileMessagesVal = config.conf["braille"]["showMessages"]
		config.conf["braille"]["showMessages"] = 0  # Disabled

	def tearDown(self) -> None:
		config.conf["speech"]["excludedSpeechModes"] = self._defaultDisabledSpeechModes
		speech.setSpeechMode(self._origSpeechMode)
		config.conf["braille"]["showMessages"] = self._oldShowBraileMessagesVal

	@staticmethod
	def _executeSpeechModeCycleScript():
		globalCommands.commands.script_speechMode(_FakeInputGesture())

	def test_cyclesThroughAllModesByDefault(self):
		"""By default keyboard command should switch between all available speech modes."""
		seenModes = set()
		for __ in range(len(speech.SpeechMode)):
			self._executeSpeechModeCycleScript()
			seenModes.add(self._getCurrSpeechMode())
		self.assertEqual(seenModes, set(speech.SpeechMode))
		# Just to make sure, verify that we returned to the mode set initially.
		self.assertEqual(self._getCurrSpeechMode(), self._origSpeechMode)

	def test_nextModeIsUsed(self):
		"""Next speech mode is picked when the currently selected is not the last one."""
		# Verify that expected mode is set initially.
		self.assertEqual(self._getCurrSpeechMode(), speech.SpeechMode.talk)
		self._executeSpeechModeCycleScript()
		self.assertEqual(self._getCurrSpeechMode(), speech.SpeechMode.onDemand)

	def test_cyclingWrapsNoMoreModes(self):
		"""When the selected speech mode is last on the list, the next press should switch to a first one."""
		speech.setSpeechMode(speech.SpeechMode.onDemand)
		self._executeSpeechModeCycleScript()
		self.assertEqual(self._getCurrSpeechMode(), speech.SpeechMode.off)

	def test_nextModePickedWhenEnabled(self):
		"""When the next mode in the list is enabled, pressing the command once should switch to it."""
		self._setDisabledSpeechModes((speech.SpeechMode.off, speech.SpeechMode.beeps))
		self._executeSpeechModeCycleScript()
		self.assertEqual(self._getCurrSpeechMode(), speech.SpeechMode.onDemand)

	def test_nextModeDisabledMoreModesInTheList(self):
		"""Next mode is disabled, yet there are more modes in the list, so no need to wrap to the first one."""
		self._setDisabledSpeechModes((speech.SpeechMode.beeps,))
		speech.setSpeechMode(speech.SpeechMode.off)
		self._executeSpeechModeCycleScript()
		self.assertEqual(self._getCurrSpeechMode(), speech.SpeechMode.talk)

	def test_nextModeDisabledNoMoreModes(self):
		"""When the next mode is disabled, switching wraps to the first mode."""
		self._setDisabledSpeechModes((speech.SpeechMode.onDemand,))
		self._executeSpeechModeCycleScript()
		self.assertEqual(self._getCurrSpeechMode(), speech.SpeechMode.off)

	def test_nextModesDisabledFirstEnabledNotAtTheBeginning(self):
		"""Script has to wrap, mode at the beginning of the list is disabled, first enabled one is picked."""
		self._setDisabledSpeechModes((speech.SpeechMode.off, speech.SpeechMode.onDemand))
		self._executeSpeechModeCycleScript()
		self.assertEqual(self._getCurrSpeechMode(), speech.SpeechMode.beeps)

	def test_onlyEnabledModesAvailableForSwitching(self):
		"""Execute script multiple times and make sure we never switched to one of the disabled modes."""
		self._setDisabledSpeechModes((speech.SpeechMode.off, speech.SpeechMode.onDemand))
		seenModes = set()
		for __ in range(30):  # Chosen arbitrarily, so that script wraps multiple times.
			self._executeSpeechModeCycleScript()
			seenModes.add(self._getCurrSpeechMode())
		self.assertEqual(seenModes, {speech.SpeechMode.talk, speech.SpeechMode.beeps})
