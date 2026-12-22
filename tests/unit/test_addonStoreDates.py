# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for how the add-on store formats dates."""

import locale
import unittest
from datetime import datetime
from unittest.mock import patch

import winKernel
from addonStore.models.addon import formatDateForGUI


class TestFormatDateForGUI(unittest.TestCase):
	def test_usesWindowsUserShortDateFormat(self):
		date = datetime(2026, 7, 21)
		with patch(
			"addonStore.models.addon.winKernel.GetDateFormatEx", return_value="21/07/2026"
		) as getDateFormat:
			self.assertEqual(formatDateForGUI(date), "21/07/2026")
		getDateFormat.assert_called_once_with(
			winKernel.LOCALE_NAME_USER_DEFAULT,
			winKernel.DATE_SHORTDATE,
			date,
			None,
		)

	def test_ignoresProcessLocale(self):
		"""Changing the process locale to Arabic must not switch the calendar (#19681)."""
		date = datetime(2026, 7, 21)
		expected = formatDateForGUI(date)
		originalLocale = locale.setlocale(locale.LC_ALL)
		try:
			try:
				locale.setlocale(locale.LC_ALL, "Arabic_Saudi Arabia")
			except locale.Error:
				self.skipTest("Arabic locale is not available")
			self.assertEqual(formatDateForGUI(date), expected)
		finally:
			locale.setlocale(locale.LC_ALL, originalLocale)
