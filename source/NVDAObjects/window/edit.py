# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2006-2026 NV Access Limited, Babbage B.V., Cyrille Bougot, Leonard de Ruijter, Wang Chong
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

import ctypes
from collections.abc import Generator
from typing import Any

import api
import colors
import comInterfaces.tom
import comtypes.client.dynamic
import config
import controlTypes
import eventHandler
import languageHandler
import locationHelper
import NVDAHelper.localLib
import oleacc
import textInfos
import textInfos.offsets
import textUtils
import watchdog
import winKernel
import winUser
from comtypes import BSTR, COMError  # pyright: ignore[reportPrivateImportUsage]
from controlTypes import TextAlign, TextPosition
from logHandler import log
from textUtils.segFlag import CharSegFlag, WordSegFlag
from winAPI.winUser.constants import SysColorIndex
from winAPI.winUser.functions import GetSysColor

from ..behaviors import EditableTextWithAutoSelectDetection
from . import Window

selOffsetsAtLastCaretEvent = None

TA_BOTTOM = 8

# Rich edit messages
EM_EXGETSEL = winUser.WM_USER + 52
EM_EXLINEFROMCHAR = winUser.WM_USER + 54
EM_EXSETSEL = winUser.WM_USER + 55
EM_GETCHARFORMAT = winUser.WM_USER + 58
EM_GETPARAFORMAT = winUser.WM_USER + 61
EM_GETTEXTRANGE = winUser.WM_USER + 75
EM_FINDWORDBREAK = winUser.WM_USER + 76
# Rich edit 2.0 messages
EM_GETTEXTEX = winUser.WM_USER + 94
EM_GETTEXTLENGTHEX = winUser.WM_USER + 95
# Rich edit 4.0 messages
EM_GETPAGE = winUser.WM_USER + 228

LF_FACESIZE = 32

_maxListKind = 32
"""The highest kind of list in the low word of ``ITextPara.ListType``; higher values are a bullet character.

.. seealso::
	https://learn.microsoft.com/en-us/windows/win32/api/tom/nf-tom-itextpara-getlisttype
"""

# structures


class PointLStruct(ctypes.Structure):
	_fields_ = [
		("x", ctypes.c_long),
		("y", ctypes.c_long),
	]


class CharRangeStruct(ctypes.Structure):
	_fields_ = [
		("cpMin", ctypes.c_long),
		("cpMax", ctypes.c_long),
	]


class TextRangeStruct(ctypes.Structure):
	_fields_ = [
		("chrg", CharRangeStruct),
		("lpstrText", ctypes.c_char_p),
	]


CFM_LINK = 0x20
CFE_AUTOBACKCOLOR = 0x4000000
CFE_AUTOCOLOR = 0x40000000
CFE_BOLD = 1
CFE_ITALIC = 2
CFE_UNDERLINE = 4
CFE_STRIKEOUT = 8
CFE_PROTECTED = 16
CFE_SUBSCRIPT = 0x00010000  # Superscript and subscript are
CFE_SUPERSCRIPT = 0x00020000  # mutually exclusive

SCF_SELECTION = 0x1


class CharFormat2WStruct(ctypes.Structure):
	_fields_ = [
		("cbSize", ctypes.c_uint),
		("dwMask", ctypes.wintypes.DWORD),
		("dwEffects", ctypes.wintypes.DWORD),
		("yHeight", ctypes.c_long),
		("yOffset", ctypes.c_long),
		("crTextColor", ctypes.wintypes.COLORREF),
		("bCharSet", ctypes.c_byte),
		("bPitchAndFamily", ctypes.c_byte),
		("szFaceName", ctypes.c_wchar * LF_FACESIZE),
		("wWeight", ctypes.wintypes.WORD),
		("sSpacing", ctypes.c_short),
		("crBackColor", ctypes.wintypes.COLORREF),
		("lcid", ctypes.wintypes.LCID),
		("dwReserved", ctypes.wintypes.DWORD),
		("sStyle", ctypes.c_short),
		("wKerning", ctypes.wintypes.WORD),
		("bUnderlineType", ctypes.c_byte),
		("bAnimation", ctypes.c_byte),
		("bRevAuthor", ctypes.c_byte),
		("bReserved1", ctypes.c_byte),
	]


class CharFormat2AStruct(ctypes.Structure):
	_fields_ = CharFormat2WStruct._fields_[:]
	_fields_[8] = ("szFaceName", ctypes.c_char * LF_FACESIZE)


class getTextExStruct(ctypes.Structure):
	_fields_ = [
		("cb", ctypes.wintypes.DWORD),
		("flags", ctypes.wintypes.DWORD),
		("codepage", ctypes.c_uint),
		("lpDefaultChar", ctypes.wintypes.LPCSTR),
		("lpUsedDefChar", ctypes.c_void_p),
	]


class getTextLengthExStruct(ctypes.Structure):
	"""
	For documentation, see:
	https://docs.microsoft.com/en-us/windows/desktop/api/richedit/ns-richedit-_gettextlengthex
	"""

	_fields_ = [
		("flags", ctypes.wintypes.DWORD),
		("codepage", ctypes.c_uint),
	]


# getTextEx flags
GT_DEFAULT = 0
GT_USECRLF = 1
GT_SELECTION = 2
GT_RAWTEXT = 4
GT_NOHIDDENTEXT = 8

# getTextLengthEx flags
GTL_DEFAULT = 0
GTL_USECRLF = 1
GTL_PRECISE = 2
GTL_CLOSE = 4
GTL_NUMCHARS = 8
GTL_NUMBYTES = 16

# findWordbreak constants
WB_CLASSIFY = 3
WB_MOVEWORDLEFT = 4
WB_MOVEWORDRIGHT = 5
WB_LEFTBREAK = 6
WB_RIGHTBREAK = 7


class EditTextInfo(textInfos.offsets.OffsetsTextInfo):
	# Override segFlags to enforce use of Uniscribe
	charSegFlag = CharSegFlag.UNISCRIBE

	@property
	def wordSegFlag(self) -> WordSegFlag:
		return WordSegFlag.UNISCRIBE

	def _getPointFromOffset(self, offset):
		if self.obj.editAPIVersion == 1 or self.obj.editAPIVersion >= 3:
			processHandle = self.obj.processHandle
			internalP = winKernel.virtualAllocEx(
				processHandle,
				None,
				ctypes.sizeof(PointLStruct),
				winKernel.MEM_COMMIT,
				winKernel.PAGE_READWRITE,
			)
			try:
				p = PointLStruct(0, 0)
				winKernel.writeProcessMemory(
					processHandle,
					internalP,
					ctypes.byref(p),
					ctypes.sizeof(p),
					None,
				)
				watchdog.cancellableSendMessage(
					self.obj.windowHandle,
					winUser.EM_POSFROMCHAR,
					internalP,
					offset,
				)
				winKernel.readProcessMemory(processHandle, internalP, ctypes.byref(p), ctypes.sizeof(p), None)
			finally:
				winKernel.virtualFreeEx(processHandle, internalP, 0, winKernel.MEM_RELEASE)
			point = locationHelper.Point(p.x, p.y)
		else:
			res = watchdog.cancellableSendMessage(self.obj.windowHandle, winUser.EM_POSFROMCHAR, offset, None)
			point = locationHelper.Point(winUser.GET_X_LPARAM(res), winUser.GET_Y_LPARAM(res))
		# A returned coordinate can be a negative value if
		# the specified character is not displayed in the edit control's client area.
		# If the specified index is greater than the index of the last character in the control,
		# the control returns -1.
		if point.x < 0 or point.y < 0:
			raise LookupError(
				"Point with client coordinates x=%d, y=%d not within client area of object"  # noqa: UP031
				% (point.x, point.y),
			)
		return point.toScreen(self.obj.windowHandle)

	def _getOffsetFromPoint(self, x, y):
		x, y = winUser.ScreenToClient(self.obj.windowHandle, x, y)
		if self.obj.editAPIVersion >= 1:
			processHandle = self.obj.processHandle
			internalP = winKernel.virtualAllocEx(
				processHandle,
				None,
				ctypes.sizeof(PointLStruct),
				winKernel.MEM_COMMIT,
				winKernel.PAGE_READWRITE,
			)
			try:
				p = PointLStruct(x, y)
				winKernel.writeProcessMemory(
					processHandle,
					internalP,
					ctypes.byref(p),
					ctypes.sizeof(p),
					None,
				)
				offset = watchdog.cancellableSendMessage(
					self.obj.windowHandle,
					winUser.EM_CHARFROMPOS,
					0,
					internalP,
				)
			finally:
				winKernel.virtualFreeEx(processHandle, internalP, 0, winKernel.MEM_RELEASE)
		else:
			p = x + (y << 16)
			res = watchdog.cancellableSendMessage(self.obj.windowHandle, winUser.EM_CHARFROMPOS, 0, p)
			offset = winUser.LOWORD(res)
			lineNum = winUser.HIWORD(res)
			if offset == 0xFFFF and lineNum == 0xFFFF:
				raise LookupError("Point outside client area")
			if self._getStoryLength() > 0xFFFF:
				# Returned offsets are 16 bits, therefore for large documents, we need to make sure that the correct offset is returned.
				# We can calculate this by using the start offset of the line with the retrieved line number.
				lineStart = watchdog.cancellableSendMessage(
					self.obj.windowHandle,
					winUser.EM_LINEINDEX,
					lineNum,
					0,
				)
				# Get the last 16 bits of the line number
				lineStart16 = lineStart & 0xFFFF
				if lineStart16 > offset:
					# There are cases where the last 16 bits of the line start are greater than the
					# 16 bits offset. For example, this happens when the line start offset is 65534 (0xFFFE)
					# and the offset we need ought to be 65537 (0x10001), which is a 17 bits number
					# In that case, add 0x10000 to the offset, which will make the eventual formula return the correct offset,
					# unless a line has more than 65535 characters, in which case we can't get a reliable offset.
					offset += 0x10000
				offset = (offset - lineStart16) + lineStart
		return offset

	def _getCharFormat(self, offset):
		oldSel = self._getSelectionOffsets()
		if oldSel != (offset, offset + 1):
			self._setSelectionOffsets(offset, offset + 1)
		if self.obj.isWindowUnicode:
			charFormatStruct = CharFormat2WStruct
		else:
			charFormatStruct = CharFormat2AStruct
		charFormat = charFormatStruct()
		charFormat.cbSize = ctypes.sizeof(charFormatStruct)
		processHandle = self.obj.processHandle
		internalCharFormat = winKernel.virtualAllocEx(
			processHandle,
			None,
			ctypes.sizeof(charFormat),
			winKernel.MEM_COMMIT,
			winKernel.PAGE_READWRITE,
		)
		try:
			winKernel.writeProcessMemory(
				processHandle,
				internalCharFormat,
				ctypes.byref(charFormat),
				ctypes.sizeof(charFormat),
				None,
			)
			watchdog.cancellableSendMessage(
				self.obj.windowHandle,
				EM_GETCHARFORMAT,
				SCF_SELECTION,
				internalCharFormat,
			)
			winKernel.readProcessMemory(
				processHandle,
				internalCharFormat,
				ctypes.byref(charFormat),
				ctypes.sizeof(charFormat),
				None,
			)
		finally:
			winKernel.virtualFreeEx(processHandle, internalCharFormat, 0, winKernel.MEM_RELEASE)
		if oldSel != (offset, offset + 1):
			self._setSelectionOffsets(oldSel[0], oldSel[1])
		return charFormat

	# C901 '_getFormatFieldAndOffsets' is too complex
	# Note: when working on _getFormatFieldAndOffsets look for opportunities to simplify
	# and move logic out into smaller helper functions.
	def _getFormatFieldAndOffsets(self, offset, formatConfig, calculateOffsets=True):
		# Basic edit fields do not support formatting at all.
		# Formatting for unidentified edit fields is ignored.
		# Note that unidentified rich edit fields will most likely use L{ITextDocumentTextInfo}.
		if self.obj.editAPIVersion < 1:
			return super()._getFormatFieldAndOffsets(
				offset,
				formatConfig,
				calculateOffsets=calculateOffsets,
			)
		if calculateOffsets:
			startOffset, endOffset = self._getWordOffsets(offset)
		else:
			startOffset, endOffset = self._startOffset, self._endOffset
		formatField = textInfos.FormatField()
		charFormat = None
		if formatConfig["reportFontName"]:
			if charFormat is None:
				charFormat = self._getCharFormat(offset)
			formatField["font-name"] = charFormat.szFaceName
		if formatConfig["reportFontSize"]:
			if charFormat is None:
				charFormat = self._getCharFormat(offset)
			# Font size is supposed to be an integral value
			fontSize = charFormat.yHeight // 20
			# Translators: Abbreviation for points, a measurement of font size.
			formatField["font-size"] = pgettext("font size", "%s pt") % fontSize
		if formatConfig["fontAttributeReporting"]:
			if charFormat is None:
				charFormat = self._getCharFormat(offset)
			formatField["bold"] = bool(charFormat.dwEffects & CFE_BOLD)
			formatField["italic"] = bool(charFormat.dwEffects & CFE_ITALIC)
			formatField["underline"] = bool(charFormat.dwEffects & CFE_UNDERLINE)
			formatField["strikethrough"] = bool(charFormat.dwEffects & CFE_STRIKEOUT)
		if formatConfig["reportSuperscriptsAndSubscripts"]:
			if charFormat is None:
				charFormat = self._getCharFormat(offset)
			if charFormat.dwEffects & CFE_SUBSCRIPT:
				formatField["text-position"] = TextPosition.SUBSCRIPT
			elif charFormat.dwEffects & CFE_SUPERSCRIPT:
				formatField["text-position"] = TextPosition.SUPERSCRIPT
			else:
				formatField["text-position"] = TextPosition.BASELINE
		if formatConfig["reportColor"]:
			if charFormat is None:
				charFormat = self._getCharFormat(offset)
			self._setFormatFieldColor(charFormat, formatField)
		if formatConfig["reportLineNumber"]:
			formatField["line-number"] = self._getLineNumFromOffset(offset) + 1
		if formatConfig["reportLinks"]:
			if charFormat is None:
				charFormat = self._getCharFormat(offset)
			formatField["link"] = bool(charFormat.dwEffects & CFM_LINK)
		return formatField, (startOffset, endOffset)

	def _setFormatFieldColor(
		self,
		charFormat: CharFormat2AStruct | CharFormat2WStruct,
		formatField: textInfos.FormatField,
	) -> None:
		if charFormat.dwEffects & CFE_AUTOCOLOR:
			rgb = GetSysColor(SysColorIndex.WINDOW_TEXT)
			# Translators: The text color as reported in Wordpad (Automatic) or NVDA log viewer.
			formatField["color"] = _("{color} (default color)").format(
				color=colors.RGB.fromCOLORREF(rgb).name,
			)
		else:
			rgb = charFormat.crTextColor
			formatField["color"] = colors.RGB.fromCOLORREF(rgb)
		if charFormat.dwEffects & CFE_AUTOBACKCOLOR:
			rgb = GetSysColor(SysColorIndex.WINDOW)
			# Translators: The background color as reported in Wordpad (Automatic) or NVDA log viewer.
			formatField["background-color"] = _("{color} (default color)").format(
				color=colors.RGB.fromCOLORREF(rgb).name,
			)
		else:
			rgb = charFormat.crBackColor
			formatField["background-color"] = colors.RGB.fromCOLORREF(rgb)

	def _getSelectionOffsets(self):
		if self.obj.editAPIVersion >= 1:
			charRange = CharRangeStruct()
			processHandle = self.obj.processHandle
			internalCharRange = winKernel.virtualAllocEx(
				processHandle,
				None,
				ctypes.sizeof(charRange),
				winKernel.MEM_COMMIT,
				winKernel.PAGE_READWRITE,
			)
			try:
				watchdog.cancellableSendMessage(self.obj.windowHandle, EM_EXGETSEL, 0, internalCharRange)
				winKernel.readProcessMemory(
					processHandle,
					internalCharRange,
					ctypes.byref(charRange),
					ctypes.sizeof(charRange),
					None,
				)
			finally:
				winKernel.virtualFreeEx(processHandle, internalCharRange, 0, winKernel.MEM_RELEASE)
			return (charRange.cpMin, charRange.cpMax)
		else:
			start = ctypes.c_uint()
			end = ctypes.c_uint()
			watchdog.cancellableSendMessage(
				self.obj.windowHandle,
				winUser.EM_GETSEL,
				ctypes.byref(start),
				ctypes.byref(end),
			)
			return start.value, end.value

	def _setSelectionOffsets(self, start, end):
		if self.obj.editAPIVersion >= 1:
			charRange = CharRangeStruct()
			charRange.cpMin = start
			charRange.cpMax = end
			processHandle = self.obj.processHandle
			internalCharRange = winKernel.virtualAllocEx(
				processHandle,
				None,
				ctypes.sizeof(charRange),
				winKernel.MEM_COMMIT,
				winKernel.PAGE_READWRITE,
			)
			try:
				winKernel.writeProcessMemory(
					processHandle,
					internalCharRange,
					ctypes.byref(charRange),
					ctypes.sizeof(charRange),
					None,
				)
				watchdog.cancellableSendMessage(self.obj.windowHandle, EM_EXSETSEL, 0, internalCharRange)
			finally:
				winKernel.virtualFreeEx(processHandle, internalCharRange, 0, winKernel.MEM_RELEASE)
		else:
			watchdog.cancellableSendMessage(self.obj.windowHandle, winUser.EM_SETSEL, start, end)
		# Make sure the Window is always scrolled to the caret
		watchdog.cancellableSendMessage(self.obj.windowHandle, winUser.EM_SCROLLCARET, 0, 0)

	def _getCaretOffset(self):
		return self._getSelectionOffsets()[0]

	def _setCaretOffset(self, offset):
		return self._setSelectionOffsets(offset, offset)

	def _getStoryText(self):
		if controlTypes.State.PROTECTED in self.obj.states:
			return "*" * self._getStoryLength()
		return self.obj.windowText

	def _getStoryLength(self):
		if self.obj.editAPIVersion >= 2:
			info = getTextLengthExStruct()
			info.flags = GTL_NUMCHARS
			if self.obj.isWindowUnicode:
				info.codepage = 1200
			else:
				info.codepage = 0
			processHandle = self.obj.processHandle
			internalInfo = winKernel.virtualAllocEx(
				processHandle,
				None,
				ctypes.sizeof(info),
				winKernel.MEM_COMMIT,
				winKernel.PAGE_READWRITE,
			)
			try:
				winKernel.writeProcessMemory(
					processHandle,
					internalInfo,
					ctypes.byref(info),
					ctypes.sizeof(info),
					None,
				)
				textLen = watchdog.cancellableSendMessage(
					self.obj.windowHandle,
					EM_GETTEXTLENGTHEX,
					internalInfo,
					0,
				)
			finally:
				winKernel.virtualFreeEx(processHandle, internalInfo, 0, winKernel.MEM_RELEASE)
			return textLen
		else:
			# ForWM_GETTEXTLENGTH documentation, see
			# https://docs.microsoft.com/en-us/windows/desktop/winmsg/wm-gettextlength
			# It determines the length, in characters, of the text associated with a window.
			return watchdog.cancellableSendMessage(self.obj.windowHandle, winUser.WM_GETTEXTLENGTH, 0, 0)

	def _getLineCount(self):
		return self.obj.windowTextLineCount

	def _getTextRange(self, start, end):
		if self.obj.editAPIVersion >= 2:
			# Calculate a buffer size that is twice the size of the text range and a NULL terminating character.
			# As unicode characters are two bytes in size,
			# this ensures that our buffer can hold both ANSI and unicode character strings.
			bufLen = ((end - start) + 1) * 2
			# Even though this can return unicode text, we use the ANSI version of the structure.
			# Using the unicode structure isn't strictly necessary and saves us some confusion
			textRange = TextRangeStruct()
			textRange.chrg.cpMin = start
			textRange.chrg.cpMax = end
			processHandle = self.obj.processHandle
			internalBuf = winKernel.virtualAllocEx(
				processHandle,
				None,
				bufLen,
				winKernel.MEM_COMMIT,
				winKernel.PAGE_READWRITE,
			)
			try:
				textRange.lpstrText = internalBuf
				internalTextRange = winKernel.virtualAllocEx(
					processHandle,
					None,
					ctypes.sizeof(textRange),
					winKernel.MEM_COMMIT,
					winKernel.PAGE_READWRITE,
				)
				try:
					winKernel.writeProcessMemory(
						processHandle,
						internalTextRange,
						ctypes.byref(textRange),
						ctypes.sizeof(textRange),
						None,
					)
					# EM_GETTEXTRANGE returns the number of characters copied,
					# not including the terminating null character.
					# See https://docs.microsoft.com/en-us/windows/desktop/controls/em-gettextrange
					numChars = watchdog.cancellableSendMessage(
						self.obj.windowHandle,
						EM_GETTEXTRANGE,
						0,
						internalTextRange,
					)
				finally:
					winKernel.virtualFreeEx(processHandle, internalTextRange, 0, winKernel.MEM_RELEASE)
				buf = ctypes.create_string_buffer(bufLen)
				# Copy the text in the text range to our own buffer.
				winKernel.readProcessMemory(processHandle, internalBuf, buf, bufLen, None)
			finally:
				winKernel.virtualFreeEx(processHandle, internalBuf, 0, winKernel.MEM_RELEASE)
			# Find out which encoding to use to decode the bytes in the buffer.
			if (
				# The window is unicode, the text range contains multi byte characters.
				self.obj.isWindowUnicode
			):
				encoding = textUtils.WCHAR_ENCODING
			else:
				# De encoding will be determined by L{textUtils.getTextFromRawBytes}
				encoding = None
			text = textUtils.getTextFromRawBytes(buf.raw, numChars, encoding)
			# #4095: Some protected richEdit controls do not hide their password characters.
			# We do this specifically.
			# Note that protected standard edit controls get characters hidden in _getStoryText.
			if text and controlTypes.State.PROTECTED in self.obj.states:
				text = "*" * len(text)
		else:
			text = super()._getTextRange(start, end)
		return text

	def _getWordOffsets(self, offset):
		if self.obj.editAPIVersion >= 2:
			start = watchdog.cancellableSendMessage(
				self.obj.windowHandle,
				EM_FINDWORDBREAK,
				WB_MOVEWORDLEFT,
				offset,
			)
			end = watchdog.cancellableSendMessage(
				self.obj.windowHandle,
				EM_FINDWORDBREAK,
				WB_MOVEWORDRIGHT,
				start,
			)
			if end <= offset:
				start = end
				end = watchdog.cancellableSendMessage(
					self.obj.windowHandle,
					EM_FINDWORDBREAK,
					WB_MOVEWORDRIGHT,
					offset,
				)
			return (start, end)
		else:
			if self._getTextRange(offset, offset + 1) in ["\r", "\n"]:
				return offset, offset + 1
			else:
				return super()._getWordOffsets(offset)

	def _getLineNumFromOffset(self, offset):
		if self.obj.editAPIVersion >= 1:
			res = watchdog.cancellableSendMessage(self.obj.windowHandle, EM_EXLINEFROMCHAR, 0, offset)
			return res
		else:
			return watchdog.cancellableSendMessage(self.obj.windowHandle, winUser.EM_LINEFROMCHAR, offset, 0)

	def _getLineOffsets(self, offset):
		lineNum = self._getLineNumFromOffset(offset)
		start = watchdog.cancellableSendMessage(self.obj.windowHandle, winUser.EM_LINEINDEX, lineNum, 0)
		length = watchdog.cancellableSendMessage(self.obj.windowHandle, winUser.EM_LINELENGTH, offset, 0)
		end = start + length
		# If we just seem to get invalid line info, calculate manually
		if (
			start <= 0
			and end <= 0
			and lineNum <= 0
			and self._getLineCount() <= 0
			and self._getStoryLength() > 0
		):
			return super()._getLineOffsets(offset)
		# Some edit controls that show both line feed and carage return can give a length not including the line feed
		if end <= offset:
			end = offset + 1
		# edit controls lye about their line length
		limit = self._getStoryLength()
		while self._getLineNumFromOffset(end) == lineNum and end < limit:
			end += 1
		return (start, end)

	def _getParagraphOffsets(self, offset):
		return self._getLineOffsets(offset)


ITextDocumentUnitsToNVDAUnits = {
	comInterfaces.tom.tomCharacter: textInfos.UNIT_CHARACTER,
	comInterfaces.tom.tomWord: textInfos.UNIT_WORD,
	comInterfaces.tom.tomLine: textInfos.UNIT_LINE,
	comInterfaces.tom.tomSentence: textInfos.UNIT_SENTENCE,
	comInterfaces.tom.tomParagraph: textInfos.UNIT_PARAGRAPH,
	comInterfaces.tom.tomStory: textInfos.UNIT_STORY,
}

NVDAUnitsToITextDocumentUnits: dict[str, int] = {
	textInfos.UNIT_CHARACTER: comInterfaces.tom.tomCharacter,
	textInfos.UNIT_WORD: comInterfaces.tom.tomWord,
	textInfos.UNIT_LINE: comInterfaces.tom.tomLine,
	textInfos.UNIT_SENTENCE: comInterfaces.tom.tomSentence,
	textInfos.UNIT_PARAGRAPH: comInterfaces.tom.tomParagraph,
	textInfos.UNIT_STORY: comInterfaces.tom.tomStory,
}


class ITextDocumentTextInfo(textInfos.TextInfo):
	def _get_pointAtStart(self):
		p = locationHelper.Point(*self._rangeObj.GetPoint(comInterfaces.tom.tomStart))
		if p.x and p.y:
			return p
		else:
			raise NotImplementedError

	# C901 '_getFormatFieldAtRange' is too complex
	# Note: when working on _getFormatFieldAtRange look for opportunities to simplify
	# and move logic out into smaller helper functions.
	def _getFormatFieldAtRange(
		self,
		textRange: comInterfaces.tom.ITextRange,
		formatConfig: dict[str, Any],
		paraFormatObj: comInterfaces.tom.ITextPara | None = None,
	) -> textInfos.FormatField:
		"""The formatting of ``textRange`` that ``formatConfig`` asks to report.

		:param textRange: The range to read the formatting of.
		:param formatConfig: The document formatting configuration.
		:param paraFormatObj: The paragraph format of ``textRange``, if already fetched.
		:return: The formatting, as a format field.
		"""
		formatField = textInfos.FormatField()
		fontObj = None
		if formatConfig["reportAlignment"]:
			if not paraFormatObj:
				paraFormatObj = textRange.para
			alignment = paraFormatObj.alignment
			if alignment == comInterfaces.tom.tomAlignLeft:
				formatField["text-align"] = TextAlign.LEFT
			elif alignment == comInterfaces.tom.tomAlignCenter:
				formatField["text-align"] = TextAlign.CENTER
			elif alignment == comInterfaces.tom.tomAlignRight:
				formatField["text-align"] = TextAlign.RIGHT
			elif alignment == comInterfaces.tom.tomAlignJustify:
				formatField["text-align"] = TextAlign.JUSTIFY
			else:
				log.debugWarning(f"Unsupported text-align: {alignment}")
				formatField["text-align"] = TextAlign.UNDEFINED
		if formatConfig["reportHeadings"]:
			self._setFormatFieldHeadingLevel(paraFormatObj or textRange.para, formatField)
		if formatConfig["reportLineNumber"]:
			formatField["line-number"] = textRange.getIndex(comInterfaces.tom.tomLine)
		if formatConfig["reportFontName"]:
			if not fontObj:
				fontObj = textRange.font
			formatField["font-name"] = fontObj.name
		if formatConfig["reportFontSize"]:
			if not fontObj:
				fontObj = textRange.font
			# Translators: Abbreviation for points, a measurement of font size.
			formatField["font-size"] = pgettext("font size", "%s pt") % fontObj.size
		if formatConfig["fontAttributeReporting"]:
			if not fontObj:
				fontObj = textRange.font
			formatField["bold"] = bool(fontObj.bold)
			formatField["italic"] = bool(fontObj.italic)
			formatField["underline"] = bool(fontObj.underline)
			formatField["strikethrough"] = bool(fontObj.StrikeThrough)
		if formatConfig["reportSuperscriptsAndSubscripts"]:
			if not fontObj:
				fontObj = textRange.font
			if fontObj.superscript:
				formatField["text-position"] = TextPosition.SUPERSCRIPT
			elif fontObj.subscript:
				formatField["text-position"] = TextPosition.SUBSCRIPT
			else:
				formatField["text-position"] = TextPosition.BASELINE
		if formatConfig["reportLinks"]:
			linkRange = textRange.Duplicate
			linkRange.Collapse(comInterfaces.tom.tomStart)
			formatField["link"] = linkRange.Expand(comInterfaces.tom.tomLink) > 0
		if formatConfig["reportColor"]:
			if not fontObj:
				fontObj = textRange.font
			self._setFormatFieldColor(fontObj, formatField)
		if not fontObj:
			fontObj = textRange.font
		try:
			langId = fontObj.languageID
			if langId:
				formatField["language"] = languageHandler.windowsLCIDToLocaleName(langId)
		except:  # noqa: E722
			log.debugWarning("language error", exc_info=True)
		return formatField

	def _setFormatFieldHeadingLevel(
		self,
		paraFormatObj: comInterfaces.tom.ITextPara,
		formatField: textInfos.FormatField,
	) -> None:
		"""Sets the heading level of a paragraph with a built-in heading style."""
		style = paraFormatObj.style
		if comInterfaces.tom.tomParaStyleHeading9 <= style <= comInterfaces.tom.tomParaStyleHeading1:
			formatField["heading-level"] = comInterfaces.tom.tomParaStyleHeading1 - style + 1

	def _setFormatFieldColor(
		self,
		fontObj,
		formatField: textInfos.FormatField,
	) -> None:
		fgColor = fontObj.foreColor
		if fgColor == comInterfaces.tom.tomAutoColor:
			# Translators: The text color as reported in Wordpad (Automatic) or NVDA log viewer.
			formatField["color"] = _("{color} (default color)").format(
				color=colors.RGB.fromCOLORREF(GetSysColor(SysColorIndex.WINDOW_TEXT)).name,
			)
		elif fgColor & 0xFF000000:
			# The color is a palet index (we don't know the palet)
			# Translators: The color of text cannot be detected.
			formatField["color"] = _("Unknown color")
		else:
			formatField["color"] = colors.RGB.fromCOLORREF(fgColor)
		bkColor = fontObj.backColor
		if bkColor == comInterfaces.tom.tomAutoColor:
			# Translators: The background color as reported in Wordpad (Automatic) or NVDA log viewer.
			formatField["background-color"] = _("{color} (default color)").format(
				color=colors.RGB.fromCOLORREF(GetSysColor(SysColorIndex.WINDOW)).name,
			)
		elif bkColor & 0xFF000000:
			# The color is a palet index (we don't know the palet)
			# Translators: The background color cannot be detected.
			formatField["background-color"] = _("Unknown color")
		else:
			formatField["background-color"] = colors.RGB.fromCOLORREF(bkColor)

	def _expandFormatRange(self, textRange, formatConfig):
		startLimit = self._rangeObj.start
		endLimit = self._rangeObj.end
		chunkRange = textRange.duplicate
		if formatConfig["reportLineNumber"]:
			chunkRange.expand(comInterfaces.tom.tomLine)
		else:
			chunkRange.expand(comInterfaces.tom.tomParagraph)
		chunkStart = chunkRange.start
		chunkEnd = chunkRange.end
		startLimit = max(startLimit, chunkStart)
		endLimit = min(endLimit, chunkEnd)
		# textRange.moveEnd(comInterfaces.tom.tomCharFormat,1)
		textRange.expand(comInterfaces.tom.tomCharFormat)
		textRange.end = min(textRange.end, endLimit)
		textRange.start = max(textRange.start, startLimit)

	def _getEmbeddedObjectLabel(self, embedRangeObj):
		label = None
		try:
			o = embedRangeObj.GetEmbeddedObject()
		except COMError:
			o = None
		if not o:
			return None
		# Outlook >=2007 exposes MSAA on its embedded objects thus we can use accName as the label
		try:
			label = o.QueryInterface(oleacc.IAccessible).accName(0)
		except COMError:
			pass
		if label:
			return label
		# Outlook 2003 and Outlook Express write the embedded object text to the display with GDI
		# thus we can use display model
		left, top = embedRangeObj.GetPoint(comInterfaces.tom.tomStart)
		right, bottom = embedRangeObj.GetPoint(comInterfaces.tom.tomEnd | TA_BOTTOM)
		# Outlook Express bug: when expanding to the first embedded object on lines after the first, the range's start coordinates are the start coordinates of the previous character (on the line above)
		# Therefore if we detect this, collapse the range and try getting left and top again
		if left >= right:
			r = embedRangeObj.duplicate
			r.collapse(1)
			left, top = r.GetPoint(comInterfaces.tom.tomStart)
		import displayModel

		label = displayModel.DisplayModelTextInfo(
			self.obj,
			locationHelper.RectLTRB(left, top, right, bottom),
		).text
		if label and not label.isspace():
			return label
		# Windows Live Mail exposes the label via the embedded object's data (IDataObject)
		text = BSTR()
		try:
			NVDAHelper.localLib.getOleClipboardText(o, ctypes.byref(text))
		except OSError:
			pass
		else:
			label = text.value
		if label:
			return label
		# As a final fallback (e.g. could not get display model text for Outlook Express), use the embedded object's user type (e.g. "recipient").
		userType = BSTR()
		try:
			NVDAHelper.localLib.getOleUserType(o, 0, ctypes.byref(userType))
		except OSError:
			pass
		else:
			label = userType.value
		if label:
			return label

	def _getTextAtRange(self, rangeObj):
		embedRangeObj = None
		try:
			bufText = rangeObj.text
		except COMError:
			log.debugWarning("rangeObj.text failed", exc_info=True)
			bufText = None
		if not bufText:
			return ""
		if controlTypes.State.PROTECTED in self.obj.states:
			return "*" * len(bufText)
		newTextList = []
		start = rangeObj.start
		for offset in range(len(bufText)):
			if ord(bufText[offset]) == ord(textUtils.OBJ_REPLACEMENT_CHAR):
				if embedRangeObj is None:
					embedRangeObj = rangeObj.duplicate
				embedRangeObj.setRange(start + offset, start + offset + 1)
				label = self._getEmbeddedObjectLabel(embedRangeObj)
				if label:
					newTextList.append(label)
				else:
					newTextList.append(_("embedded object"))
			else:
				newTextList.append(bufText[offset])
		return "".join(newTextList)

	def _getListMarker(self, paragraphStart: int, listType: int) -> str | None:
		"""The bullet or number that the control draws before a list paragraph.

		:param paragraphStart: The offset where the paragraph starts.
		:param listType: The paragraph's ``ITextPara.ListType``.
		"""
		# The low word holds the kind of list or the bullet character itself.
		kind = listType & 0xFFFF
		if kind == comInterfaces.tom.tomListBullet:
			return "\u2022"  # Bullet
		elif kind > _maxListKind:
			return chr(kind)
		firstCharacter = self.obj.ITextDocumentObject.range(paragraphStart, paragraphStart + 1)
		# Windows registers no proxy for ITextRange2, so querying for it fails across processes.
		# Late binding through IDispatch still reaches it, and there GetText2 returns its text in an out parameter.
		textWithMarker = BSTR()
		try:
			comtypes.client.dynamic.Dispatch(firstCharacter).GetText2(
				comInterfaces.tom.tomIncludeNumbering,
				ctypes.byref(textWithMarker),
			)
		except COMError:
			log.debugWarning("Could not get the list marker", exc_info=True)
			return None
		withMarker = textWithMarker.value or ""
		text = firstCharacter.text
		if not withMarker.endswith(text):
			return None
		return withMarker.removesuffix(text).rstrip("\t") or None

	def _iterFormatChunks(
		self,
		textRange: comInterfaces.tom.ITextRange,
		formatConfig: dict[str, Any],
	) -> Generator[comInterfaces.tom.ITextRange]:
		"""Moves ``textRange`` over the runs of uniform formatting up to the end of this text info.

		:return: ``textRange``, covering each run in turn.
		"""
		endLimit = self._rangeObj.end
		while textRange.end < endLimit:
			self._expandFormatRange(textRange, formatConfig)
			yield textRange
			end = textRange.end
			textRange.start = end
			# Trying to set the start past the end of the document forces both start and end back to the previous offset, so catch this
			if textRange.end < end:
				break

	def __init__(self, obj, position, _rangeObj=None):
		super().__init__(obj, position)
		if _rangeObj:
			self._rangeObj = _rangeObj.Duplicate
			return
		if isinstance(position, locationHelper.Point):
			self._rangeObj = self.obj.ITextDocumentObject.rangeFromPoint(*position)
		elif position == textInfos.POSITION_ALL:
			self._rangeObj = self.obj.ITextDocumentObject.range(0, 0)
			self._rangeObj.expand(comInterfaces.tom.tomStory)
		elif position == textInfos.POSITION_SELECTION:
			self._rangeObj = self.obj.ITextSelectionObject.duplicate
		elif position == textInfos.POSITION_CARET:
			self._rangeObj = self.obj.ITextSelectionObject.duplicate
			startActive: bool = (
				self.obj.ITextSelectionObject.Flags & comInterfaces.tom.tomSelStartActive
			) > 0
			# Notice: in the following line Collapse() method is called on ITextRange object, not on TextInfo.
			# It's boolean argument has the opposite meaning from the one in TextInfo:
			# True means collapse to the start, while False means collapse to the end
			self._rangeObj.Collapse(startActive)
		elif position == textInfos.POSITION_FIRST:
			self._rangeObj = self.obj.ITextDocumentObject.range(0, 0)
		elif position == textInfos.POSITION_LAST:
			self._rangeObj = self.obj.ITextDocumentObject.range(0, 0)
			self._rangeObj.move(comInterfaces.tom.tomStory, 1)
			self._rangeObj.moveStart(comInterfaces.tom.tomCharacter, -1)
		elif isinstance(position, textInfos.offsets.Offsets):
			self._rangeObj = self.obj.ITextDocumentObject.range(position.startOffset, position.endOffset)
		else:
			raise NotImplementedError("position: %s" % position)  # noqa: UP031

	def getTextWithFields(self, formatConfig: dict | None = None) -> textInfos.TextInfo.TextWithFieldsT:
		if not formatConfig:
			formatConfig = config.conf["documentFormatting"]
		textRange = self._rangeObj.duplicate
		textRange.collapse(True)
		detectFormat = formatConfig["detectFormatAfterCursor"]
		if detectFormat:
			formatRanges = self._iterFormatChunks(textRange, formatConfig)
		else:
			textRange.expand(comInterfaces.tom.tomCharacter)
			formatRanges = [textRange]
		end = self._rangeObj.end
		commandList = []
		listItemField = None
		# End of the current list paragraph.
		# Format runs stop at paragraph ends, so a run that starts before it is part of the same list item.
		paragraphEnd = -1
		for formatRange in formatRanges:
			start = formatRange.start
			marker: str | None = None
			if start >= paragraphEnd:
				if listItemField is not None:
					commandList.append(textInfos.FieldCommand("controlEnd", None))
					listItemField = None
				para = formatRange.para
				if (listType := para.ListType) != comInterfaces.tom.tomListNone:
					paragraph = self.obj.ITextDocumentObject.range(start, start)
					paragraph.expand(comInterfaces.tom.tomParagraph)
					paragraphStart, paragraphEnd = paragraph.start, paragraph.end
					if formatConfig["reportLists"]:
						listItemField = textInfos.ControlField()
						listItemField["role"] = controlTypes.Role.LISTITEM
						listItemField["level"] = para.ListLevelIndex + 1
						# Ensure this controlField is unique to the list item
						listItemField["startOffset"] = paragraphStart
						listItemField["_startOfNode"] = start == paragraphStart
						listItemField["_endOfNode"] = end >= paragraphEnd
						commandList.append(textInfos.FieldCommand("controlStart", listItemField))
					if start == paragraphStart and not listType & comInterfaces.tom.tomListNoNumber:
						marker = self._getListMarker(paragraphStart, listType)
			formatField = self._getFormatFieldAtRange(formatRange, formatConfig, para)
			if marker:
				formatField["line-prefix"] = marker
				# Let speech know that line-prefix is safe to be spoken always, as it is only exposed on the first formatField of the list item.
				formatField["line-prefix_speakAlways"] = True
			commandList.append(textInfos.FieldCommand("formatChange", formatField))
			commandList.append(self._getTextAtRange(formatRange if detectFormat else self._rangeObj))
		if listItemField is not None:
			commandList.append(textInfos.FieldCommand("controlEnd", None))
		return commandList

	def expand(self, unit):
		unit = self._resolveReadingChunkUnit(unit)
		if unit in NVDAUnitsToITextDocumentUnits:
			self._rangeObj.Expand(NVDAUnitsToITextDocumentUnits[unit])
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
		a = self._rangeObj.Start
		b = self._rangeObj.end
		startOffset = min(a, b)
		endOffset = max(a, b)
		if not end:
			offset = startOffset
		else:
			offset = endOffset
		self._rangeObj.SetRange(offset, offset)

	def copy(self):
		return ITextDocumentTextInfo(self.obj, None, _rangeObj=self._rangeObj)

	def _get_text(self):
		return self._getTextAtRange(self._rangeObj)

	def move(self, unit, direction, endPoint=None):
		unit = self._resolveReadingChunkUnit(unit)
		if unit in NVDAUnitsToITextDocumentUnits:
			unit = NVDAUnitsToITextDocumentUnits[unit]
		else:
			raise NotImplementedError("unit: %s" % unit)  # noqa: UP031
		if endPoint == "start":
			moveFunc = self._rangeObj.MoveStart
		elif endPoint == "end":
			moveFunc = self._rangeObj.MoveEnd
		else:
			moveFunc = self._rangeObj.Move
		res = moveFunc(unit, direction)
		return res

	def _get_bookmark(self):
		return textInfos.offsets.Offsets(self._rangeObj.start, self._rangeObj.end)

	def updateCaret(self):
		self.obj.ITextSelectionObject.start = self.obj.ITextSelectionObject.end = self._rangeObj.start

	def updateSelection(self):
		self.obj.ITextSelectionObject.start = self._rangeObj.start
		self.obj.ITextSelectionObject.end = self._rangeObj.end


class EditBase(Window):
	""" "Base class for Edit and Rich Edit controls, shared by legacy and UIA implementations."""

	def _get_value(self):
		return None

	def _get_role(self):
		return controlTypes.Role.EDITABLETEXT

	def _get_states(self):
		states = super()._get_states()
		if self.windowStyle & winUser.ES_MULTILINE:
			states.add(controlTypes.State.MULTILINE)
		return states


class Edit(EditableTextWithAutoSelectDetection, EditBase):
	editAPIVersion = 0
	editValueUnit = textInfos.UNIT_LINE

	def _get_TextInfo(self) -> type[textInfos.TextInfo]:
		if self.editAPIVersion != 0 and self.ITextDocumentObject and self.ITextSelectionObject:
			return ITextDocumentTextInfo
		else:
			return EditTextInfo

	def _get_ITextDocumentObject(self):
		if not hasattr(self, "_ITextDocumentObject"):
			try:
				self._ITextDocumentObject = oleacc.AccessibleObjectFromWindow(
					self.windowHandle,
					winUser.OBJID_NATIVEOM,
					interface=comInterfaces.tom.ITextDocument,
				)
			except COMError, OSError:
				log.debugWarning("Error getting ITextDocument", exc_info=True)
				self._ITextDocumentObject = None
		return self._ITextDocumentObject

	def _get_ITextSelectionObject(self):
		if not hasattr(self, "_ITextSelectionObject"):
			try:
				self._ITextSelectionObject = self.ITextDocumentObject.selection
			except:  # noqa: E722
				self._ITextSelectionObject = None
		return self._ITextSelectionObject

	def event_caret(self):
		global selOffsetsAtLastCaretEvent
		# Fetching formatting and calculating word offsets needs to move the caret, so try to ignore these events
		selOffsets = self.makeTextInfo(textInfos.POSITION_SELECTION).bookmark
		if selOffsets == selOffsetsAtLastCaretEvent:
			return
		selOffsetsAtLastCaretEvent = selOffsets
		# Make sure that this object *really* has the focus before bothering to speak any possible selection change
		api.processPendingEvents()
		if self is not api.getFocusObject() or eventHandler.isPendingEvents("gainFocus"):
			return
		if eventHandler.isPendingEvents("valueChange", self):
			self.hasContentChangedSinceLastSelection = True
		super().event_caret()

	def event_valueChange(self):
		self.event_textChange()


class RichEdit(Edit):
	editAPIVersion = 1

	def makeTextInfo(self, position):
		if self.TextInfo is not ITextDocumentTextInfo:
			return super().makeTextInfo(position)
		# #4090: Sometimes ITextDocument support can fail (security restrictions in Outlook 2010)
		# We then fall back to normal Edit support.
		try:
			return self.TextInfo(self, position)
		except COMError, AttributeError:
			log.debugWarning("Could not instanciate ITextDocumentTextInfo", exc_info=True)
			self.TextInfo = EditTextInfo
			return self.TextInfo(self, position)


class RichEdit20(RichEdit):
	editAPIVersion = 2


class RichEdit30(RichEdit):
	editAPIVersion = 3


class RichEdit50(RichEdit):
	editAPIVersion = 5


class UnidentifiedEdit(RichEdit):
	"""
	An edit control for which the edit API version is unknown.
	This class inherrits from L{RichEdit} to ensure L{ITextDocumentTextInfo} initialization failure is handled correctly.
	"""

	editAPIVersion = -1
