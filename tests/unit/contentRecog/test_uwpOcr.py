# tests/unit/contentRecog/test_uwpOcr.py
# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.
# Copyright (C) 2017 NV Access Limited

"""Unit tests for the contentRecog.uwpOcr module."""

import unittest  # noqa: I001
from contentRecog import uwpOcr


class TestGetInitialLanguage(unittest.TestCase):
	LANGS = ["de-DE", "en-US"]  # noqa: RUF012

	def test_fullLangFullMatch(self):
		actual = uwpOcr._getInitialLanguage("en_US", self.LANGS)
		self.assertEqual(actual, "en-US")

	def test_primaryLangPrimaryMatch(self):
		actual = uwpOcr._getInitialLanguage("en", self.LANGS)
		self.assertEqual(actual, "en-US")

	def test_fullLangPrimaryMatch(self):
		actual = uwpOcr._getInitialLanguage("en_AU", self.LANGS)
		self.assertEqual(actual, "en-US")

	def test_fullLangNoMatch(self):
		"""Test fall back to first available language if no match."""
		actual = uwpOcr._getInitialLanguage("it_IT", self.LANGS)
		self.assertEqual(actual, "de-DE")

	def test_primaryLangNoMatch(self):
		"""Test fall back to first available language if no match."""
		actual = uwpOcr._getInitialLanguage("it", self.LANGS)
		self.assertEqual(actual, "de-DE")


def _line(*wordsAndX: tuple[str, int]) -> list[dict[str, str | int]]:
	"""Build a recognized line from (text, x) pairs, as Windows OCR returns it (left to right on the screen)."""
	return [{"x": x, "y": 10, "width": 50, "height": 20, "text": text} for text, x in wordsAndX]


def _readingOrder(line: list[dict[str, str | int]], language: str = "ar-SA") -> str:
	(orderedLine,) = uwpOcr._orderWordsForReading([line], language)
	return " ".join(str(word["text"]) for word in orderedLine)


class TestOrderWordsForReading(unittest.TestCase):
	"""Tests ordering the words of recognized lines in reading order (#20475).
	The x coordinates come from Windows OCR results for these lines.
	"""

	def test_rtlLine(self):
		line = _line(("البرمجة", 903), ("عالم", 1050), ("في", 1133), ("بكم", 1193), ("مرحبا", 1259))
		self.assertEqual(_readingOrder(line), "مرحبا بكم في عالم البرمجة")

	def test_ltrLineWithRtlLanguage(self):
		"""English lines recognized with an Arabic recognizer must not be reversed."""
		line = _line(("Hello", 43), ("world", 173), ("from", 312), ("NVDA", 437))
		self.assertEqual(_readingOrder(line), "Hello world from NVDA")

	def test_ltrRunsInRtlLine(self):
		"""Left-to-right words in a right-to-left line keep their left-to-right order, with adjacent numbers."""
		line = _line(
			("الآن", 516),
			("NVDA", 600),
			("برنامج", 759),
			("مع", 886),
			("Windows", 946),
			("11", 1179),
			("استخدم", 1244),
		)
		self.assertEqual(_readingOrder(line), "استخدم Windows 11 مع برنامج NVDA الآن")

	def test_numbersInRtlLine(self):
		"""Numbers which are not next to left-to-right words keep the right-to-left order of the line."""
		line = _line(("تفاحات", 100), ("5", 300), ("عندي", 400))
		self.assertEqual(_readingOrder(line), "عندي 5 تفاحات")

	def test_punctuationAfterLtrRun(self):
		"""Punctuation to the left of a left-to-right run belongs to the right-to-left text."""
		line = _line(("انتهى", 50), ("-", 150), ("NVDA", 200), ("برنامج", 400))
		self.assertEqual(_readingOrder(line), "برنامج NVDA - انتهى")

	def test_ltrLineWithFewRtlWords(self):
		"""A line which is mostly left-to-right is left unchanged."""
		line = _line(("The", 10), ("word", 100), ("مرحبا", 200), ("means", 300), ("hello", 400))
		self.assertEqual(_readingOrder(line), "The word مرحبا means hello")

	def test_rtlPhraseInLtrLine(self):
		"""A phrase of several right-to-left words in a left-to-right line is read in its own order."""
		line = _line(("Read", 10), ("עולם", 100), ("שלום", 200), ("in", 300), ("NVDA", 400))
		self.assertEqual(_readingOrder(line, "en-US"), "Read שלום עולם in NVDA")
		self.assertEqual(_readingOrder(line, "he-IL"), "Read שלום עולם in NVDA")

	def test_arabicPhraseInLtrLine(self):
		line = _line(("Welcome", 10), ("بكم", 150), ("مرحبا", 250), ("to", 350), ("NVDA", 450))
		self.assertEqual(_readingOrder(line, "en-US"), "Welcome مرحبا بكم to NVDA")

	def test_numbersAroundRtlPhraseInLtrLine(self):
		"""Numbers between right-to-left words belong to the phrase; numbers around it stay in place."""
		line = _line(
			("Page", 10),
			("1", 80),
			("تفاحات", 150),
			("5", 250),
			("عندي", 300),
			("2", 400),
			("of", 450),
			("the", 500),
			("book", 550),
		)
		self.assertEqual(_readingOrder(line, "en-US"), "Page 1 عندي 5 تفاحات 2 of the book")

	def test_rtlPhraseSplitAcrossLtrRow(self):
		"""Splitting a left-to-right row inside a right-to-left phrase doesn't change the reading order."""
		line = _line(("Welcome", 10), ("بكم", 150), ("مرحبا", 250), ("to", 350), ("NVDA", 450))
		for splitAt in range(1, len(line)):
			with self.subTest(splitAt=splitAt):
				parts = uwpOcr._orderWordsForReading([line[:splitAt], line[splitAt:]], "en-US")
				self.assertEqual(
					[word["x"] for part in parts for word in part],
					[10, 250, 150, 350, 450],
				)

	def test_ltrRowSplitAfterRtlPhrase(self):
		"""A part of a left-to-right row which is mostly right-to-left is still read as left-to-right."""
		line = _line(("Welcome", 8), ("بكم", 165), ("مرحبا", 223), ("to", 307), ("NVDA", 349))
		for word, width in zip(line, (146, 48, 74, 32, 92), strict=True):
			word.update(width=width, height=38)
		parts = uwpOcr._orderWordsForReading([line[:3], line[3:]], "en-US")
		self.assertEqual([[word["x"] for word in part] for part in parts], [[8, 223, 165], [307, 349]])

	def test_ltrRowColumnsWithRtlEdgesKeptApart(self):
		"""Widely separated columns of a left-to-right row are not joined, even when Arabic is on both sides."""
		left = _line(("Name", 10), ("محمد", 70))
		right = _line(("علي", 600), ("Name", 660))
		ordered = uwpOcr._orderWordsForReading([left, right], "en-US")
		self.assertEqual([[word["x"] for word in line] for line in ordered], [[10, 70], [600, 660]])

	def test_columnsInDifferentDirectionsOrderedSeparately(self):
		"""An English column doesn't change the direction of an Arabic column on the same row."""
		left = _line(("Open", 10), ("the", 70), ("next", 130), ("page", 190))
		page = _line(("10", 500), ("من", 560), ("2", 620), ("الصفحة", 680))
		for language in ("ar-SA", "en-US"):
			with self.subTest(language=language):
				ordered = uwpOcr._orderWordsForReading([left, page], language)
				self.assertEqual(
					[[word["x"] for word in line] for line in ordered],
					[[10, 70, 130, 190], [680, 620, 560, 500]],
				)

	def test_rtlColumnOnLeftOfLtrColumn(self):
		page = _line(("10", 10), ("מתוך", 70), ("2", 130), ("עמוד", 190))
		right = _line(("Open", 500), ("the", 560), ("next", 620), ("page", 680))
		ordered = uwpOcr._orderWordsForReading([page, right], "he-IL")
		self.assertEqual(
			[[word["x"] for word in line] for line in ordered],
			[[190, 130, 70, 10], [500, 560, 620, 680]],
		)

	def test_tieUsesRecognitionLanguage(self):
		line = _line(("hello", 100), ("مرحبا", 300))
		self.assertEqual(_readingOrder(line, "ar-SA"), "مرحبا hello")
		self.assertEqual(_readingOrder(line, "en-US"), "hello مرحبا")

	def test_ltrLanguageRtlLine(self):
		"""Right-to-left lines are ordered even if the recognition language is left-to-right."""
		line = _line(("שלום", 100), ("עולם", 50))
		self.assertEqual(_readingOrder(line, "en-US"), "שלום עולם")

	def test_numbersOnlyLine(self):
		line = _line(("2026", 10), ("12", 100), ("24", 200))
		self.assertEqual(_readingOrder(line), "2026 12 24")

	def test_rtlRowSplitIntoLines(self):
		"""Windows OCR may split a row into several lines from left to right; they must be read right to left.
		These coordinates come from recognizing a whole Paint window.
		"""
		lines = [
			_line(("البرمجة", 501), ("عالم", 597)),
			_line(("في", 653), ("بكم", 693), ("مرحبا", 738)),
		]
		lines[1] = [dict(word, y=12) for word in lines[1]]
		ordered = uwpOcr._orderWordsForReading(lines, "ar-SA")
		self.assertEqual(
			[" ".join(str(word["text"]) for word in line) for line in ordered],
			["مرحبا بكم في عالم البرمجة"],
		)

	def test_ltrRowSplitIntoLines(self):
		"""Left-to-right lines on the same row are kept as returned."""
		lines = [_line(("File", 10)), _line(("Edit", 100)), _line(("View", 200))]
		ordered = uwpOcr._orderWordsForReading(lines, "ar-SA")
		self.assertEqual(ordered, lines)

	def test_rtlLinesOnDifferentRows(self):
		"""Right-to-left lines on different rows are not joined."""
		lines = [
			_line(("مرحبا", 300), ("أهلا", 400)),
			[dict(word, y=200) for word in _line(("عالم", 300), ("البرمجة", 400))],
		]
		ordered = uwpOcr._orderWordsForReading(lines, "ar-SA")
		self.assertEqual(
			[" ".join(str(word["text"]) for word in line) for line in ordered],
			["أهلا مرحبا", "البرمجة عالم"],
		)

	def test_tallLineDoesNotJoinSeparateRows(self):
		"""A tall line overlapping two rows must not join them into one line."""
		lines = [
			_line(("الأول", 100)),
			[dict(word, height=60) for word in _line(("الصف", 200))],
			[dict(word, y=50) for word in _line(("الثاني", 300), ("الصف", 400))],
		]
		ordered = uwpOcr._orderWordsForReading(lines, "ar-SA")
		self.assertEqual([[word["x"] for word in line] for line in ordered], [[200, 100], [400, 300]])

	def test_rtlRowSplitIntoThreeLines(self):
		lines = [
			_line(("البرمجة", 100)),
			[dict(word, y=11) for word in _line(("عالم", 300))],
			[dict(word, y=9) for word in _line(("مرحبا", 500))],
		]
		ordered = uwpOcr._orderWordsForReading(lines, "ar-SA")
		self.assertEqual(
			[" ".join(str(word["text"]) for word in line) for line in ordered],
			["مرحبا عالم البرمجة"],
		)

	def test_keepsWordCoordinates(self):
		line = _line(("عالم", 100), ("مرحبا", 300))
		(orderedLine,) = uwpOcr._orderWordsForReading([line], "ar-SA")
		self.assertEqual([word["x"] for word in orderedLine], [300, 100])
