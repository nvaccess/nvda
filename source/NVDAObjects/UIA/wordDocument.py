# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2016-2026 NV Access Limited, Joseph Lee, Jakub Lukowicz, Cyrille Bougot, Leonard de Ruijter, Nicolai Svendsen
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

import enum
from collections.abc import Generator, Iterable
from dataclasses import dataclass
from functools import cached_property

import braille
import browseMode
import controlTypes
import documentBase
import eventHandler
import inputCore
import mathPres
import review
import scriptHandler
import speech
import textInfos
import ui
import UIAHandler
import UIAHandler.remote as UIARemote
from baseObject import AutoPropertyObject
from comtypes import COMError  # pyright: ignore[reportPrivateImportUsage]
from globalCommands import SCRCAT_SYSTEMCARET
from logHandler import log
from scriptHandler import isScriptWaiting, script
from speech.commands import EndUtteranceCommand
from UIAHandler.browseMode import (
	TextAttribUIATextInfoQuickNavItem,
	UIABrowseModeDocument,
	UIADocumentWithTableNavigation,
	UIATextAttributeQuicknavIterator,
)
from UIAHandler.utils import CacheableUIAElementArray, createUIAMultiPropertyCondition
from utils._deprecate import RemovedSymbol, handleDeprecations

from NVDAObjects import NVDAObject
from NVDAObjects.window.winword import (
	WordDocument as WordDocumentBase,
)
from NVDAObjects.window.winword import (
	WordDocumentTextInfo as LegacyWordDocumentTextInfo,
)

from . import UIA, UIATextInfo

"""Support for Microsoft Word via UI Automation."""


class UIACustomAttributeID(enum.IntEnum):
	LINE_NUMBER = 0
	PAGE_NUMBER = 1
	COLUMN_NUMBER = 2
	SECTION_NUMBER = 3
	BOOKMARK_NAME = 4
	COLUMNS_IN_SECTION = 5
	EXPAND_COLLAPSE_STATE = 6


class EXPAND_COLLAPSE_STATE(enum.IntEnum):
	COLLAPSED = 0
	EXPANDED = 1


#: the non-printable unicode character that represents the end of cell or end of row mark in Microsoft Word
END_OF_ROW_MARK = "\x07"


class ElementsListDialog(browseMode.ElementsListDialog):
	ELEMENT_TYPES = (
		browseMode.ElementsListDialog.ELEMENT_TYPES[0],
		browseMode.ElementsListDialog.ELEMENT_TYPES[1],
		# Translators: The label of a radio button to select the type of element
		# in the browse mode Elements List dialog.
		("annotation", _("&Annotations")),
		# Translators: The label of a radio button to select the type of element
		# in the browse mode Elements List dialog.
		("error", _("&Errors")),
		# Translators: The label of a radio button to select the type of element
		# in the browse mode Elements List dialog.
		("reference", _("&References")),
	)


class _AnnotationUIATextInfoQuickNavItem(TextAttribUIATextInfoQuickNavItem):
	"""An annotation, which is never nested under a reply to a comment in the elements list."""

	attribID = UIAHandler.UIA_AnnotationTypesAttributeId

	def isChild(self, parent: browseMode.QuickNavItem) -> bool:
		return not isinstance(parent, CommentReplyUIATextInfoQuickNavItem) and super().isChild(parent)


class RevisionUIATextInfoQuickNavItem(_AnnotationUIATextInfoQuickNavItem):
	wantedAttribValues = {  # noqa: RUF012
		UIAHandler.AnnotationType_InsertionChange,
		UIAHandler.AnnotationType_DeletionChange,
		UIAHandler.AnnotationType_TrackChanges,
	}

	@property
	def label(self):
		text = self.textInfo.text
		if UIAHandler.AnnotationType_InsertionChange in self.attribValues:
			# Translators: The label shown for an insertion change
			return _("insertion: {text}").format(text=text)
		elif UIAHandler.AnnotationType_DeletionChange in self.attribValues:
			# Translators: The label shown for a deletion change
			return _("deletion: {text}").format(text=text)
		else:
			# Translators: The general label shown for track changes
			return _("track change: {text}").format(text=text)


def getReferenceFromPosition(position: WordDocumentTextInfo) -> UIA | None:
	"""
	Fetches reference (footnote/endnote) for the reference located at the given position in a word document.
	:param position: a TextInfo representing the span of the reference in the word document.
	:return: The reference NVDAObject, if any
	"""
	val = position._rangeObj.getAttributeValue(UIAHandler.UIA_AnnotationObjectsAttributeId)
	if not val:
		return None
	try:
		UIAElementArray = val.QueryInterface(UIAHandler.IUIAutomationElementArray)
	except COMError:
		return None
	for index in range(UIAElementArray.length):
		UIAElement = UIAElementArray.getElement(index)
		UIAElement = UIAElement.buildUpdatedCache(UIAHandler.handler.baseCacheRequest)
		typeID = UIAElement.GetCurrentPropertyValue(UIAHandler.UIA_AnnotationAnnotationTypeIdPropertyId)
		# Use Annotation Type Footnote or Endnote if available
		if typeID in (UIAHandler.UIA.AnnotationType_Footnote, UIAHandler.UIA.AnnotationType_Endnote):
			return UIA(UIAElement=UIAElement)
	return None


class ReferenceUIATextInfoQuickNavItem(TextAttribUIATextInfoQuickNavItem):
	attribID = UIAHandler.UIA_AnnotationTypesAttributeId
	wantedAttribValues = {UIAHandler.AnnotationType_Footnote, UIAHandler.AnnotationType_Endnote}  # noqa: RUF012

	@property
	def label(self) -> str:
		obj = getReferenceFromPosition(self.textInfo)
		if obj:
			text = obj.UIATextPattern.DocumentRange.GetText(-1).strip()
			match obj.UIAElement.GetCurrentPropertyValue(UIAHandler.UIA_AnnotationAnnotationTypeIdPropertyId):
				case UIAHandler.UIA.AnnotationType_Footnote:
					# Translators: The label shown for a footnote in the NVDA Elements List dialog in Microsoft Word.
					# {text} will be replaced with the text of the footnote.
					return _("footnote reference: {text}").format(text=text)
				case UIAHandler.UIA.AnnotationType_Endnote:
					# Translators: The label shown for an endnote in the NVDA Elements List dialog in Microsoft Word.
					# {text} will be replaced with the text of the endnote.
					return _("endnote reference: {text}").format(text=text)
				case _:
					log.error("Unknown reference annotation type")
			name = self.textInfo._rangeObj.GetEnclosingElement().CurrentName
			# Translators: The label shown for a reference in the NVDA Elements List dialog in Microsoft Word.
			# {name} will be replaced with the name of the reference.
			return _("reference: {name}").format(name=name)


def _getCommentThreadElement(element: UIAHandler.IUIAutomationElement) -> UIAHandler.IUIAutomationElement:
	"""
	Fetches the element of the comment thread that a comment element belongs to.
	:param element: A comment element, cached with its control type.
	:return: The comment thread element.
	"""
	cacheRequest = UIAHandler.handler.clientObject.createCacheRequest()
	cacheRequest.addProperty(UIAHandler.UIA_ControlTypePropertyId)
	cacheRequest.addProperty(UIAHandler.UIA_IsAnnotationPatternAvailablePropertyId)
	parent = UIAHandler.handler.baseTreeWalker.GetParentElementBuildCache(element, cacheRequest)
	if (
		parent
		and parent.CachedControlType == element.CachedControlType
		and parent.GetCachedPropertyValue(UIAHandler.UIA_IsAnnotationPatternAvailablePropertyId)
	):
		# The comment element is a reply within the thread.
		return parent
	return element


@dataclass(frozen=True, slots=True)
class _CommentInfo:
	"""Information about a comment in a word document."""

	comment: str
	"""The text of the comment."""
	author: str
	"""The name of the author of the comment."""
	date: str | None = None
	"""The date of the comment, or ``None`` if unknown."""
	resolved: bool = False
	"""Whether the comment is marked resolved."""
	isReply: bool = False
	"""Whether the comment is a reply in a comment thread."""
	replies: tuple[_CommentInfo, ...] = ()
	"""The replies to the comment, in the order of the comment thread."""
	threadRuntimeId: tuple[int, ...] | None = None
	"""The UIA runtime ID of the element of the comment thread, or ``None`` if the comment is not its root."""

	def getPresentation(self) -> str:
		"""
		:return: The presentable text of the comment, without its replies.
		"""
		if self.date is None:
			# Translators: The message reported for a comment in Microsoft Word
			message = _("Comment: {comment} by {author}")
		elif self.isReply:
			# Translators: The message reported for a reply to a comment in Microsoft Word
			message = _("Reply: {comment} by {author} on {date}")
		elif self.resolved:
			# Translators: The message reported for a comment in Microsoft Word that is marked resolved
			message = _("Resolved comment: {comment} by {author} on {date}")
		else:
			# Translators: The message reported for a comment in Microsoft Word
			message = _("Comment: {comment} by {author} on {date}")
		return message.format(comment=self.comment, author=self.author, date=self.date)


_COMMENT_THREAD_PROPERTY_IDS = (
	UIAHandler.UIA_FullDescriptionPropertyId,
	UIAHandler.UIA_AnnotationAuthorPropertyId,
	UIAHandler.UIA_AnnotationDateTimePropertyId,
)
"""The UIA properties holding the text, author and date of a comment in a comment thread."""

_COMMENT_THREAD_CONTROL_TYPES = [UIAHandler.UIA_TreeItemControlTypeId, UIAHandler.UIA_GroupControlTypeId]
"""The UIA control types of the comments in a comment thread, for modern and classic comments."""


def _getCommentEditText(element: UIAHandler.IUIAutomationElement) -> str:
	"""
	Fetches the text of a comment from the edit field in the element of the comment.
	:param element: The element of the comment.
	:return: The text of the comment, or an empty string if the element has no edit field.
	"""
	cacheRequest = UIAHandler.handler.clientObject.createCacheRequest()
	cacheRequest.addPattern(UIAHandler.UIA_TextPatternId)
	editElement = element.FindFirstBuildCache(
		UIAHandler.TreeScope_Children,
		UIAHandler.handler.clientObject.createPropertyCondition(
			UIAHandler.UIA_ControlTypePropertyId,
			UIAHandler.UIA_EditControlTypeId,
		),
		cacheRequest,
	)
	if not editElement:
		return ""
	textPattern = editElement.GetCachedPattern(UIAHandler.UIA_TextPatternId).QueryInterface(
		UIAHandler.IUIAutomationTextPattern,
	)
	return textPattern.DocumentRange.GetText(-1).rstrip()


def _getCachedCommentInfo(element: UIAHandler.IUIAutomationElement, **kwargs) -> _CommentInfo:
	"""
	Creates comment information from an element of a comment thread.
	:param element: The element, cached with the properties in :data:`_COMMENT_THREAD_PROPERTY_IDS`.
	:param kwargs: Further fields of the comment information.
	:return: The comment information.
	"""
	comment, author, date = (
		element.GetCachedPropertyValue(propertyId) for propertyId in _COMMENT_THREAD_PROPERTY_IDS
	)
	return _CommentInfo(comment=comment or _getCommentEditText(element), author=author, date=date, **kwargs)


def _getCommentThreadInfo(threadElement: UIAHandler.IUIAutomationElement, resolved: bool) -> _CommentInfo:
	"""
	Fetches a comment thread with its replies.
	:param threadElement: The element of the comment thread.
	:param resolved: Whether the comment thread is marked resolved.
	:return: The root comment of the thread, holding the replies.
	"""
	cacheRequest = UIAHandler.handler.clientObject.createCacheRequest()
	for propertyId in _COMMENT_THREAD_PROPERTY_IDS:
		cacheRequest.addProperty(propertyId)
	cacheRequest.TreeScope = UIAHandler.TreeScope_Element | UIAHandler.TreeScope_Children
	cacheRequest.treeFilter = createUIAMultiPropertyCondition(
		{
			UIAHandler.UIA_ControlTypePropertyId: _COMMENT_THREAD_CONTROL_TYPES,
			UIAHandler.UIA_IsAnnotationPatternAvailablePropertyId: True,
		},
	)
	threadElement = threadElement.buildUpdatedCache(cacheRequest)
	replyElements = CacheableUIAElementArray(threadElement.getCachedChildren())
	replies = tuple(
		_getCachedCommentInfo(replyElements.getElement(index), isReply=True)
		for index in range(replyElements.length)
	)
	return _getCachedCommentInfo(
		threadElement,
		resolved=resolved,
		replies=replies,
		threadRuntimeId=threadElement.getRuntimeId(),
	)


def _isResolvedComment(annotationTypes: tuple[int, ...]) -> bool:
	"""
	Checks whether a comment in a word document is marked resolved.
	:param annotationTypes: The annotation types of the text range of the comment.
	:return: ``True`` if the comment is resolved, ``False`` otherwise.
	"""
	resolvedCommentId = UIA._UIACustomAnnotationTypes.microsoftWord_resolvedComment.id
	return bool(resolvedCommentId) and resolvedCommentId in annotationTypes


def _isResolvedCommentAtPosition(position: textInfos.TextInfo) -> bool:
	"""
	Checks whether the comment at the given position in a word document is marked resolved.
	:param position: A TextInfo representing the span of the comment in the word document.
	:return: ``True`` if the comment is resolved, ``False`` otherwise.
	"""
	annotationTypes = position._rangeObj.getAttributeValue(UIAHandler.UIA_AnnotationTypesAttributeId)
	return _isResolvedComment(annotationTypes if isinstance(annotationTypes, tuple) else (annotationTypes,))


def _getCommentInfoFromPosition(
	position: textInfos.TextInfo,
	resolved: bool | None = None,
) -> _CommentInfo | None:
	"""
	Fetches information about the comment located at the given position in a word document.
	:param position: A TextInfo representing the span of the comment in the word document.
	:param resolved: Whether the comment is marked resolved, or ``None`` to check this at the position.
	:return: The comment information, or ``None`` if there is no comment at the position.
	"""
	val = position._rangeObj.getAttributeValue(UIAHandler.UIA_AnnotationObjectsAttributeId)
	if not val:
		return
	try:
		UIAElementArray = val.QueryInterface(UIAHandler.IUIAutomationElementArray)
	except COMError:
		return
	cacheRequest = UIAHandler.handler.baseCacheRequest.clone()
	for propertyId in (
		UIAHandler.UIA_AnnotationAnnotationTypeIdPropertyId,
		UIAHandler.UIA_AnnotationAuthorPropertyId,
		UIAHandler.UIA_AnnotationDateTimePropertyId,
	):
		cacheRequest.addProperty(propertyId)
	for index in range(UIAElementArray.length):
		UIAElement = UIAElementArray.getElement(index).buildUpdatedCache(cacheRequest)
		if not _isCommentElement(UIAElement):
			# With classic comments, the annotation object is the edit field in the element of the comment.
			UIAElement = UIAHandler.handler.baseTreeWalker.GetParentElementBuildCache(
				UIAElement,
				cacheRequest,
			)
			if not UIAElement or not _isCommentElement(UIAElement):
				continue
		if UIAElement.CachedControlType in _COMMENT_THREAD_CONTROL_TYPES:
			if resolved is None:
				resolved = _isResolvedCommentAtPosition(position)
			return _getCommentThreadInfo(_getCommentThreadElement(UIAElement), resolved=resolved)
		return _CommentInfo(
			comment=UIAElement.CachedName,
			author=UIAElement.GetCachedPropertyValue(UIAHandler.UIA_AnnotationAuthorPropertyId),
			date=UIAElement.GetCachedPropertyValue(UIAHandler.UIA_AnnotationDateTimePropertyId),
		)


def _isCommentElement(element: UIAHandler.IUIAutomationElement) -> bool:
	"""
	Checks whether an element is the annotation element of a comment.
	:param element: The element, cached with its annotation type.
	:return: ``True`` if the element is the annotation element of a comment, ``False`` otherwise.
	"""
	return (
		element.GetCachedPropertyValue(UIAHandler.UIA_AnnotationAnnotationTypeIdPropertyId)
		== UIAHandler.AnnotationType_Comment
	)


def _getLegacyCommentInfoFromPosition(position: textInfos.TextInfo) -> dict[str, str] | None:
	"""
	Fetches information about the comment located at the given position in a word document,
	as returned by the deprecated ``getCommentInfoFromPosition``.
	:param position: A TextInfo representing the span of the comment in the word document.
	:return: A dictionary containing keys of comment and author, and of date when known,
		or ``None`` if there is no comment at the position.
	"""
	commentInfo = _getCommentInfoFromPosition(position)
	if commentInfo is None:
		return None
	return {
		key: getattr(commentInfo, key)
		for key in ("comment", "author", "date")
		if getattr(commentInfo, key) is not None
	}


__getattr__ = handleDeprecations(
	RemovedSymbol("getCommentInfoFromPosition", _getLegacyCommentInfoFromPosition),
	RemovedSymbol(
		"getPresentableCommentInfoFromPosition",
		lambda commentInfo: _CommentInfo(**commentInfo).getPresentation(),
	),
)


class CommentUIATextInfoQuickNavItem(_AnnotationUIATextInfoQuickNavItem, AutoPropertyObject):
	@classmethod
	def _get_wantedAttribValues(cls) -> set[int]:
		wantedAttribValues = {UIAHandler.AnnotationType_Comment}
		resolvedCommentId = UIA._UIACustomAnnotationTypes.microsoftWord_resolvedComment.id
		if resolvedCommentId:
			wantedAttribValues.add(resolvedCommentId)
		return wantedAttribValues

	@cached_property
	def commentInfo(self) -> _CommentInfo | None:
		"""Information about the comment, as returned by :func:`_getCommentInfoFromPosition`."""
		return _getCommentInfoFromPosition(self.textInfo, resolved=_isResolvedComment(self.attribValues))

	@property
	def threadRuntimeId(self) -> tuple[int, ...] | None:
		"""The UIA runtime ID of the element of the comment thread, or ``None`` if the comment has no such element."""
		return self.commentInfo.threadRuntimeId if self.commentInfo else None

	@property
	def label(self):
		return self.commentInfo.getPresentation()


class CommentReplyUIATextInfoQuickNavItem(browseMode.TextInfoQuickNavItem):
	"""A reply in a comment thread, sharing the position of the comment it replies to."""

	def __init__(self, comment: CommentUIATextInfoQuickNavItem, replyInfo: _CommentInfo):
		"""
		:param comment: The item of the comment this reply belongs to.
		:param replyInfo: Information about the reply.
		"""
		super().__init__(comment.itemType, comment.document, comment.textInfo.copy())
		self.comment = comment
		self.replyInfo = replyInfo

	@property
	def label(self) -> str:
		return self.replyInfo.getPresentation()

	def isChild(self, parent: browseMode.QuickNavItem) -> bool:
		return parent is self.comment


def _iterWithCommentReplies(
	items: Iterable[browseMode.QuickNavItem],
) -> Generator[browseMode.QuickNavItem]:
	"""
	Yields each item, followed by an item for each reply when the item is a comment.
	A comment is skipped with its replies when it belongs to the same comment thread as the previous comment.
	:param items: The items to yield.
	"""
	previousComment: CommentUIATextInfoQuickNavItem | None = None
	for item in items:
		if not isinstance(item, CommentUIATextInfoQuickNavItem):
			yield item
			continue
		if (
			previousComment is not None
			and item.threadRuntimeId is not None
			and item.threadRuntimeId == previousComment.threadRuntimeId
		):
			continue
		previousComment = item
		yield item
		if item.commentInfo is None:
			continue
		for replyInfo in item.commentInfo.replies:
			yield CommentReplyUIATextInfoQuickNavItem(item, replyInfo)


class WordDocumentTextInfo(UIATextInfo):
	def getMathMl(self, field):
		mathml = field.get("mathml")
		if not mathml:
			raise LookupError("No MathML")
		return mathml

	def _ensureRangeVisibility(self):
		try:
			inView = self.pointAtStart in self.obj.location
		except LookupError:
			inView = False
		if not inView:
			self._rangeObj.ScrollIntoView(True)

	def updateSelection(self):
		# #9611: The document must be scrolled so that the range is visible on screen
		# Otherwise trying to set the selection to the range
		# may cause the selection to remain on the wrong page.
		self._ensureRangeVisibility()
		super().updateSelection()

	def updateCaret(self):
		# #9611: The document must be scrolled so that the range is visible on screen
		# Otherwise trying to set the caret to the range
		# may cause the caret to remain on the wrong page.
		self._ensureRangeVisibility()
		super().updateCaret()

	def _get_locationText(self):
		point = self.pointAtStart
		# UIA has no good way yet to convert coordinates into user-configured distances such as inches or centimetres.
		# Nor can it give us specific distances from the edge of a page.
		# Therefore for now, get the screen coordinates, and if the word object model is available, use our legacy code to get the location text.
		om = self.obj.WinwordWindowObject
		if not om:
			return super().locationText
		try:
			r = om.rangeFromPoint(point.x, point.y)
		except COMError, NameError:
			log.debugWarning("MS Word object model does not support rangeFromPoint")
			return super().locationText
		from NVDAObjects.window.winword import WordDocumentTextInfo as WordObjectModelTextInfo

		i = WordObjectModelTextInfo(self.obj, None, _rangeObj=r)
		return i.locationText

	def _getTextWithFields_text(self, textRange, formatConfig, UIAFormatUnits=None):
		if UIAFormatUnits is None and self.UIAFormatUnits:
			# Word documents must always split by a unit the first time, as an entire text chunk can give valid annotation types
			UIAFormatUnits = self.UIAFormatUnits
		return super()._getTextWithFields_text(
			textRange,
			formatConfig,
			UIAFormatUnits=UIAFormatUnits,
		)

	def _get_controlFieldNVDAObjectClass(self):
		return WordDocumentNode

	def _getControlFieldForUIAObject(
		self,
		obj: WordDocumentNode,
		isEmbedded=False,
		startOfNode=False,
		endOfNode=False,
	):
		# Ignore strange editable text fields surrounding most inner fields (links, table cells etc)
		automationId = obj.UIAAutomationId
		field = super()._getControlFieldForUIAObject(
			obj,
			isEmbedded=isEmbedded,
			startOfNode=startOfNode,
			endOfNode=endOfNode,
		)
		if automationId.startswith("UIA_AutomationId_Word_Page_"):
			field["page-number"] = automationId.rsplit("_", 1)[-1]
		elif obj.UIAElement.cachedControlType == UIAHandler.UIA_GroupControlTypeId and obj.name:
			field["role"] = controlTypes.Role.EMBEDDEDOBJECT
			field["alwaysReportName"] = True
		elif obj.role == controlTypes.Role.MATH:
			field["mathml"] = obj.mathMl
		elif obj.UIAElement.cachedControlType == UIAHandler.UIA_CustomControlTypeId and obj.name:
			# Include foot note and endnote identifiers
			field["content"] = obj.name
			field["role"] = controlTypes.Role.LINK
		if obj.role == controlTypes.Role.LIST or obj.role == controlTypes.Role.EDITABLETEXT:
			field["states"].add(controlTypes.State.READONLY)
			if obj.role == controlTypes.Role.LIST:
				# To stay compatible with the older MS Word implementation, don't expose lists in word documents as actual lists. This suppresses announcement of entering and exiting them.
				# Note that bullets and numbering are still announced of course.
				# Eventually we'll want to stop suppressing this, but for now this is more confusing than good (as in many cases announcing of new bullets when pressing enter causes exit and then enter to be spoken).
				field["role"] = controlTypes.Role.EDITABLETEXT
		if obj.role == controlTypes.Role.GRAPHIC:
			# Label graphics with a description before name as name seems to be auto-generated (E.g. "rectangle")
			field["content"] = (
				field.pop("description", None) or obj.description or field.pop("name", None) or obj.name
			)
		# #11430: Read-only tables, such as in the Outlook message viewer
		# should be treated as layout tables,
		# if they have either 1 column or 1 row.
		if (
			obj.appModule.appName == "outlook"
			and obj.role == controlTypes.Role.TABLE
			and controlTypes.State.READONLY in obj.states
			and (obj.rowCount <= 1 or obj.columnCount <= 1)
		):
			field["table-layout"] = True
		return field

	def _getTextFromUIARange(self, textRange):
		t = super()._getTextFromUIARange(textRange)
		if t:
			# HTML emails expose a lot of vertical tab chars in their text
			# Really better as carage returns
			t = t.replace("\v", "\r")
			# Remove end-of-row markers from the text - they are not useful
			t = t.replace(END_OF_ROW_MARK, "")
		return t

	def _getTextForCodepointMovement(self) -> str:
		"""
		#8576, #10960: In Word, list bullets are exposed in text but are ignored when moving by character.
		Therefore in `getTextWithFields`, the bullets are stripped from the text and exposed in the `line-prefix` field.
		To stay compatible with this, we can't simply use the `text` property,
		as it can potentially contain bullets that should be stripped.
		"""
		t = super()._getTextForCodepointMovement()
		if not t:
			return t
		return "".join(f for f in self.getTextWithFields(formatConfig=dict()) if isinstance(f, str))  # noqa: C408

	def _isEndOfRow(self):
		"""Is this textInfo positioned on an end-of-row mark?"""
		info = self.copy()
		info.expand(textInfos.UNIT_CHARACTER)
		return info._rangeObj.getText(-1) == "\u0007"

	def _moveBySentenceRemote(self, unitCount: int) -> int:
		"""Move this range by sentence via Word's native UIA remote ops extension.
		On success, mutates :attr:`_rangeObj` to the moved range.
		:raises NotImplementedError: if the extension isn't available.
		:return: the actual number of sentences moved, which may be less than unitCount
			if a document boundary was hit.
		"""
		if not UIARemote.isSupported():
			raise NotImplementedError("UIA remote operations are not supported")
		result = UIARemote.msWord_textRange_moveBySentence(self.obj.UIAElement, self._rangeObj, unitCount)
		if result is None:
			raise NotImplementedError("Word does not support sentence navigation in this document")
		newRange, actualMoved = result
		self._rangeObj = newRange
		return actualMoved

	def _expandToSentenceRemote(self) -> None:
		"""Expand this range to its enclosing sentence via Word's native UIA remote ops extension.
		On success, mutates :attr:`_rangeObj` to the expanded range.
		:raises NotImplementedError: if the extension isn't available.
		"""
		if not UIARemote.isSupported():
			raise NotImplementedError("UIA remote operations are not supported")
		newRange = UIARemote.msWord_textRange_expandToEnclosingSentence(self.obj.UIAElement, self._rangeObj)
		if newRange is None:
			raise NotImplementedError("Word does not support sentence navigation in this document")
		self._rangeObj = newRange

	def _moveEndpointBySentenceRemote(self, endPoint: str, unitCount: int) -> int:
		"""Move one endpoint of this range by sentence via Word's native UIA remote ops extension.
		On success, mutates :attr:`_rangeObj` to the range with the endpoint moved.
		:raises NotImplementedError: if the extension isn't available.
		:return: the actual number of sentences moved, which may be less than unitCount
			if a document boundary was hit.
		"""
		if not UIARemote.isSupported():
			raise NotImplementedError("UIA remote operations are not supported")
		uiaEndpoint = (
			UIAHandler.TextPatternRangeEndpoint_Start
			if endPoint == "start"
			else UIAHandler.TextPatternRangeEndpoint_End
		)
		result = UIARemote.msWord_textRange_moveEndpointBySentence(
			self.obj.UIAElement,
			self._rangeObj,
			uiaEndpoint,
			unitCount,
		)
		if result is None:
			raise NotImplementedError("Word does not support sentence navigation in this document")
		newRange, actualMoved = result
		self._rangeObj = newRange
		return actualMoved

	def move(self, unit: str, direction: int, endPoint: str | None = None) -> int:
		"""Move by text units, stopping line movement at document boundaries."""
		if unit == textInfos.UNIT_SENTENCE:
			if endPoint is None:
				return self._moveBySentenceRemote(direction)
			return self._moveEndpointBySentenceRemote(endPoint, direction)
		if endPoint is None:
			res: int
			if unit == textInfos.UNIT_LINE and direction > 0 and self._get_isCollapsed():
				# A collapsed UIA range can move beyond the final line to the document end.
				# Expanding that position in Outlook can then wrap to the first line.
				# Move an expanded line instead, preserving the original range at boundaries.
				lineInfo: WordDocumentTextInfo = self.copy()
				lineInfo.expand(unit)
				res = super(WordDocumentTextInfo, lineInfo).move(unit, direction)
				if res:
					lineInfo.collapse()
					self._rangeObj = lineInfo._rangeObj
			else:
				res = super().move(unit, direction)
			if res == 0:
				return 0
			# Skip over end of Row marks
			while self._isEndOfRow():
				if self.move(unit, 1 if direction > 0 else -1) == 0:
					break
			return res
		return super().move(unit, direction, endPoint)

	def expand(self, unit: str) -> None:
		"""Expand to an enclosing text unit, correcting Word's final-line wraparound."""
		match unit:
			case textInfos.UNIT_CELL:
				cell = self.obj._getTableCellCoordsCached(self, axis=None)
				info = self.obj._getTableCellAt(cell.tableID, self, cell.row, cell.col)
				self.start = info.start
				self.end = info.end
				return
			case textInfos.UNIT_SENTENCE:
				self._expandToSentenceRemote()
				return
			case _:
				pass
		lineAnchor: WordDocumentTextInfo | None = (
			self.copy() if unit == textInfos.UNIT_LINE and self._get_isCollapsed() else None
		)
		super().expand(unit)
		if lineAnchor is not None and self.compareEndPoints(lineAnchor, "endToStart") < 0:
			# At the document's final insertion point, Word can expand to the first line.
			# Retry from the preceding character, which belongs to the actual final line.
			log.debug("Word UIA line expansion moved before its anchor; retrying from the previous character")
			self._rangeObj = lineAnchor._rangeObj
			super().move(textInfos.UNIT_CHARACTER, -1)
			super().expand(unit)
		# #7970: MS Word refuses to expand to line when on the final line and it is blank.
		# This among other things causes a newly inserted bullet not to be spoken or brailled.
		# Therefore work around this by detecting if the expand to line failed, and moving the end of the range to the end of the document manually.
		if self.isCollapsed:  # noqa: SIM102
			if self.move(unit, 1, endPoint="end") == 0:
				docInfo = self.obj.makeTextInfo(textInfos.POSITION_ALL)
				self.setEndPoint(docInfo, "endToEnd")

	# C901 'getTextWithFields' is too complex
	# Note: when working on getTextWithFields, look for opportunities to simplify
	# and move logic out into smaller helper functions.
	def getTextWithFields(
		self,
		formatConfig: dict | None = None,
	) -> textInfos.TextInfo.TextWithFieldsT:
		fields = None
		# #11043: when a non-collapsed text range is positioned within a blank table cell
		# MS Word does not return the table  cell as an enclosing element,
		# Thus NVDa thinks the range is not inside the cell.
		# This can be detected by asking for the first 2 characters of the range's text,
		# Which will either be an empty string, or the single end-of-row mark.
		# Anything else means it is not on an empty table cell,
		# or the range really does span more than the cell itself.
		# If this situation is detected,
		# copy and collapse the range, and fetch the content from that instead,
		# As a collapsed range on an empty cell does correctly return the table cell as its first enclosing element.
		if not self.isCollapsed:
			rawText = self._rangeObj.GetText(2)
			if not rawText or rawText == END_OF_ROW_MARK:
				r = self.copy()
				r.end = r.start
				fields = super(WordDocumentTextInfo, r).getTextWithFields(formatConfig=formatConfig)
		if fields is None:
			fields = super().getTextWithFields(formatConfig=formatConfig)
		if len(fields) == 0:
			# Nothing to do... was probably a collapsed range.
			return fields

		# MS Word tries to produce speakable math content within equations.
		# However, using math presentation providers with the exposed mathml property on the equation is much nicer.
		# But, we therefore need to remove the inner math content if reading by line
		if not formatConfig or not formatConfig.get("extraDetail"):  # noqa: SIM102
			# We really only want to remove content if we can guarantee that a math presentation provider is available.
			if mathPres.speechProvider or mathPres.brailleProvider:
				curLevel = 0
				mathLevel = None
				mathStartIndex = None
				index = 0
				# we delete items from 'fields' in the loop, so we can't use a for loop
				while index < len(fields):
					field = fields[index]
					if isinstance(field, textInfos.FieldCommand) and field.command == "controlStart":
						curLevel += 1
						if field.field.get("mathml"):
							mathLevel = curLevel
							mathStartIndex = index
					elif isinstance(field, textInfos.FieldCommand) and field.command == "controlEnd":
						if curLevel == mathLevel and field.field.get("mathml"):
							del fields[mathStartIndex + 1 : index]
							index = mathStartIndex + 1
						curLevel -= 1
					index += 1

		# Sometimes embedded objects and graphics In MS Word can cause a controlStart then a controlEnd with no actual formatChange / text in the middle.
		# SpeakTextInfo always expects that the first lot of controlStarts will always contain some text.
		# Therefore ensure that the first lot of controlStarts does contain some text by inserting a blank formatChange and empty string in this case.
		for index in range(len(fields)):
			field = fields[index]
			if isinstance(field, textInfos.FieldCommand) and field.command == "controlStart":
				continue
			elif isinstance(field, textInfos.FieldCommand) and field.command == "controlEnd":
				formatChange = textInfos.FieldCommand("formatChange", textInfos.FormatField())
				fields.insert(index, formatChange)
				fields.insert(index + 1, "")
			break
		##7971: Microsoft Word exposes list bullets as part of the actual text.
		# This then confuses NVDA's braille cursor routing as it expects that there is a one-to-one mapping between characters in the text string and   unit character moves.
		# Therefore, detect when at the start of a list, and strip the bullet from the text string, placing it in the text's formatField as line-prefix.
		listItemStarted = False
		lastFormatField = None
		for index in range(len(fields)):
			field = fields[index]
			if isinstance(field, textInfos.FieldCommand) and field.command == "controlStart":
				if field.field.get("role") == controlTypes.Role.LISTITEM and field.field.get("_startOfNode"):
					# We are in the start of a list item.
					listItemStarted = True
			elif isinstance(field, textInfos.FieldCommand) and field.command == "formatChange":
				# This is the most recent formatField we have seen.
				lastFormatField = field.field
			elif listItemStarted and isinstance(field, str):
				# This is the first text string within the list.
				# Remove the text up to the first space, and store it as line-prefix which NVDA will appropriately speak/braille as a bullet.
				try:
					spaceIndex = field.index(" ")
				except ValueError:
					log.debugWarning("No space found in this text string")
					break
				prefix = field[0:spaceIndex]
				fields[index] = field[spaceIndex + 1 :]
				lastFormatField["line-prefix"] = prefix
				# Let speech know that line-prefix is safe to be spoken always, as it will only be exposed on the very first formatField on the list item.
				lastFormatField["line-prefix_speakAlways"] = True
				break
			else:
				# Not a controlStart, formatChange or text string. Nothing to do.
				break
		# Fill in page number attributes where NVDA expects
		# Get page number from control field (automation ID), which is reliable.
		# Only use page numbers from control fields, not format fields,
		# as format fields may have invalid values from Custom Attributes API.
		page = None
		if (
			len(fields) > 0
			and isinstance(fields[0], textInfos.FieldCommand)
			and fields[0].command == "controlStart"
			and isinstance(fields[0].field, textInfos.ControlField)
		):
			page = fields[0].field.get("page-number")
			# Convert to int to match the type used by Custom Attributes API
			# Control fields extract page numbers as strings from automation IDs
			if page is not None:
				try:
					page = int(page)
				except ValueError, TypeError:
					page = None
		if page is not None:
			# Propagate control field page number to format fields that don't already have one.
			# This serves as a fallback when the Custom Attributes API returns invalid values,
			# particularly when navigating backwards to the first line of a page.
			for field in fields:
				if isinstance(field, textInfos.FieldCommand) and isinstance(  # noqa: SIM102
					field.field,
					textInfos.FormatField,
				):
					# Only set if not already set by Custom Attributes API
					if "page-number" not in field.field:
						field.field["page-number"] = page
		# MS Word can sometimes return a higher ancestor in its textRange's children.
		# E.g. a table inside a table header.
		# This does not cause a loop, but does cause information to be doubled
		# Detect these duplicates and remove them from the generated fields.
		seenStarts = set()
		pendingRemoves = []
		index = 0
		for index, field in enumerate(fields):
			if isinstance(field, textInfos.FieldCommand) and field.command == "controlStart":
				runtimeID = field.field["runtimeID"]
				if not runtimeID:
					continue
				if runtimeID in seenStarts:
					pendingRemoves.append(field.field)
				else:
					seenStarts.add(runtimeID)
			elif seenStarts:
				seenStarts.clear()
		index = 0
		while index < len(fields):
			field = fields[index]
			if isinstance(field, textInfos.FieldCommand) and any(x is field.field for x in pendingRemoves):
				del fields[index]
			else:
				index += 1
		return fields

	def _getFormatFieldAtRange(self, textRange, formatConfig, ignoreMixedValues=False):
		formatField = super()._getFormatFieldAtRange(
			textRange,
			formatConfig,
			ignoreMixedValues=ignoreMixedValues,
		)
		if not formatField:
			return formatField
		if UIARemote.isSupported():
			docElement = self.obj.UIAElement
			if formatConfig["reportLineNumber"]:
				lineNumber = UIARemote.msWord_getCustomAttributeValue(
					docElement,
					textRange,
					UIACustomAttributeID.LINE_NUMBER,
				)
				if isinstance(lineNumber, int):
					formatField.field["line-number"] = lineNumber
			if formatConfig["reportPage"]:
				pageNumber = UIARemote.msWord_getCustomAttributeValue(
					docElement,
					textRange,
					UIACustomAttributeID.PAGE_NUMBER,
				)
				# Only use valid page numbers (>= 1). Word returns -1 when the value is not available,
				# particularly when navigating backwards to the first line of a page.
				# In such cases, we fall back to the control field page number in getTextWithFields.
				if isinstance(pageNumber, int) and pageNumber > 0:
					formatField.field["page-number"] = pageNumber
				sectionNumber = UIARemote.msWord_getCustomAttributeValue(
					docElement,
					textRange,
					UIACustomAttributeID.SECTION_NUMBER,
				)
				if isinstance(sectionNumber, int):
					formatField.field["section-number"] = sectionNumber
				if False:
					# #13511: Fetching of text-column-number is disabled
					# as it causes Microsoft Word 16.0.1493 and newer to crash!!
					# This should only be reenabled for versions identified not to crash.
					textColumnNumber = UIARemote.msWord_getCustomAttributeValue(
						docElement,
						textRange,
						UIACustomAttributeID.COLUMN_NUMBER,
					)
					if isinstance(textColumnNumber, int):
						formatField.field["text-column-number"] = textColumnNumber
			# #18279: It is only safe to fetch the expand/collapse state in MS Word 16.0.18226 or later,
			# as earlier versions that support Custom attribute Values but not this particular argument will crash.
			try:
				officeVersion = tuple(int(x) for x in self.obj.appModule.productVersion.split(".")[:3])
			except Exception:
				log.error("Unable to parse Office version", exc_info=True)  # noqa: G201
				officeVersion = (0, 0, 0)
			if officeVersion >= (16, 0, 18226):
				expandCollapseState = UIARemote.msWord_getCustomAttributeValue(
					docElement,
					textRange,
					UIACustomAttributeID.EXPAND_COLLAPSE_STATE,
				)
				if expandCollapseState == EXPAND_COLLAPSE_STATE.COLLAPSED:
					formatField.field["collapsed"] = True
				elif expandCollapseState == EXPAND_COLLAPSE_STATE.EXPANDED:
					formatField.field["collapsed"] = False
		return formatField

	def _getIndentValueDisplayString(self, val: float) -> str:
		"""A function returning the string to display in formatting info in Word documents.
		@param val: an indent value measured in points, fetched via
			an UIAHandler.UIA_Indentation*AttributeId attribute.
		@return: The string used in formatting information to report the length of an indentation.
		"""

		if self.obj.WinwordApplicationObject:
			# When Word object model is available we honour Word's options to report distances so that what is
			# reported by NVDA matches Word's UI (rulers, paragraph formatting dialog, etc.)
			# Default seem to be inch or centimeters for Western countries localization of Word and characters for
			# east Asian localisations.
			return self.obj.getLocalizedMeasurementTextForPointSize(val)

		# If Word object model is not available, we just fallback to general UIA case, i.e. use Windows regional
		# settings.
		return super()._getIndentValueDisplayString(val)


class WordBrowseModeDocument(UIABrowseModeDocument):
	def _shouldSetFocusToObj(self, obj: NVDAObject) -> bool:
		# Ignore strange editable text fields surrounding most inner fields (links, table cells etc)
		if obj.role == controlTypes.Role.EDITABLETEXT and obj.UIAAutomationId.startswith(
			"UIA_AutomationId_Word_Content",
		):
			return False
		elif obj.role == controlTypes.Role.MATH:
			# Don't set focus to math equations otherwise they cannot be interacted  with by math presentation providers.
			return False
		return super()._shouldSetFocusToObj(obj)

	def shouldPassThrough(self, obj, reason=None):
		# Ignore strange editable text fields surrounding most inner fields (links, table cells etc)
		if obj.role == controlTypes.Role.EDITABLETEXT and obj.UIAAutomationId.startswith(
			"UIA_AutomationId_Word_Content",
		):
			return False
		elif obj.role == controlTypes.Role.MATH:
			# Don't  activate focus mode for math equations otherwise they cannot be interacted  with by math presentation providers.
			return False
		return super().shouldPassThrough(obj, reason=reason)

	def script_tab(self, gesture):
		oldBookmark = self.rootNVDAObject.makeTextInfo(textInfos.POSITION_SELECTION).bookmark
		gesture.send()
		noTimeout, newInfo = self.rootNVDAObject._hasCaretMoved(oldBookmark, timeout=1)  # noqa: RUF059
		if not newInfo:
			return
		info = self.makeTextInfo(textInfos.POSITION_SELECTION)
		if not info.isCollapsed:
			speech.speakTextInfo(info, reason=controlTypes.OutputReason.FOCUS)

	script_shiftTab = script_tab

	def _iterNodesByType(self, nodeType, direction="next", pos=None):
		if nodeType == "annotation":
			comments = UIATextAttributeQuicknavIterator(
				CommentUIATextInfoQuickNavItem,
				nodeType,
				self,
				pos,
				direction=direction,
			)
			revisions = UIATextAttributeQuicknavIterator(
				RevisionUIATextInfoQuickNavItem,
				nodeType,
				self,
				pos,
				direction=direction,
			)
			return _iterWithCommentReplies(
				browseMode.mergeQuickNavItemIterators([comments, revisions], direction),
			)
		elif nodeType == "reference":
			return UIATextAttributeQuicknavIterator(
				ReferenceUIATextInfoQuickNavItem,
				nodeType,
				self,
				pos,
				direction=direction,
			)
		return super()._iterNodesByType(nodeType, direction=direction, pos=pos)

	ElementsListDialog = ElementsListDialog

	def _iterTextStyle(
		self,
		kind: str,
		direction: documentBase._Movement = documentBase._Movement.NEXT,
		pos: textInfos.TextInfo | None = None,
	) -> Generator[browseMode.TextInfoQuickNavItem]:
		raise NotImplementedError(
			"word textInfos are not supported due to multiple issues with them - #16569",
		)


class WordDocumentNode(UIA):
	TextInfo = WordDocumentTextInfo

	def _get_mathMl(self):
		try:
			return self._getUIACacheablePropertyValue(self._UIACustomProps.word_mathml.id)
		except COMError:
			pass
		return None

	def _get_role(self):
		if self.mathMl:
			return controlTypes.Role.MATH
		role = super().role
		# Some elements have a role of unknown. Force them to editableText so that their text is presented correctly
		if role == controlTypes.Role.UNKNOWN:
			role = controlTypes.Role.EDITABLETEXT
		return role


class WordDocument(UIADocumentWithTableNavigation, WordDocumentNode, WordDocumentBase):
	treeInterceptorClass = WordBrowseModeDocument
	shouldCreateTreeInterceptor = False
	announceEntireNewLine = True

	# Microsoft Word duplicates the full title of the document on this control, which is redundant as it appears in the title of the app itself.
	name = ""

	def event_textChange(self):
		# Ensure Braille is updated when text changes,
		# As Microsoft Word does not fire caret events when typing text, even though the caret does move.
		# Update braille also when tethered to review, and review position
		# if review follows caret.
		if not eventHandler.isPendingEvents("caret", self):
			eventHandler.queueEvent("caret", self)

	suppressedActivityIds = [  # noqa: RUF012
		"AccSN1",  # #10950: font attributes
		"AccSN2",  # #10851: delete activity ID
	]

	def event_UIA_notification(self, activityId=None, **kwargs):
		# In recent Word 365 releases, UIA notification will cause NVDA to announce edit functions
		# such as "delete back word" when Control+Backspace is pressed or font attributes are toggled.
		if activityId in self.suppressedActivityIds:
			return
		super().event_UIA_notification(**kwargs)

	def _moveBySentenceWithObjectModel(self, direction: int) -> LegacyWordDocumentTextInfo:
		"""
		Using the legacy object model,
		Move the caret to the next sentence in the requested direction.
		"""
		legacyInfo = LegacyWordDocumentTextInfo(self, textInfos.POSITION_CARET)
		legacyInfo.move(textInfos.UNIT_SENTENCE, direction)
		# Save the start of the sentence for future use
		legacyStart = legacyInfo.copy()
		legacyInfo.move(textInfos.UNIT_SENTENCE, 1)
		# Fetch the caret position (end of the next sentence) with UI automation.
		endInfo = self.makeTextInfo(textInfos.POSITION_CARET)
		# Move the caret back to the start of the next sentence,
		# where it should be left for the user.
		legacyStart.updateCaret()
		# Fetch the new caret position (start of the next sentence) with UI Automation.
		startInfo = self.makeTextInfo(textInfos.POSITION_CARET)
		# Make a UI automation text range spanning the entire next sentence.
		info = startInfo.copy()
		info.end = endInfo.end
		return info

	# The following override of the EditableText._caretMoveBySentenceHelper private method
	# First tries to use UI Automation remote operations to move by sentence when available,
	# falling back to the MS Word object model otherwise.
	def _caretMoveBySentenceHelper(self, gesture: inputCore.InputGesture, direction: int):
		if isScriptWaiting():
			return

		# Prefer UIA remote sentence navigation when available.
		caretInfo = self.makeTextInfo(textInfos.POSITION_CARET)
		info = None
		try:
			caretInfo.move(textInfos.UNIT_SENTENCE, direction)
			caretInfo.updateCaret()
		except NotImplementedError:
			pass
		except Exception:  # noqa: BLE001
			log.debugWarning(
				"Failed to move caret by sentence via remote sentence navigation",
				exc_info=True,
			)
		else:
			info = caretInfo
			info.expand(textInfos.UNIT_SENTENCE)

		if info is None:
			if self.WinwordSelectionObject:
				info = self._moveBySentenceWithObjectModel(direction)
			else:
				# Legacy object model not available.
				# Translators: a message when navigating by sentence is unavailable in the current document
				ui.message(_("Navigating by sentence not supported in this document"))
				gesture.send()
				return

		# Speak the sentence moved to
		speech.speakTextInfo(
			info,
			unit=textInfos.UNIT_SENTENCE,
			reason=controlTypes.OutputReason.CARET,
		)
		# Forget the word currently being typed as the user has moved the caret somewhere else.
		speech.clearTypedWordBuffer()
		# Alert review and braille the caret has moved to its new position
		review.handleCaretMove(info)
		braille.handler.handleCaretMove(self)

	@script(
		gesture="kb:NVDA+alt+c",
		# Translators: a description for a script that reports the comment at the caret.
		description=_(
			# Translators: a description for a script that reports the comment at the caret.
			"Reports the text of the comment where the system caret is located."
			" If pressed twice, presents the information in a browsable message",
		),
		category=SCRCAT_SYSTEMCARET,
		speakOnDemand=True,
	)
	def script_reportCurrentComment(self, gesture: inputCore.InputGesture) -> None:
		caretInfo = self.makeTextInfo(textInfos.POSITION_CARET)
		commentInfo = _getCommentInfoFromPosition(caretInfo)
		if commentInfo is not None:
			lines = [
				commentInfo.getPresentation(),
				*(reply.getPresentation() for reply in commentInfo.replies),
			]
			text = "\n".join(lines)
			repeats = scriptHandler.getLastScriptRepeatCount()
			if repeats == 0:
				speechSequence = []
				for line in lines:
					if speechSequence:
						speechSequence.append(EndUtteranceCommand())
					speechSequence.append(line)
				speech.speak(speechSequence)
				braille.handler.message(text)
			elif repeats == 1:
				ui.browseableMessage(
					text,
					# Translators: title for Word comment dialog.
					_("Comment"),
				)
		else:
			# Translators: a message when there is no comment to report in Microsoft Word
			ui.message(_("No comments"))

	@script(gesture="kb:NVDA+shift+c")
	def script_setColumnHeader(self, gesture):
		ui.message(
			_(
				# Translators: The message reported in Microsoft Word for document types not supporting setting custom
				# headers.
				"Command not supported in this type of document. "
				"The tables have their first row cells automatically set as column headers.",
			),
		)

	@script(gesture="kb:NVDA+shift+r")
	def script_setRowHeader(self, gesture):
		ui.message(
			_(
				# Translators: The message reported in Microsoft Word for document types not supporting setting custom
				# headers.
				"Command not supported in this type of document. "
				"The tables have their first column cells automatically set as row headers.",
			),
		)
