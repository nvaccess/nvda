# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2006-2026 NV Access Limited, Manish Agrawal, Derek Riemer, Babbage B.V., Cyrille Bougot,
# Leonard de Ruijter
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt


import ctypes  # noqa: I001
import time
from typing import (
	Self,
	TYPE_CHECKING,
)
from collections.abc import Generator
from comtypes import COMError, GUID, BSTR  # pyright: ignore[reportPrivateImportUsage]
import comtypes.client
import comtypes.automation
import colorsys
import eventHandler
import exceptions
import watchdog
import braille
import scriptHandler
from scriptHandler import script
import languageHandler
import ui
import NVDAHelper
import XMLFormatting
from logHandler import log
from winBindings import user32
import winUser
import oleacc
import speech
import config
import textInfos
import textInfos.offsets
import colors
import controlTypes
from controlTypes import TextPosition
from controlTypes.formatFields import TextAlign
import treeInterceptorHandler
import browseMode
from . import Window
from ..behaviors import EditableTextBase, EditableTextWithoutAutoSelectDetection
from . import _msOfficeChart
from ._msOffice import MsoHyperlink
import locationHelper
from enum import IntEnum
import documentBase
from utils.displayString import DisplayStringIntEnum
from utils.urlUtils import _LinkData

if TYPE_CHECKING:
	import inputCore

# Word constants

# wdLineSpacing rules
wdLineSpaceSingle = 0
wdLineSpace1pt5 = 1
wdLineSpaceDouble = 2
wdLineSpaceAtLeast = 3
wdLineSpaceExactly = 4
wdLineSpaceMultiple = 5

# wdMeasurementUnits
wdInches = 0
wdCentimeters = 1
wdMillimeters = 2
wdPoints = 3
wdPicas = 4

wdCollapseEnd = 0
wdCollapseStart = 1
# Indexing
wdActiveEndAdjustedPageNumber = 1
wdActiveEndPageNumber = 3
wdNumberOfPagesInDocument = 4
wdHorizontalPositionRelativeToPage = 5
wdVerticalPositionRelativeToPage = 6
wdFirstCharacterLineNumber = 10
wdWithInTable = 12
wdStartOfRangeRowNumber = 13
wdMaximumNumberOfRows = 15
wdStartOfRangeColumnNumber = 16
wdMaximumNumberOfColumns = 18


class WdUnderline(DisplayStringIntEnum):
	# Word underline styles
	# see https://docs.microsoft.com/en-us/office/vba/api/word.wdunderline
	NONE = 0
	SINGLE = 1
	WORDS = 2
	DOUBLE = 3
	DOTTED = 4
	THICK = 6
	DASH = 7
	DOT_DASH = 9
	DOT_DOT_DASH = 10
	WAVY = 11
	DOTTED_HEAVY = 20
	DASH_HEAVY = 23
	DOT_DASH_HEAVY = 25
	DOT_DOT_DASH_HEAVY = 26
	WAVY_HEAVY = 27
	DASH_LONG = 39
	WAVY_DOUBLE = 43
	DASH_LONG_HEAVY = 55

	@property
	def _displayStringLabels(self) -> dict[Self, str]:
		return {
			WdUnderline.SINGLE: "",  # For single underline we just say "underline"
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.WORDS: _("Words only"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DOUBLE: _("Double"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DOTTED: _("Dotted"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.THICK: _("Thick"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DASH: _("Dash"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DOT_DASH: _("Dot dash"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DOT_DOT_DASH: _("Dot dot dash"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.WAVY: _("Wave"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DOTTED_HEAVY: _("Dotted heavy"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DASH_HEAVY: _("Dashed heavy"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DOT_DASH_HEAVY: _("Dot dash heavy"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DOT_DOT_DASH_HEAVY: _("Dot dot dash heavy"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.WAVY_HEAVY: _("Wave heavy"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DASH_LONG: _("Dashed long"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.WAVY_DOUBLE: _("Wave double"),
			# Translators: an underline style in Microsoft Word as announced in the font window.
			WdUnderline.DASH_LONG_HEAVY: _("Dashed long heavy"),
		}


# Horizontal alignment
wdAlignParagraphLeft = 0
wdAlignParagraphCenter = 1
wdAlignParagraphRight = 2
wdAlignParagraphJustify = 3


class WdOutlineLevel(IntEnum):
	"""Outline level of a paragraph.

	.. seealso:: ```WdOutlineLevel`` enumeration <https://learn.microsoft.com/en-us/office/vba/api/word.wdoutlinelevel>`_
	"""

	BODY_TEXT = 10


# Units
wdCharacter = 1
wdWord = 2
wdSentence = 3
wdParagraph = 4
wdLine = 5
wdStory = 6
wdColumn = 9
wdRow = 10
wdWindow = 11
wdCell = 12
wdCharFormat = 13
wdParaFormat = 14
wdTable = 15
# GoTo - direction
wdGoToAbsolute = 1
wdGoToRelative = 2
wdGoToNext = 2
wdGoToPrevious = 3
# GoTo - units
wdGoToBookmark = -1
wdGoToSection = 0
wdGoToPage = 1
wdGoToTable = 2
wdGoToLine = 3
wdGoToFootnote = 4
wdGoToEndnote = 5
wdGoToComment = 6
wdGoToField = 7
wdGoToGraphic = 8
wdGoToObject = 9
wdGoToEquation = 10
wdGoToHeading = 11
wdGoToPercent = 12
wdGoToSpellingError = 13
wdGoToGrammaticalError = 14
wdGoToProofreadingError = 15

wdCommentsStory = 4
wdEndnotesStory = 3
wdEvenPagesFooterStory = 8
wdEvenPagesHeaderStory = 6
wdFirstPageFooterStory = 11
wdFirstPageHeaderStory = 10
wdFootnotesStory = 2
wdMainTextStory = 1
wdPrimaryFooterStory = 9
wdPrimaryHeaderStory = 7
wdTextFrameStory = 5

wdFieldFormTextInput = 70
wdFieldFormCheckBox = 71
wdFieldFormDropDown = 83
wdContentControlRichText = 0
wdContentControlText = 1
wdContentControlPicture = 2
wdContentControlComboBox = 3
wdContentControlDropdownList = 4
wdContentControlBuildingBlockGallery = 5
wdContentControlDate = 6
wdContentControlGroup = 7
wdContentControlCheckBox = 8
wdInlineShapeChart = 12

wdNoRevision = 0
wdRevisionInsert = 1
wdRevisionDelete = 2
wdRevisionProperty = 3
wdRevisionParagraphNumber = 4
wdRevisionDisplayField = 5
wdRevisionReconcile = 6
wdRevisionConflict = 7
wdRevisionStyle = 8
wdRevisionReplace = 9
wdRevisionParagraphProperty = 10
wdRevisionTableProperty = 11
wdRevisionSectionProperty = 12
wdRevisionStyleDefinition = 13
wdRevisionMovedFrom = 14
wdRevisionMovedTo = 15
wdRevisionCellInsertion = 16
wdRevisionCellDeletion = 17
wdRevisionCellMerge = 18

# MsoThemeColorSchemeIndex
msoThemeAccent1 = 5
msoThemeAccent2 = 6
msoThemeAccent3 = 7
msoThemeAccent4 = 8
msoThemeAccent5 = 9
msoThemeAccent6 = 10
msoThemeDark1 = 1
msoThemeDark2 = 3
msoThemeFollowedHyperlink = 12
msoThemeHyperlink = 11
msoThemeLight1 = 2
msoThemeLight2 = 4

# WdThemeColorIndex
wdNotThemeColor = -1
wdThemeColorAccent1 = 4
wdThemeColorAccent2 = 5
wdThemeColorAccent3 = 6
wdThemeColorAccent4 = 7
wdThemeColorAccent5 = 8
wdThemeColorAccent6 = 9
wdThemeColorBackground1 = 12
wdThemeColorBackground2 = 14
wdThemeColorHyperlink = 10
wdThemeColorHyperlinkFollowed = 11
wdThemeColorMainDark1 = 0
wdThemeColorMainDark2 = 2
wdThemeColorMainLight1 = 1
wdThemeColorMainLight2 = 3
wdThemeColorText1 = 13
wdThemeColorText2 = 15


class WdCharacterCase(DisplayStringIntEnum):
	# Word enumeration that specifies the case of the text in the specified range.
	# See https://docs.microsoft.com/en-us/office/vba/api/word.wdcharactercase

	# No case: Returned when the selection range contains only case-insensitive characters.
	# Note: MS also uses it as a command for "next case" (Toggles between uppercase, lowercase, and sentence
	# case).
	NO_CASE = -1
	LOWER_CASE = 0
	UPPER_CASE = 1
	TITLE_WORD = 2
	TITLE_SENTENCE = 4
	# Mixed case: Unorganized mix of lower and upper case.
	# Note: MS also uses it as a command for toggle case (Switches uppercase characters to lowercase, and
	# lowercase characters to uppercase)
	MIXED_CASE = 5
	HALF_WIDTH = 6  # Used for Japanese characters.
	FULL_WIDTH = 7  # Used for Japanese characters.
	KATAKANA = 8  # Used with Japanese text.
	HIRAGANA = 9  # Used with Japanese text.

	@property
	def _displayStringLabels(self) -> dict[Self, str]:
		return {
			# Translators: a Microsoft Word character case type
			WdCharacterCase.NO_CASE: _("No case"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.LOWER_CASE: _("Lowercase"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.UPPER_CASE: _("Uppercase"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.TITLE_WORD: _("Each word capitalized"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.TITLE_SENTENCE: _("Sentence case"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.MIXED_CASE: _("Mixed case"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.HALF_WIDTH: _("Half width"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.FULL_WIDTH: _("Full width"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.KATAKANA: _("Katakana"),
			# Translators: a Microsoft Word character case type
			WdCharacterCase.HIRAGANA: _("Hiragana"),
		}


# Word Field types
FIELD_TYPE_REF = 3  # cross reference field
FIELD_TYPE_HYPERLINK = 88  # hyperlink field

# Mapping from http://www.wordarticles.com/Articles/Colours/2007.php#UIConsiderations
WdThemeColorIndexToMsoThemeColorSchemeIndex = {
	wdThemeColorMainDark1: msoThemeDark1,
	wdThemeColorMainLight1: msoThemeLight1,
	wdThemeColorMainDark2: msoThemeDark2,
	wdThemeColorMainLight2: msoThemeLight2,
	wdThemeColorAccent1: msoThemeAccent1,
	wdThemeColorAccent2: msoThemeAccent2,
	wdThemeColorAccent3: msoThemeAccent3,
	wdThemeColorAccent4: msoThemeAccent4,
	wdThemeColorAccent5: msoThemeAccent5,
	wdThemeColorAccent6: msoThemeAccent6,
	wdThemeColorHyperlink: msoThemeHyperlink,
	wdThemeColorHyperlinkFollowed: msoThemeFollowedHyperlink,
	wdThemeColorBackground1: msoThemeLight1,
	wdThemeColorText1: msoThemeDark1,
	wdThemeColorBackground2: msoThemeLight2,
	wdThemeColorText2: msoThemeDark2,
}


# document useful values from:
# https://learn.microsoft.com/en-us/office/vba/api/word.wdcolorindex
class WinWordColorIndex(IntEnum):
	wdBlack = 1
	wdBlue = 2
	wdBrightGreen = 4
	wdDarkBlue = 9
	wdDarkRed = 13
	wdDarkYellow = 14
	wdGray25 = 16
	wdGray50 = 15
	wdGreen = 11
	wdPink = 5
	wdRed = 6
	wdTeal = 10
	wdTurquoise = 3
	wdViolet = 12
	wdWhite = 8
	wdYellow = 7


# document useful values from:
# https://learn.microsoft.com/en-us/office/vba/api/word.wdcolor
class WinWordColor(IntEnum):
	wdBlack = 0
	wdBlue = 16711680
	wdBrightGreen = 65280
	wdDarkBlue = 8388608
	wdDarkRed = 128
	wdDarkYellow = 32896
	wdGray25 = 12632256
	wdGray50 = 8421504
	wdGreen = 32768
	wdPink = 16711935
	wdRed = 255
	wdTeal = 8421376
	wdTurquoise = 16776960
	wdViolet = 8388736
	wdWhite = 16777215
	wdYellow = 65535


# map (highlighting) color index to color decimal value
_colorIndexToColor: dict[WinWordColorIndex, WinWordColor] = {
	colorIndex.value: WinWordColor[colorIndex.name].value for colorIndex in WinWordColorIndex
}

wdRevisionTypeLabels = {
	# Translators: a Microsoft Word revision type (inserted content)
	wdRevisionInsert: _("insertion"),
	# Translators: a Microsoft Word revision type (deleted content)
	wdRevisionDelete: _("deletion"),
	# Translators: a Microsoft Word revision type (changed content property, e.g. font, color)
	wdRevisionProperty: _("property"),
	# Translators: a Microsoft Word revision type (changed paragraph number)
	wdRevisionParagraphNumber: _("paragraph number"),
	# Translators: a Microsoft Word revision type (display field)
	wdRevisionDisplayField: _("display field"),
	# Translators: a Microsoft Word revision type (reconcile)
	wdRevisionReconcile: _("reconcile"),
	# Translators: a Microsoft Word revision type (conflicting revision)
	wdRevisionConflict: _("conflict"),
	# Translators: a Microsoft Word revision type (style change)
	wdRevisionStyle: _("style"),
	# Translators: a Microsoft Word revision type (replaced content)
	wdRevisionReplace: _("replace"),
	# Translators: a Microsoft Word revision type (changed paragraph property, e.g. alignment)
	wdRevisionParagraphProperty: _("paragraph property"),
	# Translators: a Microsoft Word revision type (table)
	wdRevisionTableProperty: _("table property"),
	# Translators: a Microsoft Word revision type (section property)
	wdRevisionSectionProperty: _("section property"),
	# Translators: a Microsoft Word revision type (style definition)
	wdRevisionStyleDefinition: _("style definition"),
	# Translators: a Microsoft Word revision type (moved from)
	wdRevisionMovedFrom: _("moved from"),
	# Translators: a Microsoft Word revision type (moved to)
	wdRevisionMovedTo: _("moved to"),
	# Translators: a Microsoft Word revision type (inserted table cell)
	wdRevisionCellInsertion: _("cell insertion"),
	# Translators: a Microsoft Word revision type (deleted table cell)
	wdRevisionCellDeletion: _("cell deletion"),
	# Translators: a Microsoft Word revision type (merged table cells)
	wdRevisionCellMerge: _("cell merge"),
}

storyTypeLocalizedLabels = {
	wdCommentsStory: _("Comments"),
	wdEndnotesStory: _("Endnotes"),
	wdEvenPagesFooterStory: _("Even pages footer"),
	wdEvenPagesHeaderStory: _("Even pages header"),
	wdFirstPageFooterStory: _("First page footer"),
	wdFirstPageHeaderStory: _("First page header"),
	wdFootnotesStory: _("Footnotes"),
	wdPrimaryFooterStory: _("Primary footer"),
	wdPrimaryHeaderStory: _("Primary header"),
	wdTextFrameStory: _("Text frame"),
}

wdFieldTypesToNVDARoles = {
	wdFieldFormTextInput: controlTypes.Role.EDITABLETEXT,
	wdFieldFormCheckBox: controlTypes.Role.CHECKBOX,
	wdFieldFormDropDown: controlTypes.Role.COMBOBOX,
}

wdContentControlTypesToNVDARoles = {
	wdContentControlRichText: controlTypes.Role.EDITABLETEXT,
	wdContentControlText: controlTypes.Role.EDITABLETEXT,
	wdContentControlPicture: controlTypes.Role.GRAPHIC,
	wdContentControlComboBox: controlTypes.Role.COMBOBOX,
	wdContentControlDropdownList: controlTypes.Role.COMBOBOX,
	wdContentControlDate: controlTypes.Role.EDITABLETEXT,
	wdContentControlGroup: controlTypes.Role.GROUPING,
	wdContentControlCheckBox: controlTypes.Role.CHECKBOX,
}

winwordWindowIid = GUID("{00020962-0000-0000-C000-000000000046}")

wm_winword_expandToLine = user32.RegisterWindowMessage("wm_winword_expandToLine")

NVDAUnitsToWordUnits = {
	textInfos.UNIT_CHARACTER: wdCharacter,
	textInfos.UNIT_WORD: wdWord,
	textInfos.UNIT_LINE: wdLine,
	textInfos.UNIT_SENTENCE: wdSentence,
	textInfos.UNIT_PARAGRAPH: wdParagraph,
	textInfos.UNIT_TABLE: wdTable,
	textInfos.UNIT_CELL: wdCell,
	textInfos.UNIT_ROW: wdRow,
	textInfos.UNIT_COLUMN: wdColumn,
	textInfos.UNIT_STORY: wdStory,
}

formatConfigFlagsMap = {
	"reportFontName": 0x1,
	"reportFontSize": 0x2,
	"fontAttributeReporting": 0x4,
	"reportColor": 0x8,
	"reportAlignment": 0x10,
	"reportStyle": 0x20,
	"reportSpellingErrors2": 0x40,
	"reportPage": 0x80,
	"reportLineNumber": 0x100,
	"reportTables": 0x200,
	"reportLists": 0x400,
	"reportLinks": 0x800,
	"reportComments": 0x1000,
	"reportHeadings": 0x2000,
	"autoLanguageSwitching": 0x4000,
	"reportRevisions": 0x8000,
	"reportParagraphIndentation": 0x10000,
	"reportLineSpacing": 0x40000,
	"reportSuperscriptsAndSubscripts": 0x80000,
	"reportGraphics": 0x100000,
	"reportHighlight": 0x200000,
	"reportSmallCaps": 0x400000,
}
formatConfigFlag_includeLayoutTables = 0x20000

# Map some characters from 0 to Unicode. Meant to be used with bullets only.
# Doesn't care about the actual font, so can give incorrect Unicode in rare cases.
mapPUAToUnicode = {
	# from : to # fontname
	"\uf06e": "\u25a0",  # Wingdings (black square)
	"\uf076": "\u2756",  # Wingdings (black diamond minus white x
	"\uf0a7": "\u25aa",  # Symbol (black small square)
	"\uf0a8": "\u2666",  # Symbol (black diamond suit)
	"\uf0b7": "\u2022",  # Symbol (bullet)
	"\uf0d8": "\u2b9a",  # Wingdings (three-D top-lighted RIGHTWARDS equilateral arrowhead)
	"\uf0e8": "\U0001f87a",  # Wingdings (wide-headed rightwards heavy barb arrow)
	"\uf0f0": "\u21e8",  # Wingdings (right white arrow)
	"\uf0fc": "\u2714",  # Wingdings (heavy check mark)
}


class WordDocumentHeadingQuickNavItem(browseMode.TextInfoQuickNavItem):
	def __init__(self, nodeType, document, textInfo, level):
		self.level = level
		super().__init__(nodeType, document, textInfo)

	def isChild(self, parent):
		if not isinstance(parent, WordDocumentHeadingQuickNavItem):
			return False
		return self.level > parent.level


class WordDocumentCollectionQuickNavItem(browseMode.TextInfoQuickNavItem):
	"""
	A QuickNavItem representing an item that MS Word stores as a collection (e.g. link, table etc).
	"""

	def rangeFromCollectionItem(self, item):
		"""
		Fetches a Microsoft Word range object from a Microsoft Word item in a collection. E.g. a HyperLink object.
		@param item: an item from a collection (E.g. a HyperLink object).
		"""
		return item.range

	def __init__(self, itemType, document, collectionItem):
		"""
		See L{TextInfoQuickNavItem} for itemType and document argument definitions.
		@param collectionItem: an item from an MS Word collection  e.g. HyperLink object.
		"""
		self.collectionItem = collectionItem
		self.rangeObj = self.rangeFromCollectionItem(collectionItem)
		textInfo = BrowseModeWordDocumentTextInfo(document, None, _rangeObj=self.rangeObj)
		super().__init__(itemType, document, textInfo)


class WordDocumentCommentQuickNavItem(WordDocumentCollectionQuickNavItem):
	@property
	def label(self):
		author = self.collectionItem.author
		date = self.collectionItem.date
		text = self.collectionItem.range.text
		# Translators: The label shown for a comment in the NVDA Elements List dialog in Microsoft Word.
		# {text}, {author} and {date} will be replaced by the corresponding details about the comment.
		return _("comment: {text} by {author} on {date}").format(author=author, text=text, date=date)

	def rangeFromCollectionItem(self, item):
		return item.scope


class WordDocumentFieldQuickNavItem(WordDocumentCollectionQuickNavItem):
	def rangeFromCollectionItem(self, item):
		return item.result


class WordDocumentRevisionQuickNavItem(WordDocumentCollectionQuickNavItem):
	@property
	def label(self):
		revisionType = wdRevisionTypeLabels.get(self.collectionItem.type)
		author = self.collectionItem.author or ""
		date = self.collectionItem.date
		description = self.collectionItem.formatDescription or ""
		text = (self.collectionItem.range.text or "")[:100]
		# Translators: The label shown for an editor revision (tracked change)  in the NVDA Elements List dialog in Microsoft Word.
		# {revisionType} will be replaced with the type of revision; e.g. insertion, deletion or property.
		# {description} will be replaced with a description of the formatting changes, if any.
		# {text}, {author} and {date} will be replaced by the corresponding details about the revision.
		return _("{revisionType} {description}: {text} by {author} on {date}").format(
			revisionType=revisionType,
			author=author,
			text=text,
			date=date,
			description=description,
		)


class WordDocumentChartQuickNavItem(WordDocumentCollectionQuickNavItem):
	@property
	def label(self):
		text = ""
		if self.collectionItem.Chart.HasTitle:
			text = self.collectionItem.Chart.ChartTitle.Text
		else:
			text = self.collectionItem.Chart.Name
		return f"{text}"

	def moveTo(self):
		chartNVDAObj = _msOfficeChart.OfficeChart(
			windowHandle=self.document.rootNVDAObject.windowHandle,
			officeApplicationObject=self.rangeObj.Document.Application,
			officeChartObject=self.collectionItem.Chart,
			initialDocument=self.document.rootNVDAObject,
		)
		eventHandler.queueEvent("gainFocus", chartNVDAObj)


class WordDocumentSpellingErrorQuickNavItem(WordDocumentCollectionQuickNavItem):
	def rangeFromCollectionItem(self, item):
		return item

	@property
	def label(self):
		text = self.collectionItem.text
		# Translators: The label shown for a spelling error in the NVDA Elements List dialog in Microsoft Word.
		# {text} will be replaced with the text of the spelling error.
		return _("spelling: {text}").format(text=text)


class WordDocumentReferenceQuickNavItem(WordDocumentCollectionQuickNavItem):
	def rangeFromCollectionItem(
		self,
		item: comtypes.client.lazybind.Dispatch,  # pyright: ignore[reportPrivateImportUsage]
	) -> comtypes.client.lazybind.Dispatch:  # pyright: ignore[reportPrivateImportUsage]
		return item.reference


class WordDocumentFootnoteQuickNavItem(WordDocumentReferenceQuickNavItem):
	@property
	def label(self) -> str:
		number = self.collectionItem.index
		text = self.collectionItem.range.text
		# Translators: The label shown for a footnote reference in the NVDA Elements List dialog in Microsoft Word.
		# {number} will be replaced with the footnote number.
		# {text} will be replaced with the text in the footnote.
		return _("footnote reference {number}: {text}").format(number=number, text=text)


class WordDocumentEndnoteQuickNavItem(WordDocumentReferenceQuickNavItem):
	@property
	def label(self) -> str:
		number = self.collectionItem.index
		text = self.collectionItem.range.text
		# Translators: The label shown for a endnote reference in the NVDA Elements List dialog in Microsoft Word.
		# {number} will be replaced with the endnote number.
		# {text} will be replaced with the text in the footnote.
		return _("endnote reference {number}: {text}").format(number=number, text=text)


class WinWordCollectionQuicknavIterator:
	"""
	Allows iterating over an MS Word collection (e.g. HyperLinks) emitting L{QuickNavItem} objects.
	"""

	quickNavItemClass = (
		WordDocumentCollectionQuickNavItem  #: the QuickNavItem class that should be instanciated and emitted.
	)

	def __init__(self, itemType, document, direction, rangeObj, includeCurrent):
		"""
		See L{QuickNavItemIterator} for itemType, document and direction definitions.
		@param rangeObj: a Microsoft Word range object where the collection should be fetched from.
		@param includeCurrent: if true then any item at the initial position will be also emitted
			rather than just further ones.
		"""
		self.document = document
		self.itemType = itemType
		self.direction = direction if direction else "next"
		self.rangeObj = rangeObj
		self.includeCurrent = includeCurrent

	def collectionFromRange(self, rangeObj):
		"""
		Fetches a Microsoft Word collection object from a Microsoft Word range object. E.g. HyperLinks from a range.
		@param rangeObj: a Microsoft Word range object.
		@return: a Microsoft Word collection object.
		"""
		raise NotImplementedError

	def filter(self, item):
		"""
		Only allows certain items fom a collection to be emitted. E.g. a table who's borders are enabled.
		@param item: an item from a Microsoft Word collection (e.g. HyperLink object).
		@return True if this item should be allowd, false otherwise.
		@rtype: bool
		"""
		return True

	def iterate(self):
		"""
		returns a generator that emits L{QuickNavItem} objects for this collection.
		"""
		if self.direction == "next":
			self.rangeObj.moveEnd(wdStory, 1)
		elif self.direction == "previous":
			self.rangeObj.collapse(wdCollapseStart)
			self.rangeObj.moveStart(wdStory, -1)
		items = self.collectionFromRange(self.rangeObj)
		itemCount = items.count
		isFirst = True
		for index in range(1, itemCount + 1):
			if self.direction == "previous":
				index = itemCount - (index - 1)
			collectionItem = items[index]
			try:
				item = self.quickNavItemClass(self.itemType, self.document, collectionItem)
			except COMError:
				message = (
					"Error iterating over item with "
					f"type: {self.itemType}, iteration direction: {self.direction}, total item count: {itemCount}, item at index: {index}"
					"\nThis could be caused by an issue with some element within or a corruption of the word document."
				)
				log.debugWarning(message, exc_info=True)
				continue
			itemRange = item.rangeObj
			# Skip over the item we're already on.
			if (
				not self.includeCurrent
				and isFirst
				and (
					(self.direction == "next" and itemRange.start <= self.rangeObj.start)
					or (self.direction == "previous" and itemRange.end > self.rangeObj.end)
				)
			):
				continue
			if not self.filter(collectionItem):
				continue
			yield item
			isFirst = False


class LinkWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	quickNavItemClass = WordDocumentFieldQuickNavItem

	def collectionFromRange(self, rangeObj):
		return rangeObj.fields

	def filter(self, item):
		t = item.type
		if t == FIELD_TYPE_REF:
			fieldText = item.code.text.strip().split(" ")
			# ensure that the text has a \\h in it
			return any(fieldText[i] == "\\h" for i in range(2, len(fieldText)))
		return t == FIELD_TYPE_HYPERLINK


class CommentWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	quickNavItemClass = WordDocumentCommentQuickNavItem

	def collectionFromRange(self, rangeObj):
		return rangeObj.comments


class RevisionWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	quickNavItemClass = WordDocumentRevisionQuickNavItem

	def collectionFromRange(self, rangeObj):
		return rangeObj.revisions


class SpellingErrorWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	quickNavItemClass = WordDocumentSpellingErrorQuickNavItem

	def collectionFromRange(self, rangeObj):
		return rangeObj.spellingErrors


class FootnoteWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	quickNavItemClass = WordDocumentFootnoteQuickNavItem

	def collectionFromRange(
		self,
		rangeObj: comtypes.client.lazybind.Dispatch,  # pyright: ignore[reportPrivateImportUsage]
	) -> comtypes.client.lazybind.Dispatch:  # pyright: ignore[reportPrivateImportUsage]
		return rangeObj.footnotes


class EndnoteWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	quickNavItemClass = WordDocumentEndnoteQuickNavItem

	def collectionFromRange(self, rangeObj):
		return rangeObj.endnotes


class GraphicWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	def collectionFromRange(self, rangeObj):
		return rangeObj.inlineShapes

	def filter(self, item):
		return 2 < item.type < 5


class TableWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	def collectionFromRange(self, rangeObj):
		return rangeObj.tables

	def filter(self, item):
		return config.conf["documentFormatting"]["includeLayoutTables"] or item.borders.enable


class ChartWinWordCollectionQuicknavIterator(WinWordCollectionQuicknavIterator):
	quickNavItemClass = WordDocumentChartQuickNavItem

	def collectionFromRange(self, rangeObj):
		return rangeObj.inlineShapes

	def filter(self, item):
		return item.type == wdInlineShapeChart


class LazyControlField_RowAndColumnHeaderText(textInfos.ControlField):
	def __init__(self, ti):
		self._ti = ti
		super().__init__()

	def get(self, name, default=None):
		if name == "table-rowheadertext":
			try:
				cell = self._ti._rangeObj.cells[1]
			except IndexError:
				log.debugWarning("no cells for table row, possibly on end of cell mark")
				return super().get(name, default)
			return self._ti.obj.fetchAssociatedHeaderCellText(cell, False)
		elif name == "table-columnheadertext":
			try:
				cell = self._ti._rangeObj.cells[1]
			except IndexError:
				log.debugWarning("no cells for table row, possibly on end of cell mark")
				return super().get(name, default)
			return self._ti.obj.fetchAssociatedHeaderCellText(cell, True)
		else:
			return super().get(name, default)


class WordDocumentTextInfo(textInfos.TextInfo):
	# #4852: temporary fix.
	# force mouse reading chunk to sentense to make it what it used to be in 2014.4.
	# We need to however fix line so it does not accidentially scroll.
	def _get_unit_mouseChunk(self):
		unit = super().unit_mouseChunk
		if unit == textInfos.UNIT_LINE:
			unit = textInfos.UNIT_SENTENCE
		return unit

	def _get_locationText(self):
		textList = []
		# #8994: MS Word can only give accurate distances (taking paragraph indenting into account) when directly querying the selection.
		r = self._rangeObj
		s = self.obj.WinwordSelectionObject
		if s.isEqual(r):
			r = s
		else:
			return super().locationText
		offset = r.information(wdHorizontalPositionRelativeToPage)
		distance = self.obj.getLocalizedMeasurementTextForPointSize(offset)
		# Translators: a distance from the left edge of the page in Microsoft Word
		textList.append(_("{distance} from left edge of page").format(distance=distance))
		offset = r.information(wdVerticalPositionRelativeToPage)
		distance = self.obj.getLocalizedMeasurementTextForPointSize(offset)
		# Translators: a distance from the left edge of the page in Microsoft Word
		textList.append(_("{distance} from top edge of page").format(distance=distance))
		return ", ".join(textList)

	def copyToClipboard(self, notify):
		self._rangeObj.copy()
		if notify:
			ui.reportTextCopiedToClipboard(self.text)
		return True

	def find(self, text, caseSensitive=False, reverse=False):
		f = self._rangeObj.find
		f.text = text
		f.matchCase = caseSensitive
		f.forward = not reverse
		return f.execute()

	shouldIncludeLayoutTables = (
		True  #: layout tables should always be included (no matter the user's browse mode setting).
	)

	def activate(self):
		import mathPres

		mathMl = mathPres.getMathMlFromTextInfo(self)
		if mathMl:
			return mathPres.interactWithMathMl(mathMl)
		newRng = self._rangeObj.Duplicate
		newRng.End = newRng.End + 1
		if newRng.InlineShapes.Count >= 1:  # noqa: SIM102
			if newRng.InlineShapes[1].Type == wdInlineShapeChart:
				return eventHandler.queueEvent(
					"gainFocus",
					_msOfficeChart.OfficeChart(
						windowHandle=self.obj.windowHandle,
						officeApplicationObject=self.obj.WinwordDocumentObject.Application,
						officeChartObject=newRng.InlineShapes[1].Chart,
						initialDocument=self.obj,
					),
				)

		# Handle activating links.
		link = self._getLinkAtCaretPosition()
		if link:
			link.follow()
			return
		# It is necessary to expand to word to get a link as the link's first character is never actually in the link!
		tempRange = self._rangeObj.duplicate
		tempRange.expand(wdParagraph)
		fields = tempRange.fields
		for field in (fields.item(i) for i in range(1, fields.count + 1)):
			if field.type != FIELD_TYPE_REF:
				continue
			fResult = field.result
			fResult.moveStart(
				wdCharacter,
				-1,
			)  # move back one visible character (passed the hidden text eg the code for the reference).
			fResStart = fResult.start + 1  # don't include the character before the hidden text.
			fResEnd = fResult.end
			rObjStart = self._rangeObj.start
			rObjEnd = self._rangeObj.end
			# check to see if the _rangeObj is inside the fResult range
			if not (fResStart <= rObjStart and fResEnd >= rObjEnd):
				continue
			# text will be something like ' REF _Ref457210120 \\h '
			fieldText = field.code.text.strip().split(" ")
			# the \\h field indicates that the field is a link
			if not any(fieldText[i] == "\\h" for i in range(2, len(fieldText))):
				log.debugWarning("no \\h for field xref: %s" % field.code.text)  # noqa: UP031
				continue
			bookmarkKey = fieldText[1]  # we want the _Ref12345 part
			# get book mark start, we need to look at the whole document to find the bookmark.
			tempRange.Expand(wdStory)
			bMark = tempRange.bookmarks(bookmarkKey)
			self._rangeObj.setRange(bMark.start, bMark.start)
			self.updateCaret()
			tiCopy = self.copy()
			tiCopy.expand(textInfos.UNIT_LINE)
			speech.speakTextInfo(tiCopy, reason=controlTypes.OutputReason.FOCUS)
			braille.handler.handleCaretMove(self)
			return

	def _getLinkAtCaretPosition(self) -> comtypes.client.lazybind.Dispatch | None:  # pyright: ignore[reportPrivateImportUsage]
		# It is necessary to expand to word to get a link as the link's first character is never actually in the link!
		tempRange = self._rangeObj.duplicate
		tempRange.expand(wdWord)
		links = tempRange.hyperlinks
		if links.count > 0:
			return links[1]
		return None

	def _getShapeAtCaretPosition(self) -> comtypes.client.lazybind.Dispatch | None:  # pyright: ignore[reportPrivateImportUsage]
		# It is necessary to expand to word to get a shape as the link's first character is never actually in the link!
		tempRange = self._rangeObj.duplicate
		tempRange.expand(wdWord)
		shapes = tempRange.InlineShapes
		if shapes.count > 0:
			return shapes[1]
		return None

	def _getLinkDataAtCaretPosition(self) -> _LinkData | None:
		link = self._getLinkAtCaretPosition()
		if not link:
			return None
		match link.Type:
			case MsoHyperlink.RANGE:
				text = link.TextToDisplay
			case MsoHyperlink.INLINE_SHAPE:
				shape = self._getShapeAtCaretPosition()
				text = shape.AlternativeText
			case _:
				log.debugWarning(f"No text to display for link type {link.Type}")
				text = None
		return _LinkData(
			displayText=text,
			destination=link.Address,
		)

	def _expandToLineAtCaret(self):
		lineStart = ctypes.c_int()
		lineEnd = ctypes.c_int()
		res = NVDAHelper.localLib.nvdaInProcUtils_winword_expandToLine(
			self.obj.appModule.helperLocalBindingHandle,
			self.obj.documentWindowHandle,
			self._rangeObj.start,
			ctypes.byref(lineStart),
			ctypes.byref(lineEnd),
		)
		if res != 0 or lineStart.value == lineEnd.value or lineStart.value == -1 or lineEnd.value == -1:
			log.debugWarning("winword_expandToLine failed")
			self._rangeObj.expand(wdParagraph)
			return
		self._rangeObj.setRange(lineStart.value, lineEnd.value)

	def __init__(self, obj, position, _rangeObj=None):
		super().__init__(obj, position)
		if _rangeObj:
			self._rangeObj = _rangeObj.Duplicate
			return
		if isinstance(position, locationHelper.Point):
			try:
				self._rangeObj = self.obj.WinwordDocumentObject.activeWindow.RangeFromPoint(
					position.x,
					position.y,
				)
			except COMError:
				raise NotImplementedError
		elif position == textInfos.POSITION_SELECTION:
			self._rangeObj = self.obj.WinwordSelectionObject.range
		elif position == textInfos.POSITION_CARET:
			self._rangeObj = self.obj.WinwordSelectionObject.range
			self._rangeObj.Collapse()
		elif position == textInfos.POSITION_ALL:
			self._rangeObj = self.obj.WinwordSelectionObject.range
			self._rangeObj.Expand(wdStory)
		elif position == textInfos.POSITION_FIRST:
			self._rangeObj = self.obj.WinwordSelectionObject.range
			self._rangeObj.SetRange(0, 0)
		elif position == textInfos.POSITION_LAST:
			self._rangeObj = self.obj.WinwordSelectionObject.range
			self._rangeObj.endOf(wdStory)
			self._rangeObj.move(wdCharacter, -1)
		elif isinstance(position, textInfos.offsets.Offsets):
			self._rangeObj = self.obj.WinwordSelectionObject.range
			self._rangeObj.SetRange(position.startOffset, position.endOffset)
		elif isinstance(position, WordDocumentTextInfo):
			# copying from one textInfo to another
			self._rangeObj = position._rangeObj.duplicate
		else:
			raise NotImplementedError("position: %s" % position)  # noqa: UP031

	# C901 'getTextWithFields' is too complex
	# Note: when working on getTextWithFields, look for opportunities to simplify
	# and move logic out into smaller helper functions.
	def getTextWithFields(
		self,
		formatConfig: dict | None = None,
	) -> textInfos.TextInfo.TextWithFieldsT:
		if self.isCollapsed:
			return []
		if self.obj.ignoreFormatting:
			return [self.text]
		extraDetail = formatConfig.get("extraDetail", False) if formatConfig else False
		if not formatConfig:
			formatConfig = config.conf["documentFormatting"]
		formatConfig["autoLanguageSwitching"] = config.conf["speech"].get("autoLanguageSwitching", False)
		startOffset = self._rangeObj.start
		endOffset = self._rangeObj.end
		text = BSTR()
		# #9067: format config flags map is a dictionary.
		formatConfigFlags = sum(y for x, y in formatConfigFlagsMap.items() if formatConfig.get(x, False))
		if self.shouldIncludeLayoutTables:
			formatConfigFlags += formatConfigFlag_includeLayoutTables
		if self.obj.ignoreEditorRevisions:
			formatConfigFlags &= ~formatConfigFlagsMap["reportRevisions"]
		if self.obj.ignorePageNumbers:
			formatConfigFlags &= ~formatConfigFlagsMap["reportPage"]
		# This call reaches into Word's process and blocks the core if Word is
		# unresponsive (e.g. a huge document operation). Run it via the watchdog's
		# cancellable thread so the watchdog can cancel it.
		try:
			res = watchdog.cancellableExecute(
				NVDAHelper.localLib.nvdaInProcUtils_winword_getTextInRange,
				self.obj.appModule.helperLocalBindingHandle,
				self.obj.documentWindowHandle,
				startOffset,
				endOffset,
				formatConfigFlags,
				ctypes.byref(text),
			)
		except exceptions.CallCancelled:
			# Don't fall back to self.text here: that reads self._rangeObj.text, which
			# is another COM call into the same (still hung) Word and would re-block
			# the core, defeating the cancellation.
			log.debug("winword_getTextInRange cancelled; Word is not responding")
			return [""]
		if res or not text:
			log.debugWarning("winword_getTextInRange failed with %d" % res)  # noqa: UP031
			return [self.text]
		commandList = XMLFormatting.XMLTextParser().parse(text.value)
		for index, item in enumerate(commandList):
			if isinstance(item, textInfos.FieldCommand):
				field = item.field
				if (
					isinstance(field, textInfos.ControlField)
					# #15830: only process controlStart commands.
					# Otherwise also processing controlEnd commands would double-process the same field attributes,
					# As controlStart and controlEnd commands now share the same field dictionary.
					and item.command == "controlStart"
				):
					item.field = self._normalizeControlField(field)
				elif isinstance(field, textInfos.FormatField):
					item.field = self._normalizeFormatField(field, extraDetail=extraDetail)
			elif index > 0 and isinstance(item, str) and item.isspace():
				# 2047: don't expose language for whitespace as its incorrect for east-asian languages
				lastItem = commandList[index - 1]
				if isinstance(lastItem, textInfos.FieldCommand) and isinstance(
					lastItem.field,
					textInfos.FormatField,
				):
					try:
						del lastItem.field["language"]
					except KeyError:
						pass
		return commandList

	def _normalizeControlField(self, field):
		role = field.pop("role", None)
		if role == "heading":
			role = controlTypes.Role.HEADING
		elif role == "table":
			role = controlTypes.Role.TABLE
			field["table-rowcount"] = int(field.get("table-rowcount", 0))
			field["table-columncount"] = int(field.get("table-columncount", 0))
		elif role == "tableCell":
			role = controlTypes.Role.TABLECELL
			field["table-rownumber"] = int(field.get("table-rownumber", 0))
			field["table-columnnumber"] = int(field.get("table-columnnumber", 0))
		elif role == "footnote":
			role = controlTypes.Role.FOOTNOTE
		elif role == "endnote":
			role = controlTypes.Role.ENDNOTE
		elif role == "graphic":
			role = controlTypes.Role.GRAPHIC
		elif role == "chart":
			role = controlTypes.Role.CHART
		elif role == "object":
			progid = field.get("progid")
			if progid and progid.startswith("Equation.DSMT"):
				# MathType.
				role = controlTypes.Role.MATH
			else:
				role = controlTypes.Role.EMBEDDEDOBJECT
		else:
			fieldType = int(field.pop("wdFieldType", -1))
			if fieldType != -1:
				role = wdFieldTypesToNVDARoles.get(fieldType, controlTypes.Role.UNKNOWN)
				if fieldType == wdFieldFormCheckBox and int(field.get("wdFieldResult", "0")) > 0:
					field["states"] = set([controlTypes.State.CHECKED])  # noqa: C405
				elif fieldType == wdFieldFormDropDown:
					field["value"] = field.get("wdFieldResult", None)
			fieldStatusText = field.pop("wdFieldStatusText", None)
			if fieldStatusText:
				field["name"] = fieldStatusText
				field["alwaysReportName"] = True
			else:
				fieldType = int(field.get("wdContentControlType", -1))
				if fieldType != -1:
					role = wdContentControlTypesToNVDARoles.get(fieldType, controlTypes.Role.UNKNOWN)
					if role == controlTypes.Role.CHECKBOX:
						fieldChecked = bool(int(field.get("wdContentControlChecked", "0")))
						if fieldChecked:
							field["states"] = set([controlTypes.State.CHECKED])  # noqa: C405
					fieldTitle = field.get("wdContentControlTitle", None)
					if fieldTitle:
						field["name"] = fieldTitle
						field["alwaysReportName"] = True
		if role is not None:
			field["role"] = role
		if role == controlTypes.Role.TABLE and field.get("longdescription"):
			field["states"] = set([controlTypes.State.HASLONGDESC])  # noqa: C405
		storyType = int(field.pop("wdStoryType", 0))
		if storyType:
			name = storyTypeLocalizedLabels.get(storyType, None)
			if name:
				field["name"] = name
				field["alwaysReportName"] = True
				field["role"] = controlTypes.Role.FRAME
		if field.pop("collapsedState", None) == "true":
			if "states" not in field:
				field["states"] = set()
			field["states"].add(controlTypes.State.COLLAPSED)
		newField = LazyControlField_RowAndColumnHeaderText(self)
		newField.update(field)
		return newField

	def _normalizeFormatField(self, field, extraDetail=False):
		lineSpacingRule = field.pop("wdLineSpacingRule", None)
		lineSpacingVal = field.pop("wdLineSpacing", None)
		if lineSpacingRule is not None:
			lineSpacingRule = int(lineSpacingRule)
			if lineSpacingRule == wdLineSpaceSingle:
				# Translators: single line spacing
				field["line-spacing"] = pgettext("line spacing value", "single")
			elif lineSpacingRule == wdLineSpaceDouble:
				# Translators: double line spacing
				field["line-spacing"] = pgettext("line spacing value", "double")
			elif lineSpacingRule == wdLineSpace1pt5:
				# Translators:  line spacing of 1.5 lines
				field["line-spacing"] = pgettext("line spacing value", "1.5 lines")
			elif lineSpacingRule == wdLineSpaceExactly:
				field["line-spacing"] = pgettext(
					"line spacing value",
					# Translators: line spacing of exactly x point
					"exactly {space:.1f} pt",
				).format(space=float(lineSpacingVal))
			elif lineSpacingRule == wdLineSpaceAtLeast:
				# Translators: line spacing of at least x point
				field["line-spacing"] = pgettext("line spacing value", "at least %.1f pt") % float(
					lineSpacingVal,
				)
			elif lineSpacingRule == wdLineSpaceMultiple:
				multiLineSpacingVal = float(lineSpacingVal) / 12.0

				field["line-spacing"] = (
					npgettext(
						"line spacing value",
						# Translators: line spacing of x lines
						"%.1f line",
						"%.1f lines",
						multiLineSpacingVal,
					)
					% multiLineSpacingVal
				)
		revisionType = int(field.pop("wdRevisionType", 0))
		if revisionType == wdRevisionInsert:
			field["revision-insertion"] = True
		elif revisionType == wdRevisionDelete:
			field["revision-deletion"] = True
		elif revisionType:
			revisionLabel = wdRevisionTypeLabels.get(revisionType, None)
			if revisionLabel:
				field["revision"] = revisionLabel
		textPosition = field.pop("text-position", TextPosition.BASELINE)
		field["text-position"] = TextPosition(textPosition)
		color = field.pop("color", None)
		if color is not None:
			field["color"] = self.obj.winwordColorToNVDAColor(int(color))
		bgColor = field.pop("background-color", None)
		if bgColor is not None:
			field["background-color"] = self.obj.winwordColorToNVDAColor(int(bgColor))
		hlColorIndex = field.pop("highlight-color-index", None)
		if hlColorIndex is not None:
			hlColor = None
			try:
				val = _colorIndexToColor[int(hlColorIndex)]
				hlColor = self.obj.winwordColorToNVDAColor(val)
			except KeyError, ValueError:
				log.debugWarning("highlight color error", exc_info=True)
			if hlColor is not None:
				field["highlight-color"] = hlColor
		try:
			languageId = int(field.pop("wdLanguageId", 0))
			if languageId:
				field["language"] = languageHandler.windowsLCIDToLocaleName(languageId)
		except:  # noqa: E722
			log.debugWarning("language error", exc_info=True)
		for x in ("first-line-indent", "left-indent", "right-indent", "hanging-indent"):
			v = field.get(x)
			if not v:
				continue
			v = float(v)
			if abs(v) < 0.001:
				v = None
			else:
				v = self.obj.getLocalizedMeasurementTextForPointSize(v)
			field[x] = v
		bullet = field.get("line-prefix")
		if bullet and len(bullet) == 1:
			field["line-prefix"] = mapPUAToUnicode.get(bullet, bullet)
		fontSize = field.get("font-size")
		if fontSize is not None:
			# Translators: Abbreviation for points, a measurement of font size.
			field["font-size"] = pgettext("font size", "%s pt") % fontSize
		textAlign = field.pop("text-align", None)
		if textAlign:
			field["text-align"] = TextAlign(textAlign)
		return field

	def expand(self, unit):
		unit = self._resolveReadingChunkUnit(unit)
		if unit == textInfos.UNIT_LINE:
			try:
				if self._rangeObj.tables.count > 0 and self._rangeObj.cells.count == 0:
					unit = textInfos.UNIT_CHARACTER
			except COMError:
				pass
		if unit == textInfos.UNIT_LINE:
			self._expandToLineAtCaret()
		elif unit == textInfos.UNIT_CHARACTER:
			self._rangeObj.moveEnd(wdCharacter, 1)
		elif unit in NVDAUnitsToWordUnits:
			self._rangeObj.Expand(NVDAUnitsToWordUnits[unit])
		else:
			raise NotImplementedError("unit: %s" % unit)  # noqa: UP031

	def compareEndPoints(self, other, which):
		if which == "startToStart":
			diff = self._rangeObj.Start - other._rangeObj.Start
		elif which == "startToEnd":
			diff = self._rangeObj.Start - other._rangeObj.End
		elif which == "endToStart":
			diff = self._rangeObj.End - other._rangeObj.Start
		elif which == "endToEnd":
			diff = self._rangeObj.End - other._rangeObj.End
		else:
			raise ValueError("bad argument - which: %s" % which)  # noqa: UP031
		if diff < 0:
			diff = -1
		elif diff > 0:
			diff = 1
		return diff

	def setEndPoint(self, other, which):
		if which == "startToStart":
			self._rangeObj.Start = other._rangeObj.Start
		elif which == "startToEnd":
			self._rangeObj.Start = other._rangeObj.End
		elif which == "endToStart":
			self._rangeObj.End = other._rangeObj.Start
		elif which == "endToEnd":
			self._rangeObj.End = other._rangeObj.End
		else:
			raise ValueError("bad argument - which: %s" % which)  # noqa: UP031

	def _get_isCollapsed(self):
		if self._rangeObj.Start == self._rangeObj.End:  # noqa: SIM103
			return True
		else:
			return False

	def collapse(self, end=False):
		if end:
			oldEndOffset = self._rangeObj.end
		self._rangeObj.collapse(wdCollapseEnd if end else wdCollapseStart)
		if end:
			newEndOffset = self._rangeObj.end
			# the new endOffset should not have become smaller than the old endOffset, this could cause an infinite loop in
			# a case where you called move end then collapse until the size of the range is no longer being reduced.
			# For an example of this see sayAll (specifically readTextHelper_generator in sayAll.py)
			if newEndOffset < oldEndOffset:
				raise RuntimeError

	def copy(self):
		return WordDocumentTextInfo(self.obj, None, _rangeObj=self._rangeObj)

	def _get_text(self):
		text = self._rangeObj.text
		if not text:
			text = ""
		return text

	def _move(self, unit, direction, endPoint=None, _rangeObj=None):
		if not _rangeObj:
			_rangeObj = self._rangeObj
		unit = self._resolveReadingChunkUnit(unit)
		if unit in NVDAUnitsToWordUnits:
			unit = NVDAUnitsToWordUnits[unit]
		else:
			raise NotImplementedError("unit: %s" % unit)  # noqa: UP031
		if endPoint == "start":
			moveFunc = _rangeObj.MoveStart
		elif endPoint == "end":
			moveFunc = _rangeObj.MoveEnd
		else:
			moveFunc = _rangeObj.Move
		res = moveFunc(unit, direction)
		# units higher than character and word expand to contain the last text plus the insertion point offset in the document
		# However move from a character before will incorrectly move to this offset which makes move/expand contridictory to each other
		# Make sure that move fails if it lands on the final offset but the unit is bigger than character/word
		if (
			direction > 0
			and endPoint != "end"
			and unit not in (wdCharacter, wdWord)  # moving by units of line or more
			and (_rangeObj.start + 1)
			== self.obj.WinwordDocumentObject.range().end  # character after the range start is the end of the document range
		):
			return 0
		return res

	def move(self, unit, direction, endPoint=None):
		if unit != textInfos.UNIT_LINE:
			return self._move(unit, direction, endPoint)
		if direction == 0 or direction > 1 or direction < -1:
			raise NotImplementedError(
				"moving by line is only supported   collapsed and with a count of 1 or -1",
			)
		oldOffset = self._rangeObj.end if endPoint == "end" else self._rangeObj.start
		newOffset = ctypes.c_long()
		# Try moving by line making use of the selection temporarily
		res = NVDAHelper.localLib.nvdaInProcUtils_winword_moveByLine(
			self.obj.appModule.helperLocalBindingHandle,
			self.obj.documentWindowHandle,
			oldOffset,
			1 if direction < 0 else 0,
			ctypes.byref(newOffset),
		)
		if res == 0:
			res = direction
		newOffset = newOffset.value
		if direction < 0 and not endPoint and newOffset == oldOffset:
			# Moving backwards by line seemed to not move.
			# Therefore fallback to moving back a character, expanding to line and collapsing to start instead.
			self.move(textInfos.UNIT_CHARACTER, -1)
			self.expand(unit)
			self.collapse()
		elif direction > 0 and not endPoint and newOffset < oldOffset:
			# Moving forward by line seems to have wrapped back before the original position
			# This can happen in some tables with merged rows.
			# Try moving forward by cell, but if that fails, jump past the entire table.
			res = self.move(textInfos.UNIT_CELL, direction, endPoint)
			if res == 0:
				self.expand(textInfos.UNIT_TABLE)
				self.collapse(end=True)
		else:
			# the move by line using the selection succeeded. Therefore update this TextInfo's position.
			if not endPoint:
				self._rangeObj.setRange(newOffset, newOffset)
			elif endPoint == "start":
				self._rangeObj.start = newOffset
			elif endPoint == "end":
				self._rangeObj.end = newOffset
		return res

	def _get_bookmark(self):
		return textInfos.offsets.Offsets(self._rangeObj.Start, self._rangeObj.End)

	def _get_pointAtStart(self):
		left = ctypes.c_int()
		top = ctypes.c_int()
		width = ctypes.c_int()
		height = ctypes.c_int()
		try:
			self.obj.WinwordWindowObject.GetPoint(
				ctypes.byref(left),
				ctypes.byref(top),
				ctypes.byref(width),
				ctypes.byref(height),
				self._rangeObj,
			)
		except COMError:
			raise LookupError
		if not any((left.value, top.value, width.value, height.value)):
			raise LookupError
		return locationHelper.Point(left.value, top.value)

	def updateCaret(self):
		self.obj.WinwordWindowObject.ScrollIntoView(self._rangeObj)
		self.obj.WinwordSelectionObject.SetRange(self._rangeObj.Start, self._rangeObj.Start)

	def updateSelection(self):
		self.obj.WinwordWindowObject.ScrollIntoView(self._rangeObj)
		self.obj.WinwordSelectionObject.SetRange(self._rangeObj.Start, self._rangeObj.End)

	def getMathMl(self, field):
		try:
			import mathType
		except:  # noqa: E722
			raise LookupError("MathType not installed")
		rangeObj = self._rangeObj.Duplicate
		rangeObj.Start = int(field["shapeoffset"])
		obj = rangeObj.InlineShapes[0].OLEFormat
		try:
			return mathType.getMathMl(obj)
		except:  # noqa: E722
			log.debugWarning("Error fetching math with mathType", exc_info=True)
			raise LookupError("Couldn't get MathML from MathType")


class BrowseModeWordDocumentTextInfo(
	browseMode.BrowseModeDocumentTextInfo,
	treeInterceptorHandler.RootProxyTextInfo,
):
	def __init__(self, obj, position, _rangeObj=None):
		if isinstance(position, WordDocument):
			position = textInfos.POSITION_CARET
		super().__init__(obj, position, _rangeObj=_rangeObj)

	def _get_focusableNVDAObjectAtStart(self):
		return self.obj.rootNVDAObject


class WordDocumentTreeInterceptor(browseMode.BrowseModeDocumentTreeInterceptor):
	TextInfo = BrowseModeWordDocumentTextInfo
	_nativeAppSelectionMode = True

	def _activateLongDesc(self, controlField):
		longDesc = controlField.get("longdescription")
		# Translators: the title of the message dialog desplaying an MS Word table description.
		ui.browseableMessage(longDesc, _("Table description"))

	def _get_isAlive(self):
		return winUser.isWindow(self.rootNVDAObject.windowHandle)

	def __contains__(self, obj):
		return obj == self.rootNVDAObject

	def _get_ElementsListDialog(self):
		return ElementsListDialog

	def _iterHeadings(self, nodeType, direction, rangeObj, includeCurrent):
		neededLevel = int(nodeType[7:]) if len(nodeType) > 7 else 0
		isFirst = True
		while True:
			if not isFirst or includeCurrent:
				level = rangeObj.paragraphs[1].outlineLevel
				if (
					level
					and 0 < level < WdOutlineLevel.BODY_TEXT
					and (not neededLevel or neededLevel == level)
				):
					rangeObj.expand(wdParagraph)
					yield WordDocumentHeadingQuickNavItem(
						nodeType,
						self,
						BrowseModeWordDocumentTextInfo(self, None, _rangeObj=rangeObj),
						level,
					)
			isFirst = False
			if direction == "next":
				newRangeObj = rangeObj.gotoNext(wdGoToHeading)
				if not newRangeObj or newRangeObj.start <= rangeObj.start:
					break
			elif direction == "previous":
				newRangeObj = rangeObj.gotoPrevious(wdGoToHeading)
				if not newRangeObj or newRangeObj.start >= rangeObj.start:
					break
			rangeObj = newRangeObj

	def _iterNodesByType(self, nodeType, direction="next", pos=None):
		if pos:
			rangeObj = pos.innerTextInfo._rangeObj
		else:
			rangeObj = self.rootNVDAObject.WinwordDocumentObject.range(0, 0)
		includeCurrent = False if pos else True  # noqa: SIM211
		if nodeType == "link":
			return LinkWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
		elif nodeType == "annotation":
			comments = CommentWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
			revisions = RevisionWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
			return browseMode.mergeQuickNavItemIterators([comments, revisions], direction)
		elif nodeType in ("table", "container"):
			return TableWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
		elif nodeType == "error":
			return SpellingErrorWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
		elif nodeType == "reference":
			footnotes = FootnoteWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
			endnotes = EndnoteWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
			return browseMode.mergeQuickNavItemIterators([footnotes, endnotes], direction)
		elif nodeType == "graphic":
			return GraphicWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
		elif nodeType == "chart":
			return ChartWinWordCollectionQuicknavIterator(
				nodeType,
				self,
				direction,
				rangeObj,
				includeCurrent,
			).iterate()
		elif nodeType.startswith("heading"):
			return self._iterHeadings(nodeType, direction, rangeObj, includeCurrent)
		else:
			raise NotImplementedError

	def _activatePosition(self, info=None):
		if not info:
			info = self.makeTextInfo(textInfos.POSITION_CARET)
		info.activate()

	def script_nextRow(self, gesture):
		self.rootNVDAObject._moveInTable(row=True, forward=True)
		braille.handler.handleCaretMove(self)

	def script_previousRow(self, gesture):
		self.rootNVDAObject._moveInTable(row=True, forward=False)
		braille.handler.handleCaretMove(self)

	def script_nextColumn(self, gesture):
		self.rootNVDAObject._moveInTable(row=False, forward=True)
		braille.handler.handleCaretMove(self)

	def script_previousColumn(self, gesture):
		self.rootNVDAObject._moveInTable(row=False, forward=False)
		braille.handler.handleCaretMove(self)

	def _iterTextStyle(
		self,
		kind: str,
		direction: documentBase._Movement = documentBase._Movement.NEXT,
		pos: textInfos.TextInfo | None = None,
	) -> Generator[browseMode.TextInfoQuickNavItem]:
		raise NotImplementedError(
			"word textInfos are not supported due to multiple issues with them - #16569",
		)

	__gestures = {  # noqa: RUF012
		"kb:tab": "trapNonCommandGesture",
		"kb:shift+tab": "trapNonCommandGesture",
		"kb:control+alt+upArrow": "previousRow",
		"kb:control+alt+downArrow": "nextRow",
		"kb:control+alt+leftArrow": "previousColumn",
		"kb:control+alt+rightArrow": "nextColumn",
		# We want to fall back to MS Word's real page up and page down, rather than browseMode's faked 25 lines
		"kb:pageUp": None,
		"kb:pageDown": None,
		"kb:shift+pageUp": None,
		"kb:shift+pageDown": None,
	}


class WordDocument(Window, EditableTextBase):
	_supportsSentenceNavigation = True

	def winwordColorToNVDAColor(self, val):
		if val >= 0:
			# normal RGB value
			return colors.RGB.fromCOLORREF(val).name
		elif (val & 0xFFFFFFFF) == 0xFF000000:
			# Translators: the default (automatic) color in Microsoft Word
			return _("automatic color")
		elif ((val >> 28) & 0xF) == 0xD and ((val >> 16) & 0xFF) == 0x00:
			# An MS word color index Plus intencity
			# Made up of MS Word Theme Color index, hsv value ratio (MS Word darker percentage) and hsv saturation ratio (MS Word lighter percentage)
			# Info: http://www.wordarticles.com/Articles/Colours/2007.php#UIConsiderations
			saturationRatio = (val & 0xFF) / 255.0
			valueRatio = ((val >> 8) & 0xFF) / 255.0
			themeColorIndex = (val >> 24) & 0x0F
			# Convert the MS Word theme color index to an MS Office color scheme index
			schemeColorIndex = WdThemeColorIndexToMsoThemeColorSchemeIndex[themeColorIndex]
			# Lookup the  rgb value for the MS Office scheme color index based on the current theme
			colorref = self.WinwordDocumentObject.documentTheme.themeColorScheme(schemeColorIndex).rgb
			# Convert the rgb value to hsv and apply the saturation and value ratios
			rgb = tuple(x / 255.0 for x in colors.RGB.fromCOLORREF(colorref))
			hsv = colorsys.rgb_to_hsv(*rgb)
			hsv = (hsv[0], hsv[1] * saturationRatio, hsv[2] * valueRatio)
			rgb = colorsys.hsv_to_rgb(*hsv)
			name = colors.RGB(rgb[0] * 255, rgb[1] * 255, rgb[2] * 255).name
			return name
		else:
			raise ValueError(
				"Unknown color format %x %x %x %x"  # noqa: UP031
				% ((val >> 24) & 0xFF, (val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF),
			)

	def _get_WinwordVersion(self):
		if not hasattr(self, "_WinwordVersion"):
			self._WinwordVersion = float(self.WinwordApplicationObject.version)
		return self._WinwordVersion

	def _get_documentWindowHandle(self):
		return self.windowHandle

	def _get_WinwordWindowObject(self):
		if not getattr(self, "_WinwordWindowObject", None):
			try:
				pDispatch = oleacc.AccessibleObjectFromWindow(
					self.documentWindowHandle,
					winUser.OBJID_NATIVEOM,
					interface=comtypes.automation.IDispatch,
				)
			except OSError, COMError:
				log.debugWarning(
					"Could not get MS Word object model from window %s with class %s"  # noqa: UP031
					% (self.documentWindowHandle, winUser.getClassName(self.documentWindowHandle)),
					exc_info=True,
				)
				return None
			self._WinwordWindowObject = comtypes.client.dynamic.Dispatch(pDispatch)  # pyright: ignore[reportPrivateImportUsage]
		return self._WinwordWindowObject

	def _get_WinwordDocumentObject(self):
		if not getattr(self, "_WinwordDocumentObject", None):
			windowObject = self.WinwordWindowObject
			if not windowObject:
				return None
			self._WinwordDocumentObject = windowObject.document
		return self._WinwordDocumentObject

	def _get_WinwordApplicationObject(self):
		if not getattr(self, "_WinwordApplicationObject", None):
			self._WinwordApplicationObject = self.WinwordWindowObject.application
		return self._WinwordApplicationObject

	def _get_isOvertypeMode(self) -> bool | None:
		try:
			return bool(self.WinwordApplicationObject.options.overtype)
		except (COMError, AttributeError):
			log.debugWarning("Unable to get overtype mode from the Word object model", exc_info=True)
			return None

	def _get_WinwordSelectionObject(self):
		if not getattr(self, "_WinwordSelectionObject", None):
			windowObject = self.WinwordWindowObject
			if not windowObject:
				return None
			self._WinwordSelectionObject = windowObject.selection
		return self._WinwordSelectionObject

	def _WaitForValueChangeForAction(self, action, fetcher, timeout=0.15):
		oldVal = fetcher()
		action()
		startTime = curTime = time.time()
		curVal = fetcher()
		while curVal == oldVal and (curTime - startTime) < timeout:
			time.sleep(0.01)
			curVal = fetcher()
			curTime = time.time()
		return curVal

	@script(gesture="kb:control+b")
	def script_toggleBold(self, gesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail, or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor. For now, just let the gesture through and don't erport anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.font.bold,
		)
		if val:
			# Translators: a message when toggling formatting in Microsoft word
			ui.message(_("Bold on"))
		else:
			# Translators: a message when toggling formatting in Microsoft word
			ui.message(_("Bold off"))

	@script(gestures=["kb:control+i", "kb:control+shift+i"])
	def script_toggleItalic(self, gesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail, or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor. For now, just let the gesture through and don't erport anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.font.italic,
		)
		if val:
			# Translators: a message when toggling formatting in Microsoft word
			ui.message(_("Italic on"))
		else:
			# Translators: a message when toggling formatting in Microsoft word
			ui.message(_("Italic off"))

	@script(gestures=["kb:control+u", "kb:control+shift+u", "kb:control+shift+d"])
	def script_toggleUnderline(self, gesture: inputCore.InputGesture):
		if not self.WinwordSelectionObject:
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail,
			# or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor.
			# For now, just let the gesture through and don't report anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.font.underline,
		)
		if val != WdUnderline.NONE:
			try:
				style = WdUnderline(val).displayString
				if len(style) > 0:
					style += " "
				# Translators: a message when toggling formatting in Microsoft word
				ui.message(_("Underline {style}on").format(style=style))
			except ValueError:
				# In case an unlisted value is returned by Word Object model.
				# This may happen if the selection contains multiple underline styles and if the gesture has failed to
				# apply the underline style (e.g. too short timeout, gesture mismatch due to localization mismatch
				# between Word and NVDA, etc.)
				log.debugWarning(f"No underline value for {val}")
		else:
			# Translators: a message when toggling formatting in Microsoft word
			ui.message(_("Underline off"))

	@script(gesture="kb:control+shift+k")
	def script_toggleCaps(self, gesture: inputCore.InputGesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail,
			# or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor.
			# For now, just let the gesture through and don't report anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: (self.WinwordSelectionObject.font.allcaps, self.WinwordSelectionObject.font.smallcaps),
		)
		if val[0]:
			# Translators: a message when toggling formatting to 'all capital' in Microsoft word
			ui.message(_("All caps on"))
		elif val[1]:
			# Translators: a message when toggling formatting to 'small capital' in Microsoft word
			ui.message(_("Small caps on"))
		else:
			# Translators: a message when toggling formatting to 'No capital' in Microsoft word
			ui.message(_("Caps off"))

	@script(gesture="kb:shift+f3")
	def script_changeCase(self, gesture: inputCore.InputGesture):
		if (
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail,
			# or its within Windows Defender Application Guard.
			not self.WinwordSelectionObject
			# Or we do not want to apply the delay due in case of multipe repetition of the script.
			or scriptHandler.isScriptWaiting()
		):
			# Just let the gesture through and don't report anything.
			return gesture.send()

		def action():
			gesture.send()
			# The object model for the "case" property is not fully reliable when using switch case command. During
			# the switch, the "case" property quickly transitions through "lower case" or "no case", especially in
			# Outlook. Thus we artificially add an empirical delay after the gesture has been send and before the
			# first check.
			time.sleep(0.15)

		val = self._WaitForValueChangeForAction(
			action=action,
			fetcher=lambda: self.WinwordSelectionObject.Range.Case,
		)
		# Translators: a message when changing case in Microsoft Word
		ui.message(WdCharacterCase(val).displayString)

	@script(gestures=["kb:control+l", "kb:control+e", "kb:control+r", "kb:control+j"])
	def script_toggleAlignment(self, gesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail, or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor. For now, just let the gesture through and don't erport anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.paragraphFormat.alignment,
		)
		alignmentMessages = {
			# Translators: a an alignment in Microsoft Word
			wdAlignParagraphLeft: _("Left aligned"),
			# Translators: a an alignment in Microsoft Word
			wdAlignParagraphCenter: _("centered"),
			# Translators: a an alignment in Microsoft Word
			wdAlignParagraphRight: _("Right aligned"),
			# Translators: a an alignment in Microsoft Word
			wdAlignParagraphJustify: _("Justified"),
		}
		msg = alignmentMessages.get(val)
		if msg:
			ui.message(msg)

	@script(gestures=["kb:control+m", "kb:control+shift+m", "kb:control+t", "kb:control+shift+t"])
	def script_changeParagraphLeftIndent(self, gesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail,
			# or it's within Windows Defender Application Guard.
			# For now, just let the gesture through and don't report anything.
			return gesture.send()
		margin = self.WinwordDocumentObject.PageSetup.LeftMargin
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.paragraphFormat.LeftIndent,
		)
		msg = self.getLocalizedMeasurementTextForPointSize(margin + val)
		ui.message(msg)

	@script(gestures=["kb:control+=", "kb:control+shift+="])
	def script_toggleSuperscriptSubscript(self, gesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail, or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor. For now, just let the gesture through and don't erport anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: (
				self.WinwordSelectionObject.font.superscript,
				self.WinwordSelectionObject.font.subscript,
			),
		)
		if val[0]:
			# Translators: a message when toggling formatting in Microsoft word
			ui.message(_("Superscript"))
		elif val[1]:
			# Translators: a message when toggling formatting in Microsoft word
			ui.message(_("Subscript"))
		else:
			# Translators: a message when toggling formatting in Microsoft word
			ui.message(_("Baseline"))

	@script(gesture="kb:alt+shift+downArrow")
	def script_moveParagraphDown(self, gesture):
		oldBookmark = self.makeTextInfo(textInfos.POSITION_CARET).bookmark
		gesture.send()
		if self._hasCaretMoved(oldBookmark)[0]:
			info = self.makeTextInfo(textInfos.POSITION_SELECTION)
			info.collapse()
			info.move(textInfos.UNIT_PARAGRAPH, -1, endPoint="start")
			lastParaText = info.text.strip()
			if lastParaText:
				# Translators: a message reported when a paragraph is moved below another paragraph
				ui.message(_("Moved below %s") % lastParaText)
			else:
				# Translators: a message reported when a paragraph is moved below a blank paragraph
				ui.message(_("Moved below blank paragraph"))

	@script(gesture="kb:alt+shift+upArrow")
	def script_moveParagraphUp(self, gesture):
		oldBookmark = self.makeTextInfo(textInfos.POSITION_CARET).bookmark
		gesture.send()
		if self._hasCaretMoved(oldBookmark)[0]:
			info = self.makeTextInfo(textInfos.POSITION_SELECTION)
			info.collapse()
			info.move(textInfos.UNIT_PARAGRAPH, 1)
			info.expand(textInfos.UNIT_PARAGRAPH)
			lastParaText = info.text.strip()
			if lastParaText:
				# Translators: a message reported when a paragraph is moved above another paragraph
				ui.message(_("Moved above %s") % lastParaText)
			else:
				# Translators: a message reported when a paragraph is moved above a blank paragraph
				ui.message(_("Moved above blank paragraph"))

	@script(
		gestures=[
			"kb:alt+shift+rightArrow",
			"kb:alt+shift+leftArrow",
			"kb:control+shift+n",
			"kb:control+alt+1",
			"kb:control+alt+2",
			"kb:control+alt+3",
		],
	)
	def script_increaseDecreaseOutlineLevel(self, gesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail, or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor. For now, just let the gesture through and don't erport anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.paragraphFormat.outlineLevel,
		)
		style = self.WinwordSelectionObject.style.nameLocal
		ui.message(
			# Translators: the message when the outline level / style is changed in Microsoft word
			_("{styleName} style, outline level {outlineLevel}").format(styleName=style, outlineLevel=val),
		)

	@script(gestures=["kb:control+[", "kb:control+]", "kb:control+shift+,", "kb:control+shift+."])
	def script_increaseDecreaseFontSize(self, gesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail, or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor. For now, just let the gesture through and don't erport anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.font.size,
		)
		# Translators: a message when increasing or decreasing font size in Microsoft Word
		ui.message(_("{size:g} point font").format(size=val))

	@script(gesture="kb:control+shift+8")
	def script_toggleDisplayNonprintingCharacters(self, gesture):
		if not self.WinwordWindowObject:
			# We cannot fetch the Word object model, so we therefore cannot report the status change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail,
			# or it's within Windows Defender Application Guard.
			# In this case, just let the gesture through and don't report anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordWindowObject.ActivePane.View.ShowAll,
		)
		if val:
			# Translators: a message when toggling Display Nonprinting Characters in Microsoft word
			ui.message(_("Display nonprinting characters"))
		else:
			# Translators: a message when toggling Display Nonprinting Characters in Microsoft word
			ui.message(_("Hide nonprinting characters"))

	@script(gestures=["kb:tab", "kb:shift+tab"])
	def script_tab(self, gesture):
		"""
		A script for the tab key which:
		* if in a table, announces the newly selected cell or new cell where the caret is, or
		* If not in a table, announces the distance of the caret from the left edge of the document, and any remaining text on that line.
		"""
		gesture.send()
		self.reportTab()

	def reportTab(self):
		selectionObj = self.WinwordSelectionObject
		inTable = selectionObj.tables.count > 0 if selectionObj else False
		info = self.makeTextInfo(textInfos.POSITION_SELECTION)
		isCollapsed = info.isCollapsed
		if inTable and isCollapsed:
			info.expand(textInfos.UNIT_PARAGRAPH)
			isCollapsed = info.isCollapsed
		if not isCollapsed:
			speech.speakTextInfo(info, reason=controlTypes.OutputReason.FOCUS)
		braille.handler.handleCaretMove(self)
		if selectionObj and isCollapsed:
			offset = selectionObj.information(wdHorizontalPositionRelativeToPage)
			msg = self.getLocalizedMeasurementTextForPointSize(offset)
			ui.message(msg)
			if selectionObj.paragraphs[1].range.start == selectionObj.start:
				info.expand(textInfos.UNIT_LINE)
				speech.speakTextInfo(info, unit=textInfos.UNIT_LINE, reason=controlTypes.OutputReason.CARET)

	def getLocalizedMeasurementTextForPointSize(self, offset):
		options = self.WinwordApplicationObject.options
		useCharacterUnit = options.useCharacterUnit
		if useCharacterUnit:
			offset = offset / self.WinwordSelectionObject.font.size
			return ngettext(
				# Translators: a measurement in Microsoft Word
				"{offset:.3g} character",
				"{offset:.3g} characters",
				offset,
			).format(offset=offset)
		else:
			unit = options.measurementUnit
			if unit == wdInches:
				offset = offset / 72.0
				return ngettext(
					# Translators: a measurement in Microsoft Word
					"{offset:.3g} inch",
					"{offset:.3g} inches",
					offset,
				).format(offset=offset)
			elif unit == wdCentimeters:
				offset = offset / 28.35
				return ngettext(
					# Translators: a measurement in Microsoft Word
					"{offset:.3g} centimeter",
					"{offset:.3g} centimeters",
					offset,
				).format(offset=offset)
			elif unit == wdMillimeters:
				offset = offset / 2.835
				return ngettext(
					# Translators: a measurement in Microsoft Word
					"{offset:.3g} millimeter",
					"{offset:.3g} millimeters",
					offset,
				).format(offset=offset)
			elif unit == wdPoints:
				# Translators: a measurement in Microsoft Word (points)
				return _("{offset:.3g} pt").format(offset=offset)
			elif unit == wdPicas:
				offset = offset / 12.0
				return ngettext(
					# Translators: a measurement in Microsoft Word
					# See http://support.microsoft.com/kb/76388 for details.
					"{offset:.3g} pica",
					"{offset:.3g} picas",
					offset,
				).format(offset=offset)

	@script(gestures=["kb:control+1", "kb:control+2", "kb:control+5"])
	def script_changeLineSpacing(self, gesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail, or its within Windows Defender Application Guard.
			# Eventually UIA will have its own way of detecting format changes at the cursor. For now, just let the gesture through and don't erport anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.ParagraphFormat.LineSpacingRule,
		)
		if val == wdLineSpaceSingle:
			# Translators: a message when switching to single line spacing  in Microsoft word
			ui.message(_("Single line spacing"))
		elif val == wdLineSpaceDouble:
			# Translators: a message when switching to double line spacing  in Microsoft word
			ui.message(_("Double line spacing"))
		elif val == wdLineSpace1pt5:
			# Translators: a message when switching to 1.5 line spaceing  in Microsoft word
			ui.message(_("1.5 line spacing"))

	@script(gesture="kb:control+0")
	def script_changeParagraphSpacing(self, gesture: inputCore.InputGesture):
		if not self.WinwordSelectionObject:
			# We cannot fetch the Word object model, so we therefore cannot report the format change.
			# The object model may be unavailable because this is a pure UIA implementation such as Windows 10 Mail,
			# or it's within Windows Defender Application Guard.
			# In this case, just let the gesture through and don't report anything.
			return gesture.send()
		val = self._WaitForValueChangeForAction(
			lambda: gesture.send(),
			lambda: self.WinwordSelectionObject.ParagraphFormat.SpaceBefore,
		)
		# Translators: a message when toggling paragraph spacing in Microsoft word
		ui.message(_("{val:g} pt space before paragraph").format(val=val))

	@script(
		gestures=(
			"kb:alt+home",
			"kb:alt+end",
			"kb:alt+pageUp",
			"kb:alt+pageDown",
		),
	)
	def script_caret_moveByCell(self, gesture: inputCore.InputGesture) -> None:
		info = self.makeTextInfo(textInfos.POSITION_SELECTION)
		inTable = self._inTable(info)
		if not inTable:
			gesture.send()
			return
		oldSelection = info.start, info.end
		gesture.send()
		start = time.time()
		retryInterval = 0.01
		maxTimeout = 0.15
		elapsed = 0
		while True:
			if scriptHandler.isScriptWaiting():
				# Prevent lag if keys are pressed rapidly
				return
			info = self.makeTextInfo(textInfos.POSITION_SELECTION)
			newSelection = info.start, info.end
			if newSelection != oldSelection:
				elapsed = time.time() - start
				log.debug(f"Detected new selection after {elapsed} sec")
				break
			elapsed = time.time() - start
			if elapsed >= maxTimeout:
				log.debug(f"Canceled detecting new selection after {elapsed} sec")
				break
			time.sleep(retryInterval)
		info.expand(textInfos.UNIT_CELL)
		speech.speakTextInfo(info, reason=controlTypes.OutputReason.FOCUS)
		braille.handler.handleCaretMove(self)

	def initOverlayClass(self):
		if isinstance(self, EditableTextWithoutAutoSelectDetection):
			self.bindGesture("kb:alt+shift+home", "caret_changeSelection")
			self.bindGesture("kb:alt+shift+end", "caret_changeSelection")
			self.bindGesture("kb:alt+shift+pageUp", "caret_changeSelection")
			self.bindGesture("kb:alt+shift+pageDown", "caret_changeSelection")
			self.bindGesture("kb:f8", "caret_changeSelection")
			self.bindGesture("kb:shift+f8", "caret_changeSelection")

	__gestures = {  # noqa: RUF012
		"kb:insert": "reportOvertypeMode",
		"kb:numpadInsert": "reportOvertypeMode",
		"kb:control+pageUp": "caret_moveByLine",
		"kb:control+pageDown": "caret_moveByLine",
	}


class WordDocument_WwN(WordDocument):
	def _get_documentWindowHandle(self):
		w = NVDAHelper.localLib.findWindowWithClassInThread(self.windowThreadID, "_WwG", True)
		if not w:
			log.debugWarning("Could not find window for class _WwG in thread.")
			w = super().documentWindowHandle
		return w

	def _get_WinwordWindowObject(self):
		window = super().WinwordWindowObject
		if not window:
			return None
		try:
			return window.application.activeWindow.activePane
		except COMError:
			log.debugWarning("Unable to get activePane")
			return window.application.windows[1].activePane

	__gestures = {  # noqa: RUF012
		"kb:tab": None,
		"kb:shift+tab": None,
	}


class ElementsListDialog(browseMode.ElementsListDialog):
	ELEMENT_TYPES = (
		browseMode.ElementsListDialog.ELEMENT_TYPES[0],
		browseMode.ElementsListDialog.ELEMENT_TYPES[1],
		# Translators: The label of a radio button to select the type of element
		# in the browse mode Elements List dialog.
		("annotation", _("&Annotations")),
		# Translators: The label of a radio button to select the type of element
		# in the browse mode Elements List dialog.
		("chart", _("&Charts")),
		# Translators: The label of a radio button to select the type of element
		# in the browse mode Elements List dialog.
		("error", _("&Errors")),
		# Translators: The label of a radio button to select the type of element
		# in the browse mode Elements List dialog.
		("reference", _("&References")),
	)
