# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2017-2025 NV Access Limited, Cary-rowen
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Recognition of text using the UWP OCR engine included in Windows 10 and later."""

from ctypes import (  # noqa: I001
	cast,
	POINTER,
)
import enum
import itertools
import json
import unicodedata
from winBindings.gdi32 import RGBQUAD
import NVDAHelper
from NVDAHelper.localWin10 import (
	uwpOcr_getLanguages,
	uwpOcr_initialize,
	uwpOcr_recognize,
	uwpOcr_terminate,
	uwpOcr_Callback as _uwpOcr_Callback,
)
from . import ContentRecognizer, LinesWordsResult
import config
import languageHandler
from utils import _deprecate

__getattr__ = _deprecate.handleDeprecations(
	_deprecate.MovedSymbol("uwpOcr_Callback", "NVDAHelper.localWin10"),
)


def getLanguages():
	"""Return the available recognition languages.
	@return: A list of language codes suitable to be passed to L{UwpOcr}'s constructor.
		These need to be normalized with L{languageHandler.normalizeLanguage}
		for use as NVDA language codes.
	@rtype: list of str
	"""
	langs = uwpOcr_getLanguages()
	return langs.split(";")[:-1]


def getInitialLanguage():
	"""Get the language to use the first time UWP OCR is used.
	The NVDA interface language is used if a matching OCR language is available.
	Otherwise, this falls back to the first available language.
	"""
	nvdaLang = languageHandler.getLanguage()
	ocrLangs = getLanguages()
	return _getInitialLanguage(nvdaLang, ocrLangs)


def _getInitialLanguage(nvdaLang, ocrLangs):
	# Try the full language code.
	for lang in ocrLangs:
		normLang = languageHandler.normalizeLanguage(lang)
		if nvdaLang == normLang:
			return lang
	# Try the language code without country.
	nvdaLangPrimary = nvdaLang.split("_", 1)[0]
	for lang in ocrLangs:
		# Don't need to normalize here because the primary code is
		# the same when normalized.
		if lang.startswith(nvdaLangPrimary):
			return lang
	# Fall back to the first OCR language.
	if len(ocrLangs) >= 1:
		return ocrLangs[0]
	raise LookupError("No UWP OCR languages installed")


def getConfigLanguage():
	"""Get the user's configured OCR language.
	If no language has been configured, choose an initial language
	and update the configuration.
	"""
	lang = config.conf["uwpOcr"]["language"]
	if lang:
		return lang
	initial = getInitialLanguage()
	config.conf["uwpOcr"]["language"] = initial
	return initial


#: Primary language codes of OCR languages which are written right-to-left.
_RTL_LANGUAGES = frozenset({"ar", "fa", "he", "ps", "sd", "ug", "ur", "yi"})


_OcrWord = dict[str, str | int]
"""A recognized word: its text and its bounding rectangle in the recognized image."""


class _TextDirection(enum.Enum):
	LTR = enum.auto()
	RTL = enum.auto()


def _getWordDirection(text: str) -> _TextDirection | None:
	"""Get the direction of a word from its first strongly directional character.

	:param text: The text of the word.
	:return: The direction, or ``None`` if the word has no strongly directional characters,
		such as a number or punctuation.
	"""
	for char in text:
		bidiClass = unicodedata.bidirectional(char)
		if bidiClass in ("R", "AL"):
			return _TextDirection.RTL
		if bidiClass == "L":
			return _TextDirection.LTR
	return None


def _getWordText(word: _OcrWord) -> str:
	return str(word["text"])


def _isRtlLine(words: list[_OcrWord], isRtlLanguage: bool) -> bool:
	"""Whether a recognized line is right-to-left, i.e. most of its words are.

	:param words: The words of the line.
	:param isRtlLanguage: Whether the recognition language is written right-to-left.
		This is used when a line has as many left-to-right as right-to-left words.
	"""
	directions = [_getWordDirection(_getWordText(word)) for word in words]
	numRtl = directions.count(_TextDirection.RTL)
	numLtr = directions.count(_TextDirection.LTR)
	return numRtl > numLtr or bool(numRtl and numRtl == numLtr and isRtlLanguage)


def _orderLineWords(
	words: list[_OcrWord],
	isRtlLanguage: bool,
) -> list[_OcrWord]:
	"""Order the words of a recognized line in reading order.

	Windows OCR returns the words of a line in left-to-right screen order,
	so right-to-left text, such as Arabic or Hebrew, is read in reverse (#20475).
	This applies a simplified version of the Unicode bidirectional algorithm:
	the words of a right-to-left line are ordered from right to left on the screen,
	keeping runs of left-to-right words (and adjacent numbers) in left-to-right order.
	In left-to-right lines, only runs of right-to-left words are reversed.

	:param words: The words of the line, as returned by the OCR engine.
	:param isRtlLanguage: Whether the recognition language is written right-to-left.
	:return: The words in reading order.
	"""
	if not _isRtlLine(words, isRtlLanguage):
		return _orderRtlRunsInLtrLine(words)
	directions = [_getWordDirection(_getWordText(word)) for word in words]
	# Order the words from right to left on the screen.
	rightToLeft = sorted(
		zip(words, directions),
		key=lambda wordAndDirection: float(wordAndDirection[0]["x"]),
		reverse=True,
	)
	ordered: list[_OcrWord] = []
	run: list[_OcrWord] = []
	runHasLtrWord = False
	for word, direction in rightToLeft:
		if direction is not _TextDirection.RTL:
			# Collect left-to-right words and the numbers or punctuation before or between them.
			run.append(word)
			runHasLtrWord = runHasLtrWord or direction is _TextDirection.LTR
			continue
		ordered.extend(_orderRun(run, runHasLtrWord))
		run = []
		runHasLtrWord = False
		ordered.append(word)
	ordered.extend(_orderRun(run, runHasLtrWord))
	return ordered


def _orderRtlRunsInLtrLine(words: list[_OcrWord]) -> list[_OcrWord]:
	"""Order the words of a left-to-right line in reading order.

	Windows OCR returns the words in left-to-right screen order,
	so a phrase of several right-to-left words, such as Arabic in an English sentence, is read in reverse.
	Each run of right-to-left words is reversed.
	Numbers or punctuation between right-to-left words belong to the run,
	while those before or after it belong to the left-to-right text.

	:param words: The words of the line, in left-to-right screen order.
	:return: The words in reading order.
	"""
	directions = [_getWordDirection(_getWordText(word)) for word in words]
	ordered: list[_OcrWord] = []
	index = 0
	while index < len(words):
		if directions[index] is not _TextDirection.RTL:
			ordered.append(words[index])
			index += 1
			continue
		# Find the last right-to-left word of the run, which ends at the next left-to-right word.
		runEnd = index
		for nextIndex in range(index + 1, len(words)):
			if directions[nextIndex] is _TextDirection.LTR:
				break
			if directions[nextIndex] is _TextDirection.RTL:
				runEnd = nextIndex
		ordered.extend(reversed(words[index : runEnd + 1]))
		index = runEnd + 1
	return ordered


def _orderRun(
	run: list[_OcrWord],
	hasLtrWord: bool,
) -> list[_OcrWord]:
	"""Order a run of words without right-to-left words, found in a right-to-left line.

	:param run: The words of the run, in right-to-left screen order.
	:param hasLtrWord: Whether the run contains a left-to-right word.
	:return: The words in reading order.
	"""
	if not hasLtrWord:
		# Only numbers or punctuation, which keep the right-to-left order of the line.
		return run
	# Numbers or punctuation after the last left-to-right word (to its left on the screen)
	# belong to the right-to-left text, so keep them out of the left-to-right run.
	lastLtrIndex = max(
		index for index, word in enumerate(run) if _getWordDirection(_getWordText(word)) is _TextDirection.LTR
	)
	return run[lastLtrIndex::-1] + run[lastLtrIndex + 1 :]


def _getVerticalExtent(line: list[_OcrWord]) -> tuple[float, float]:
	"""Get the top and bottom of a recognized line."""
	top = min(float(word["y"]) for word in line)
	bottom = max(float(word["y"]) + float(word["height"]) for word in line)
	return top, bottom


def _isOnSameRow(line: list[_OcrWord], otherLine: list[_OcrWord]) -> bool:
	"""Whether two recognized lines are on the same row on the screen,
	i.e. they overlap vertically by at least half of the height of the shorter line.
	"""
	top, bottom = _getVerticalExtent(line)
	otherTop, otherBottom = _getVerticalExtent(otherLine)
	overlap = min(bottom, otherBottom) - max(top, otherTop)
	return overlap >= min(bottom - top, otherBottom - otherTop) / 2


def _groupLinesIntoRows(lines: list[list[_OcrWord]]) -> list[list[list[_OcrWord]]]:
	"""Group consecutive recognized lines which are on the same row on the screen.

	Windows OCR sometimes splits a row of text into several lines, returned from left to right.
	Only consecutive lines are grouped, so that separate columns of text are kept apart.
	A line only joins a row if all the lines in the row share a common vertical band,
	so that a tall line can't join two separate rows.
	"""
	rows: list[list[list[_OcrWord]]] = []
	# The vertical band shared by all the lines of the last row.
	rowTop = rowBottom = 0.0
	for line in lines:
		if line and rows and rows[-1][-1] and _isOnSameRow(rows[-1][-1], line):
			top, bottom = _getVerticalExtent(line)
			if max(rowTop, top) < min(rowBottom, bottom):
				rows[-1].append(line)
				rowTop, rowBottom = max(rowTop, top), min(rowBottom, bottom)
				continue
		rows.append([line])
		if line:
			rowTop, rowBottom = _getVerticalExtent(line)
	return rows


def _getWordGaps(line: list[_OcrWord]) -> list[float]:
	"""Get the horizontal gaps between consecutive words of a recognized line."""
	words = sorted(line, key=lambda word: float(word["x"]))
	return [
		float(nextWord["x"]) - (float(word["x"]) + float(word["width"]))
		for word, nextWord in itertools.pairwise(words)
	]


def _isWideGap(line: list[_OcrWord], nextLine: list[_OcrWord]) -> bool:
	"""Whether the gap between two lines on the same row is wider than a word height
	and than the spaces between the words of either line, as between separate columns of text.
	"""
	gap = min(float(word["x"]) for word in nextLine) - max(
		float(word["x"]) + float(word["width"]) for word in line
	)
	maxGap = max(
		[float(word["height"]) for word in line + nextLine] + _getWordGaps(line) + _getWordGaps(nextLine),
	)
	return gap > maxGap


def _isBreakInsideRtlRun(line: list[_OcrWord], nextLine: list[_OcrWord]) -> bool:
	"""Whether the break between two lines on the same left-to-right row splits a run of right-to-left words.

	This is the case when the strongly directional words on both sides of the break are right-to-left,
	and the gap between the lines is not wide, so that separate columns of text are kept apart.
	"""
	lineDirections = [_getWordDirection(_getWordText(word)) for word in line]
	nextLineDirections = [_getWordDirection(_getWordText(word)) for word in nextLine]
	lastDirection = next((d for d in reversed(lineDirections) if d is not None), None)
	firstDirection = next((d for d in nextLineDirections if d is not None), None)
	if lastDirection is not _TextDirection.RTL or firstDirection is not _TextDirection.RTL:
		return False
	return not _isWideGap(line, nextLine)


def _splitRowIntoColumns(row: list[list[_OcrWord]]) -> list[list[list[_OcrWord]]]:
	"""Split the lines of a row into columns at wide gaps.

	:param row: The lines on the row, from left to right.
	:return: The columns, each a list of lines.
	"""
	columns = [[row[0]]]
	for line in row[1:]:
		if _isWideGap(columns[-1][-1], line):
			columns.append([line])
		else:
			columns[-1].append(line)
	return columns


def _orderRowLines(row: list[list[_OcrWord]], isRtlLanguage: bool) -> list[list[_OcrWord]]:
	"""Order the lines of a row, or of a column of a row, in reading order.

	The direction is decided from all the words, not from each line.
	The lines of a right-to-left row are joined, so that their parts are read from right to left.
	The lines of a left-to-right row are kept apart, unless a break splits a run of right-to-left words.
	"""
	if len(row) == 1:
		return [_orderLineWords(row[0], isRtlLanguage)]
	rowWords = [word for line in row for word in line]
	if _isRtlLine(rowWords, isRtlLanguage):
		return [_orderLineWords(rowWords, isRtlLanguage)]
	return [_orderRtlRunsInLtrLine(line) for line in _joinSplitRtlRuns(row)]


def _joinSplitRtlRuns(row: list[list[_OcrWord]]) -> list[list[_OcrWord]]:
	"""Join the lines of a left-to-right row which split a run of right-to-left words.

	:param row: The lines on the row, from left to right.
	:return: The lines, with lines that split a right-to-left run joined.
	"""
	joined = [list(row[0])]
	for line in row[1:]:
		if _isBreakInsideRtlRun(joined[-1], line):
			joined[-1].extend(line)
		else:
			joined.append(list(line))
	return joined


def _orderWordsForReading(
	lines: list[list[_OcrWord]],
	language: str,
) -> list[list[_OcrWord]]:
	"""Order recognized lines and their words in reading order.

	Windows OCR sometimes splits a row of text into several lines.
	The direction of such a row is decided from all its words, not from each line (see `_orderRowLines`).
	If a row has columns of text in different directions, separated by wide gaps,
	each column is ordered on its own.

	:param lines: The lines of words, as returned by the OCR engine.
	:param language: The recognition language, e.g. ``ar-SA``.
	:return: The lines, with the words of each line in reading order.
	"""
	isRtlLanguage = language.split("-", 1)[0].lower() in _RTL_LANGUAGES
	ordered: list[list[_OcrWord]] = []
	for row in _groupLinesIntoRows(lines):
		if len(row) > 1:
			columns = _splitRowIntoColumns(row)
			columnDirections = {
				_isRtlLine([word for line in column for word in line], isRtlLanguage) for column in columns
			}
			if len(columnDirections) > 1:
				for column in columns:
					ordered.extend(_orderRowLines(column, isRtlLanguage))
				continue
		ordered.extend(_orderRowLines(row, isRtlLanguage))
	return ordered


class UwpOcr(ContentRecognizer):
	@classmethod
	def _get_allowAutoRefresh(cls) -> bool:
		return config.conf["uwpOcr"]["autoRefresh"]

	@classmethod
	def _get_autoRefreshInterval(cls) -> int:
		return config.conf["uwpOcr"]["autoRefreshInterval"]

	@classmethod
	def _get_autoSayAllOnResult(cls) -> bool:
		return config.conf["uwpOcr"]["autoSayAllOnResult"]

	def getResizeFactor(self, width, height):
		# UWP OCR performs poorly with small images, so increase their size.
		if width < 100 or height < 100:
			return 4
		return 1

	def __init__(self, language=None):
		"""
		@param language: The language code of the desired recognition language,
			C{None} to use the user's configured language.
		"""
		if language:
			self.language = language
		else:
			self.language = getConfigLanguage()
		self._dll = NVDAHelper.getHelperLocalWin10Dll()

	def recognize(self, pixels, imgInfo, onResult):
		self._onResult = onResult

		@_uwpOcr_Callback
		def callback(result):
			# If self._onResult is None, recognition was cancelled.
			if self._onResult:
				if result:
					data = _orderWordsForReading(json.loads(result), self.language)
					self._onResult(LinesWordsResult(data, imgInfo))
				else:
					self._onResult(RuntimeError("UWP OCR failed"))
			uwpOcr_terminate(self._handle)
			self._callback = None
			self._handle = None

		self._callback = callback
		self._handle = uwpOcr_initialize(self.language, callback)
		if not self._handle:
			onResult(RuntimeError("UWP OCR initialization failed"))
			return
		uwpOcr_recognize(
			self._handle,
			# pixels, as fetched from screenBitmap.captureImage is a 2d array of RGBQUAD values.
			# However uwpOcr_recognize expects a 1d array (pointer).
			# These are identical in memory, so we can just cast.
			cast(pixels, POINTER(RGBQUAD)),
			imgInfo.recogWidth,
			imgInfo.recogHeight,
		)

	def cancel(self):
		self._onResult = None
