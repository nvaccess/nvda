# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, daarshnicsanjeev
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for TextInfoRegion update handling."""

import unittest
from unittest.mock import MagicMock, patch

import textInfos
from braille.regions.textInfo import TextInfoRegion

from ..textProvider import BasicTextProvider


class TestTextInfoRegionUpdate(unittest.TestCase):
	"""Tests for TextInfoRegion.update resilience when POSITION_FIRST fails."""

	def test_updateContinuesWhenPositionFirstFails(self):
		"""Braille region update must log an error and continue if makeTextInfo(POSITION_FIRST) fails."""
		provider = BasicTextProvider(text="hello world")
		origMakeTextInfo = provider.makeTextInfo

		def failingMakeTextInfo(position):
			if position == textInfos.POSITION_FIRST:
				raise LookupError("Could not find a focusable content descendant")
			return origMakeTextInfo(position)

		provider.makeTextInfo = failingMakeTextInfo
		region = TextInfoRegion(provider)
		with (
			patch("braille.regions.textInfo.log.exception") as mockLogException,
			patch("braille.regions.textInfo.braille") as mockBraille,
		):
			mockBraille.handler.displayDimensions.numCols = 40
			mockBraille.handler.buffer = MagicMock()
			region.update()
		self.assertFalse(region.hidePreviousRegions)
		self.assertIn("hello world", region.rawText)
		mockLogException.assert_called_once()

	def test_updateContinuesWhenCompareEndPointsFails(self):
		"""Braille region update must log an error and continue if compareEndPoints fails."""
		provider = BasicTextProvider(text="hello world")
		origMakeTextInfo = provider.makeTextInfo

		def makeTextInfoWithFailingCompare(position):
			if position == textInfos.POSITION_FIRST:
				start = MagicMock()
				start.compareEndPoints.side_effect = NotImplementedError("indexInParent unavailable")
				return start
			return origMakeTextInfo(position)

		provider.makeTextInfo = makeTextInfoWithFailingCompare
		region = TextInfoRegion(provider)
		with (
			patch("braille.regions.textInfo.log.exception") as mockLogException,
			patch("braille.regions.textInfo.braille") as mockBraille,
		):
			mockBraille.handler.displayDimensions.numCols = 40
			mockBraille.handler.buffer = MagicMock()
			region.update()
		self.assertFalse(region.hidePreviousRegions)
		self.assertIn("hello world", region.rawText)
		self.assertTrue(region.brailleCells)
		mockLogException.assert_called_once()
