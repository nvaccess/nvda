# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Marcos Rodriguez Ruiz
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""App module for Kindle for Windows.

Both the legacy and the new Kindle app run as kindle.exe.
Support for the legacy app is in :mod:`appModules._kindle`,
which this module extends for the new app's UI Automation content.
"""

from collections.abc import Callable

import braille
import controlTypes
import inputCore
import mathPres
import review
import speech
import textInfos
import UIAHandler
import vision
from comtypes import GUID, COMError
from controlTypes import OutputReason
from NVDAObjects import NVDAObject
from NVDAObjects.behaviors import EditableText, EditableTextWithAutoSelectDetection
from NVDAObjects.UIA import UIA, UIATextInfo
from speech.types import SpeechSequence
from UIAHandler.browseMode import UIABrowseModeDocument
from UIAHandler.constants import UIAutomationType
from UIAHandler.customProps import CustomPropertyInfo
from UIAHandler.types import IUIAutomationTextRangeT
from UIAHandler.utils import UIATextRangeAttributeValueFetcher
from utils._deprecate import MovedSymbol, handleDeprecations

from ._kindle import AppModule as LegacyKindleAppModule

# Deprecated in 2027.2.
__getattr__ = handleDeprecations(
	MovedSymbol("BookPageView", "appModules._kindle"),
	MovedSymbol("BookPageViewTextInfo", "appModules._kindle"),
	MovedSymbol("BookPageViewTreeInterceptor", "appModules._kindle"),
	MovedSymbol("ElementsListDialog", "appModules._kindle"),
	MovedSymbol("Math", "appModules._kindle"),
	MovedSymbol("PageTurnFocusIgnorer", "appModules._kindle"),
)
"""Module level `__getattr__` used to preserve backward compatibility."""

_MATHML_PROPERTY = CustomPropertyInfo(
	guid=GUID("{175B9993-7F7A-42F4-88AA-1873624AA940}"),
	programmaticName="Kindle.MathML",
	uiaType=UIAutomationType.STRING,
)

_NOTE_LINK_ARIA_ROLE = "doc-noteref"


def _getMathMl(obj: UIA) -> str | None:
	"""Get the MathML of a math element.

	:param obj: The object to check.
	:return: The MathML, or None if the object is not a math element.
	"""
	try:
		if obj.UIAElement.cachedControlType != UIAHandler.UIA_GroupControlTypeId:
			return None
		mathMl = obj._getUIACacheablePropertyValue(_MATHML_PROPERTY.id)
	except COMError:
		return None
	return mathMl if isinstance(mathMl, str) and mathMl else None


def _isNoteLink(obj: UIA) -> bool:
	"""Check whether a link points to a footnote.

	:param obj: The link to check.
	:return: True if the link has the doc-noteref ARIA role.
	"""
	try:
		ariaRole = obj._getUIACacheablePropertyValue(UIAHandler.UIA_AriaRolePropertyId)
	except COMError:
		return False
	return isinstance(ariaRole, str) and _NOTE_LINK_ARIA_ROLE in ariaRole.lower().split()


def _isHighlighted(textRange: IUIAutomationTextRangeT, ignoreMixedValues: bool) -> bool:
	"""Check whether a text range is highlighted by the user.

	:param textRange: The text range to check.
	:param ignoreMixedValues: If True, annotations that are mixed across the range are ignored.
	:return: True if the range has the highlighted annotation type.
	"""
	annotationTypes = UIATextRangeAttributeValueFetcher(textRange).getValue(
		UIAHandler.UIA_AnnotationTypesAttributeId,
		ignoreMixedValues=ignoreMixedValues,
	)
	if not isinstance(annotationTypes, tuple):
		annotationTypes = (annotationTypes,)
	return UIAHandler.AnnotationType_Highlighted in annotationTypes


class KindleMath(UIA):
	"""A math element, whose MathML is exposed through a custom UI Automation property."""

	def _get_mathMl(self) -> str | None:
		return _getMathMl(self)

	def _get_role(self) -> controlTypes.Role:
		return controlTypes.Role.MATH


class KindleDocumentTextInfo(UIATextInfo):
	"""Text info for the book content."""

	def _getControlFieldForUIAObject(
		self,
		obj: UIA,
		isEmbedded: bool = False,
		startOfNode: bool = False,
		endOfNode: bool = False,
	) -> textInfos.ControlField:
		field = super()._getControlFieldForUIAObject(
			obj,
			isEmbedded=isEmbedded,
			startOfNode=startOfNode,
			endOfNode=endOfNode,
		)
		mathMl = _getMathMl(obj)
		if mathMl:
			field["role"] = controlTypes.Role.MATH
			field["mathMl"] = mathMl
			field["alwaysReportName"] = not mathPres.speechProvider
		return field

	def getMathMl(self, field: textInfos.ControlField) -> str:
		mathMl = field.get("mathMl")
		if not mathMl:
			raise LookupError("No MathML")
		return mathMl

	def _getFormatFieldAtRange(
		self,
		textRange: IUIAutomationTextRangeT,
		formatConfig: dict,
		ignoreMixedValues: bool = False,
	) -> textInfos.FormatField:
		formatField = super()._getFormatFieldAtRange(
			textRange,
			formatConfig,
			ignoreMixedValues=ignoreMixedValues,
		)
		if formatConfig["reportHighlight"] and _isHighlighted(textRange, ignoreMixedValues):
			formatField.field["kindle-highlight"] = True
		return formatField

	def getFormatFieldSpeech(
		self,
		attrs: textInfos.Field,
		attrsCache: textInfos.Field | None = None,
		formatConfig: dict[str, bool] | None = None,
		reason: OutputReason | None = None,
		unit: str | None = None,
		extraDetail: bool = False,
		initialFormat: bool = False,
	) -> SpeechSequence:
		"""Report entering and leaving a user highlight, then the rest of the formatting."""
		sequence: SpeechSequence = []
		isHighlighted = attrs.get("kindle-highlight")
		wasHighlighted = attrsCache.get("kindle-highlight") if attrsCache is not None else None
		if wasHighlighted != isHighlighted:
			sequence.append(
				# Translators: Reported when text in a Kindle book is highlighted by the user.
				_("highlight")
				if isHighlighted
				# Translators: Reported when text in a Kindle book is no longer highlighted by the user.
				else _("no highlight"),
			)
		sequence.extend(
			super().getFormatFieldSpeech(
				attrs,
				attrsCache=attrsCache,
				formatConfig=formatConfig,
				reason=reason,
				unit=unit,
				extraDetail=extraDetail,
				initialFormat=initialFormat,
			),
		)
		return sequence


class KindleBrowseModeDocument(UIABrowseModeDocument):
	"""Browse mode for the book content."""

	def event_treeInterceptor_gainFocus(self) -> None:
		"""Refresh the focus highlight, the review cursor and braille when focus enters the book.

		Otherwise the focus highlight stays on the whole book until the caret first moves.
		"""
		super().event_treeInterceptor_gainFocus()
		vision.handler.handleGainFocus(self.rootNVDAObject)
		review.handleCaretMove(self)
		braille.handler.handleCaretMove(self)
		vision.handler.handleCaretMove(self)

	def _set_selection(self, info: textInfos.TextInfo, reason: OutputReason = OutputReason.CARET) -> None:
		"""Set the selection, then report the selection that Kindle kept.

		Kindle may clamp the selection to a smaller one than requested,
		so the selection is read back after selecting.
		"""
		if not info.isCollapsed:
			info.updateSelection()
			keptSelection = self.makeTextInfo(textInfos.POSITION_SELECTION)
			info.setEndPoint(keptSelection, "startToStart")
			info.setEndPoint(keptSelection, "endToEnd")
		super()._set_selection(info, reason=reason)

	def event_UIA_activeTextPositionChanged(
		self,
		obj: NVDAObject,
		nextHandler: Callable[[], None],
		textRange: IUIAutomationTextRangeT | None = None,
	) -> None:
		"""Read the line at the new reading position, for example after a page turn or following a link.

		This is the base implementation without its check that skips reading when the caret is already on that line.
		"""
		if not self.isReady:
			self._initialScrollObj = obj
			return nextHandler()
		scrollInfo = self.makeTextInfo(textRange)
		scrollInfo.collapse()
		scrollInfo.expand(textInfos.UNIT_LINE)
		speech.speakTextInfo(scrollInfo, reason=OutputReason.CARET)
		scrollInfo.collapse()
		self.selection = scrollInfo

	def script_moveByPage_back(self, gesture: inputCore.InputGesture) -> None:
		gesture.send()

	def script_moveByPage_forward(self, gesture: inputCore.InputGesture) -> None:
		gesture.send()


class KindleUIADocument(UIA):
	"""The book content document."""

	treeInterceptorClass = KindleBrowseModeDocument
	TextInfo = KindleDocumentTextInfo


class AppModule(LegacyKindleAppModule):
	"""App module for both Kindle apps, adding support for the new app's UI Automation content."""

	def chooseNVDAObjectOverlayClasses(self, obj: NVDAObject, clsList: list[type[NVDAObject]]) -> None:
		"""Apply the book document and math classes to the new app's UI Automation objects."""
		super().chooseNVDAObjectOverlayClasses(obj, clsList)
		if not isinstance(obj, UIA):
			return
		if obj.role == controlTypes.Role.DOCUMENT:
			for cls in (EditableTextWithAutoSelectDetection, EditableText):
				if cls in clsList:
					clsList.remove(cls)
			clsList.insert(0, KindleUIADocument)
		elif _getMathMl(obj):
			clsList.insert(0, KindleMath)

	def event_NVDAObject_init(self, obj: NVDAObject) -> None:
		"""Report links to footnotes in the new app as footnotes."""
		super().event_NVDAObject_init(obj)
		if isinstance(obj, UIA) and obj.role == controlTypes.Role.LINK and _isNoteLink(obj):
			obj.role = controlTypes.Role.FOOTNOTE
