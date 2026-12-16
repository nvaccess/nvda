# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for :mod:`gui.nvdaControls`."""

import unittest
from unittest.mock import patch

import winUser
import wx
from gui.nvdaControls import (
	AutoWidthColumnCheckListCtrl,
	CustomCheckListBox,
	ListCtrlAccessible,
)


class TestListCtrlAccessible(unittest.TestCase):
	"""Tests for bounds checking in :class:`ListCtrlAccessible`."""

	def setUp(self):
		self.app = wx.App()
		self.frame = wx.Frame(None)

	def tearDown(self):
		self.frame.Destroy()
		self.app.Destroy()

	def test_customCheckListBox_staleChildIdDelegatesToSuper(self):
		"""Refilling CustomCheckListBox with fewer items delegates stale child IDs to wx.Accessible."""
		box = CustomCheckListBox(self.frame, choices=["a", "b", "c"])
		acc = box.GetAccessible()
		self.assertIsInstance(acc, ListCtrlAccessible)
		self.assertEqual(acc.GetRole(3), (wx.ACC_OK, wx.ROLE_SYSTEM_CHECKBUTTON))
		stateStatus, _ = acc.GetState(3)
		self.assertEqual(stateStatus, wx.ACC_OK)

		box.Set(["only"])
		self.assertEqual(acc.GetRole(1), (wx.ACC_OK, wx.ROLE_SYSTEM_CHECKBUTTON))
		with (
			patch.object(wx.Accessible, "GetRole", return_value=(wx.ACC_NOT_IMPLEMENTED, 0)) as superRole,
			patch.object(wx.Accessible, "GetState", return_value=(wx.ACC_NOT_IMPLEMENTED, 0)) as superState,
		):
			self.assertEqual(acc.GetRole(3), (wx.ACC_NOT_IMPLEMENTED, 0))
			self.assertEqual(acc.GetState(3), (wx.ACC_NOT_IMPLEMENTED, 0))
			superRole.assert_called_once_with(3)
			superState.assert_called_once_with(3)

	def test_customCheckListBox_emptyListDelegatesToSuper(self):
		"""An empty CustomCheckListBox delegates childId 1 and CHILDID_SELF to wx.Accessible."""
		box = CustomCheckListBox(self.frame, choices=["a"])
		acc = box.GetAccessible()
		box.Clear()
		with (
			patch.object(wx.Accessible, "GetRole", return_value=(wx.ACC_NOT_IMPLEMENTED, 0)) as superRole,
			patch.object(wx.Accessible, "GetState", return_value=(wx.ACC_NOT_IMPLEMENTED, 0)) as superState,
		):
			acc.GetRole(winUser.CHILDID_SELF)
			acc.GetRole(1)
			acc.GetState(winUser.CHILDID_SELF)
			acc.GetState(1)
			self.assertEqual(superRole.call_count, 2)
			self.assertEqual(superState.call_count, 2)

	def test_autoWidthColumnCheckListCtrl_staleChildIdDelegatesToSuper(self):
		"""Shrinking AutoWidthColumnCheckListCtrl delegates stale child IDs to wx.Accessible."""
		ctrl = AutoWidthColumnCheckListCtrl(self.frame, style=wx.LC_REPORT)
		ctrl.InsertColumn(0, "Item")
		for idx, label in enumerate(("one", "two", "three")):
			ctrl.InsertItem(idx, label)
		acc = ctrl.GetAccessible()
		self.assertIsInstance(acc, ListCtrlAccessible)
		self.assertEqual(acc.GetRole(3), (wx.ACC_OK, wx.ROLE_SYSTEM_CHECKBUTTON))
		stateStatus, _ = acc.GetState(3)
		self.assertEqual(stateStatus, wx.ACC_OK)

		ctrl.DeleteItem(2)
		ctrl.DeleteItem(1)
		self.assertEqual(acc.GetRole(1), (wx.ACC_OK, wx.ROLE_SYSTEM_CHECKBUTTON))
		with (
			patch.object(wx.Accessible, "GetRole", return_value=(wx.ACC_NOT_IMPLEMENTED, 0)) as superRole,
			patch.object(wx.Accessible, "GetState", return_value=(wx.ACC_NOT_IMPLEMENTED, 0)) as superState,
		):
			self.assertEqual(acc.GetRole(3), (wx.ACC_NOT_IMPLEMENTED, 0))
			self.assertEqual(acc.GetState(3), (wx.ACC_NOT_IMPLEMENTED, 0))
			superRole.assert_called_once_with(3)
			superState.assert_called_once_with(3)
