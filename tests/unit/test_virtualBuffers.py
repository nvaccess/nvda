# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2027 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the virtualBuffers package."""

import re
import unittest

import oleacc
from comInterfaces import IAccessible2Lib as IA2
from virtualBuffers import _prepareForFindByAttributes
from virtualBuffers.adobeAcrobat import AdobeAcrobat
from virtualBuffers.gecko_ia2 import Gecko_ia2
from virtualBuffers.MSHTML import MSHTML

_ROLE = "IAccessible::role"
_READ_ONLY = f"IAccessible::state_{oleacc.STATE_SYSTEM_READONLY}"
_EDITABLE = f"IAccessible2::state_{IA2.IA2_STATE_EDITABLE}"


def _isNodeOfType(
	bufferClass: type[Gecko_ia2 | MSHTML | AdobeAcrobat],
	nodeType: str,
	nodeAttributes: dict[str, str | int],
) -> bool:
	"""Determine whether a virtual buffer would find a node when searching for a type of node.

	This matches the node in the same way as ``VBufStorage_fieldNode_t::matchAttributes`` in nvdaHelper.

	:param bufferClass: The virtual buffer class which defines the search.
	:param nodeType: The type of node to search for, such as ``formField``.
	:param nodeAttributes: The attributes of the node.
	:return: ``True`` if the search finds the node.
	"""
	# The search doesn't depend on the document, so there is no need to load one.
	buffer = object.__new__(bufferClass)
	requestedAttributes, regexp = _prepareForFindByAttributes(
		buffer._searchableAttribsForNodeType(nodeType),
	)
	nodeText = "".join(
		f"{name.replace(':', r'\:')}:{nodeAttributes.get(name, '')};"
		for name in requestedAttributes.split(" ")
	)
	return re.fullmatch(regexp, nodeText) is not None


class TestFormFieldSpinButton(unittest.TestCase):
	"""Tests that spin buttons are treated as form fields. (#21161)"""

	def test_spinButton(self):
		for bufferClass in (Gecko_ia2, MSHTML, AdobeAcrobat):
			with self.subTest(bufferClass=bufferClass.__name__):
				self.assertTrue(
					_isNodeOfType(bufferClass, "formField", {_ROLE: oleacc.ROLE_SYSTEM_SPINBUTTON}),
				)

	def test_readOnlySpinButton(self):
		"""Like other form fields which aren't editable text, read only spin buttons are skipped."""
		for bufferClass in (Gecko_ia2, MSHTML, AdobeAcrobat):
			with self.subTest(bufferClass=bufferClass.__name__):
				self.assertFalse(
					_isNodeOfType(
						bufferClass,
						"formField",
						{_ROLE: oleacc.ROLE_SYSTEM_SPINBUTTON, _READ_ONLY: 1},
					),
				)

	def test_editableSpinButton(self):
		"""``<input type="number">`` is a spin button which is also editable."""
		self.assertTrue(
			_isNodeOfType(
				Gecko_ia2,
				"formField",
				{_ROLE: oleacc.ROLE_SYSTEM_SPINBUTTON, _EDITABLE: 1},
			),
		)

	def test_otherRoles(self):
		"""The search still tells form fields apart from other nodes."""
		for bufferClass in (Gecko_ia2, MSHTML, AdobeAcrobat):
			with self.subTest(bufferClass=bufferClass.__name__):
				self.assertTrue(
					_isNodeOfType(bufferClass, "formField", {_ROLE: oleacc.ROLE_SYSTEM_CHECKBUTTON}),
				)
				self.assertFalse(
					_isNodeOfType(bufferClass, "formField", {_ROLE: oleacc.ROLE_SYSTEM_LINK}),
				)
