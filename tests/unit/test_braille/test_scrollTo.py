# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for :meth:`braille.buffers.BrailleBuffer.scrollTo` with text wrap."""

import unittest

import braille
import braille.buffers
import braille.display
import braille.extensions
import braille.regions.base
import config
from config.featureFlag import FeatureFlag
from config.featureFlagEnums import BrailleTextWrapFlag


def _getDisplayDimensions(
	dimensions: braille.display.DisplayDimensions,
) -> braille.display.DisplayDimensions:
	"""Return a 1-row, 20-column braille display."""
	return braille.display.DisplayDimensions(
		numRows=1,
		numCols=20,
	)


def _setTextWrap(mode: BrailleTextWrapFlag) -> None:
	"""Write a `BrailleTextWrapFlag` value to config as a `FeatureFlag`."""
	behaviorOfDefault = (
		BrailleTextWrapFlag.AT_WORD_BOUNDARIES
		if mode != BrailleTextWrapFlag.AT_WORD_BOUNDARIES
		else BrailleTextWrapFlag.MARK_WORD_CUTS
	)
	config.conf["braille"]["textWrap"] = FeatureFlag(mode, behaviorOfDefault)


def _updateTextRegion(
	region: braille.regions.base.TextRegion,
	text: str,
	cursorPos: int | None = None,
) -> None:
	"""Update a TextRegion in place with 1:1 ASCII-to-cell mapping."""
	region.rawText = text
	region.brailleCells = [0 if ch == " " else ord(ch) for ch in text]
	region.rawToBraillePos = list(range(len(text)))
	region.brailleToRawPos = list(range(len(text)))
	region.brailleCursorPos = cursorPos


def _makeTextRegion(text: str, cursorPos: int | None = None) -> braille.regions.base.TextRegion:
	"""Create a TextRegion with 1:1 ASCII-to-cell mapping for buffer scrolling tests."""
	region = braille.regions.base.TextRegion(text)
	_updateTextRegion(region, text, cursorPos=cursorPos)
	return region


class TestScrollToWordWrap(unittest.TestCase):
	"""Tests for word wrap behavior when scrolling to the cursor."""

	def setUp(self) -> None:
		braille.extensions.filter_displayDimensions.register(_getDisplayDimensions)
		self._oldTextWrap = config.conf["braille"]["textWrap"]
		self._buffer = braille.buffers.BrailleBuffer(braille.handler)

	def tearDown(self) -> None:
		config.conf["braille"]["textWrap"] = self._oldTextWrap
		braille.extensions.filter_displayDimensions.unregister(_getDisplayDimensions)

	def _scrollAfterTyping(self, mode: BrailleTextWrapFlag) -> tuple[int, str]:
		"""Simulate typing the 20th character of 'little paths of tran' and then 'q'."""
		_setTextWrap(mode)
		# TextInfoRegion appends a trailing space so the cursor can sit at index 20.
		region = _makeTextRegion("little paths of tran ", cursorPos=20)
		self._buffer.regions = [region]
		self._buffer.update()
		self._buffer.windowStartPos = 0
		self._buffer.scrollTo(region, 20)
		startAfterN = self._buffer.windowStartPos

		self._buffer.saveWindow()
		_updateTextRegion(region, "little paths of tranq ", cursorPos=21)
		self._buffer.update()
		self._buffer.restoreWindow()
		self._buffer.scrollTo(region, 21)
		return startAfterN, self._buffer.windowRawText

	def test_atWordBoundaries_keepsWordWithCursorWhenReachingDisplayEdge(self):
		"""Typing the 20th cell moves the active word to the start of the window."""
		startAfterN, windowAfterQ = self._scrollAfterTyping(BrailleTextWrapFlag.AT_WORD_BOUNDARIES)
		self.assertEqual(startAfterN, 16)
		self.assertEqual(windowAfterQ, "tranq ")

	def test_atWordOrSyllableBoundaries_keepsWordWithCursorWhenReachingDisplayEdge(self):
		"""Syllable-aware word wrap also moves the active word to the start of the window."""
		startAfterN, windowAfterQ = self._scrollAfterTyping(
			BrailleTextWrapFlag.AT_WORD_OR_SYLLABLE_BOUNDARIES,
		)
		self.assertEqual(startAfterN, 16)
		self.assertEqual(windowAfterQ, "tranq ")

	def test_noneAndMarkWordCuts_doNotWrapWordToNewWindow(self):
		"""Without word-boundary wrapping, reaching cell 20 advances to position 20."""
		for mode in (BrailleTextWrapFlag.NONE, BrailleTextWrapFlag.MARK_WORD_CUTS):
			startAfterN, windowAfterQ = self._scrollAfterTyping(mode)
			self.assertEqual(startAfterN, 20)
			self.assertEqual(windowAfterQ, "q ")

	def test_atWordBoundaries_singleLongWordFallsBackGracefully(self):
		"""A 20-cell word with no preceding space advances to position 20."""
		_setTextWrap(BrailleTextWrapFlag.AT_WORD_BOUNDARIES)
		region = _makeTextRegion("abcdefghijklmnopqrst ", cursorPos=20)
		self._buffer.regions = [region]
		self._buffer.update()
		self._buffer.windowStartPos = 0
		self._buffer.scrollTo(region, 20)
		self.assertEqual(self._buffer.windowStartPos, 20)

	def test_atWordBoundaries_jumpMultipleWindowsKeepsFinalWord(self):
		"""Scrolling across multiple windows to the end of a word at cell 40 keeps that word."""
		_setTextWrap(BrailleTextWrapFlag.AT_WORD_BOUNDARIES)
		# 0..19: "aaaa bbbb cccc dddd " (space at 19), 20..39: "eeee ffff gggg hhhh" ->
		# use 5-char final word at 35..39 ("hhhhh") and cursor space at 40.
		text = "aaaa bbbb cccc dddd eeee ffff gggg hhhhh "
		self.assertEqual(len(text), 41)
		region = _makeTextRegion(text, cursorPos=40)
		self._buffer.regions = [region]
		self._buffer.update()
		self._buffer.windowStartPos = 0
		self._buffer.scrollTo(region, 40)
		self.assertEqual(self._buffer.windowStartPos, 35)
		self.assertEqual(self._buffer.windowRawText, "hhhhh ")
