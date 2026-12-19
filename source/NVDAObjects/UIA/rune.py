# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Luke Parker
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""UI Automation overlay classes for the Rune UI toolkit (FrameworkId == "Rune")."""

from typing import Any

import controlTypes
import textInfos
from UIAHandler.types import IUIAutomationTextRangeT

from . import web


class RuneUIATextInfo(web.UIAWebTextInfo):
	"""TextInfo for Rune UIA elements that suppresses redundant heading-level fields."""

	def _getFormatFieldAtRange(
		self,
		textRange: IUIAutomationTextRangeT,
		formatConfig: dict[str, Any],
		ignoreMixedValues: bool = False,
	) -> textInfos.FormatField:
		"""Fetch formatting for a UIA text range without duplicate heading levels."""
		formatField = super()._getFormatFieldAtRange(
			textRange,
			formatConfig,
			ignoreMixedValues=ignoreMixedValues,
		)
		# Rune exposes headings both in the element tree (Role.HEADING with level)
		# and via StyleId_Heading1..6 text attributes (used by quick navigation).
		# Drop heading-level from the format field to avoid duplicate announcements.
		# UIATextInfo._getFormatFieldAtRange declares textInfos.FormatField,
		# but returns a FieldCommand("formatChange", formatField) at runtime.
		if isinstance(formatField, textInfos.FieldCommand) and isinstance(
			formatField.field,
			textInfos.FormatField,
		):
			formatField.field.pop("heading-level", None)
		return formatField


class RuneUIA(web.UIAWeb):
	"""Base overlay class for non-window Rune UIA elements."""

	_TextInfo = RuneUIATextInfo


class RuneUIADocument(RuneUIA):
	"""Overlay class for Rune document elements exposing UIA TextPattern."""

	def _get_treeInterceptorClass(self) -> type[web.UIAWebTreeInterceptor]:
		"""Return L{web.UIAWebTreeInterceptor} only for read-only documents.

		Editable documents and embedded terminals also expose the document control type.
		Raising C{NotImplementedError} prevents C{treeInterceptorHandler.update(obj, force=True)}
		(such as NVDA+space) from forcing browse mode onto them.
		"""
		if self.role == controlTypes.Role.DOCUMENT and controlTypes.State.READONLY in self.states:
			return web.UIAWebTreeInterceptor
		raise NotImplementedError

	def _get_shouldCreateTreeInterceptor(self) -> bool:
		"""Attach browse mode automatically only for read-only documents."""
		return self.role == controlTypes.Role.DOCUMENT and controlTypes.State.READONLY in self.states
