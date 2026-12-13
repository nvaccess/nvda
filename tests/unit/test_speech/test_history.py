# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Cyrille Bougot
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for speech history."""

import unittest
from unittest.mock import patch

import config
from characterProcessing import SymbolLevel
from speech.commands import BeepCommand, CallbackCommand, PitchCommand, _CancellableSpeechCommand
from speech.history import SpeechHistoryBuffer, SpeechHistoryItem
from speech.priorities import Spri
from speech.speech import CHUNK_SEPARATOR


class TestSpeechHistoryItem(unittest.TestCase):
	def test_validSpeechSequence(self):
		cb = CallbackCommand(lambda: None)
		cancellable = _CancellableSpeechCommand(lambda: False)
		pitch = PitchCommand(offset=10)
		seq = ["Hello", pitch, cb, "world", cancellable]

		item = SpeechHistoryItem(seq, SymbolLevel.SOME)

		self.assertEqual(item.seq, ["Hello", pitch, "world"])
		self.assertEqual(item.symbLevel, SymbolLevel.SOME)
		self.assertEqual(item.text, f"Hello{CHUNK_SEPARATOR}world")

	def test_sequenceWithoutStringsRaisesValueError(self):
		seq = [BeepCommand(440, 50), PitchCommand(offset=5)]
		with self.assertRaises(ValueError):
			SpeechHistoryItem(seq, None)

	def test_emptySequenceRaisesValueError(self):
		with self.assertRaises(ValueError):
			SpeechHistoryItem([], None)


class TestSpeechHistoryBuffer(unittest.TestCase):
	def setUp(self):
		self.buffer = SpeechHistoryBuffer()
		config.conf["coreSpeechHistory"]["enabled"] = True
		config.conf["coreSpeechHistory"]["maxSize"] = 3

	def tearDown(self):
		config.conf.reset()

	def test_initialState(self):
		self.assertEqual(self.buffer.items, ())
		with self.assertRaises(LookupError):
			self.buffer.currentReviewItem()
		with self.assertRaises(LookupError):
			self.buffer.reviewPrevious()
		with self.assertRaises(LookupError):
			self.buffer.reviewNext()

	def test_addSequenceAndReviewNavigation(self):
		self.buffer.addSequence(["First"], SymbolLevel.NONE, Spri.NORMAL)
		self.buffer.addSequence(["Second"], SymbolLevel.SOME, Spri.NORMAL)
		self.buffer.addSequence(["Third"], SymbolLevel.ALL, Spri.NORMAL)

		self.assertEqual([item.text for item in self.buffer.items], ["First", "Second", "Third"])
		self.assertEqual(self.buffer.currentReviewItem().text, "Third")

		# Navigate backwards
		self.assertEqual(self.buffer.reviewPrevious().text, "Second")
		self.assertEqual(self.buffer.currentReviewItem().text, "Second")
		self.assertEqual(self.buffer.reviewPrevious().text, "First")
		with self.assertRaises(LookupError):
			self.buffer.reviewPrevious()
		self.assertEqual(self.buffer.currentReviewItem().text, "First")

		# Navigate forwards
		self.assertEqual(self.buffer.reviewNext().text, "Second")
		self.assertEqual(self.buffer.reviewNext().text, "Third")
		with self.assertRaises(LookupError):
			self.buffer.reviewNext()
		self.assertEqual(self.buffer.currentReviewItem().text, "Third")

	def test_nonSpeechSequenceIsIgnored(self):
		self.buffer.addSequence(["Valid"], None, Spri.NORMAL)
		self.buffer.addSequence([BeepCommand(440, 50)], None, Spri.NORMAL)

		self.assertEqual(len(self.buffer.items), 1)
		self.assertEqual(self.buffer.currentReviewItem().text, "Valid")

	def test_newSpeechResetsReviewPositionToLatest(self):
		self.buffer.addSequence(["One"], None, Spri.NORMAL)
		self.buffer.addSequence(["Two"], None, Spri.NORMAL)
		self.buffer.reviewPrevious()
		self.assertEqual(self.buffer.currentReviewItem().text, "One")

		self.buffer.addSequence(["Three"], None, Spri.NORMAL)
		self.assertEqual(self.buffer.currentReviewItem().text, "Three")

	def test_maxSizeLimitWhenEnabled(self):
		config.conf["coreSpeechHistory"]["maxSize"] = 2
		self.buffer.addSequence(["One"], None, Spri.NORMAL)
		self.buffer.addSequence(["Two"], None, Spri.NORMAL)
		self.buffer.addSequence(["Three"], None, Spri.NORMAL)

		self.assertEqual([item.text for item in self.buffer.items], ["Two", "Three"])
		self.assertEqual(self.buffer.currentReviewItem().text, "Three")

	def test_disabledHistoryKeepsOnlyLastItem(self):
		config.conf["coreSpeechHistory"]["enabled"] = False
		self.buffer.addSequence(["One"], None, Spri.NORMAL)
		self.buffer.addSequence(["Two"], None, Spri.NORMAL)

		self.assertEqual([item.text for item in self.buffer.items], ["Two"])
		self.assertEqual(self.buffer.currentReviewItem().text, "Two")

	def test_trimAdjustsItemsAndReviewPosition(self):
		self.buffer.addSequence(["One"], None, Spri.NORMAL)
		self.buffer.addSequence(["Two"], None, Spri.NORMAL)
		self.buffer.addSequence(["Three"], None, Spri.NORMAL)

		# Move review cursor to the oldest item ("One", index 0)
		self.buffer.reviewPrevious()
		self.buffer.reviewPrevious()
		self.assertEqual(self.buffer.currentReviewItem().text, "One")

		# Trim to 2 items: "One" is dropped, cursor should clamp to new index 0 ("Two")
		self.buffer.trim(2)
		self.assertEqual([item.text for item in self.buffer.items], ["Two", "Three"])
		self.assertEqual(self.buffer.currentReviewItem().text, "Two")

		# Trim to 0 empties the buffer
		self.buffer.trim(0)
		self.assertEqual(self.buffer.items, ())
		with self.assertRaises(LookupError):
			self.buffer.currentReviewItem()

	def test_clear(self):
		self.buffer.addSequence(["One"], None, Spri.NORMAL)
		with patch("ui.message") as mockMessage:
			self.buffer.clear(reportConfirmation=False)
			mockMessage.assert_not_called()

		self.assertEqual(self.buffer.items, ())
		with self.assertRaises(LookupError):
			self.buffer.currentReviewItem()

		self.buffer.addSequence(["Two"], None, Spri.NORMAL)
		with patch("ui.message") as mockMessage:
			self.buffer.clear(reportConfirmation=True)
			mockMessage.assert_called_once()

		self.assertEqual(self.buffer.items, ())

	def test_ignoreSpeechContextManager(self):
		self.buffer.addSequence(["Before"], None, Spri.NORMAL)
		with self.buffer.ignoreSpeech():
			self.buffer.addSequence(["Ignored"], None, Spri.NORMAL)
		self.buffer.addSequence(["After"], None, Spri.NORMAL)

		self.assertEqual([item.text for item in self.buffer.items], ["Before", "After"])
		self.assertEqual(self.buffer.currentReviewItem().text, "After")

	def test_ignoreSpeechResetsOnException(self):
		with self.assertRaises(RuntimeError), self.buffer.ignoreSpeech():
			raise RuntimeError("Boom")

		self.buffer.addSequence(["Recorded"], None, Spri.NORMAL)
		self.assertEqual([item.text for item in self.buffer.items], ["Recorded"])
