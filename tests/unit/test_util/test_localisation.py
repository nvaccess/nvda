# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.
# Copyright (C) 2023 NV Access Limited.

"""Unit tests for the localisation submodule."""

from datetime import datetime, timedelta  # noqa: I001
import locale
import unittest
from unittest.mock import patch

import winKernel
from utils.localisation import (
	TimeOutputFormat,
	formatDate,
)


class Test_formatDate(unittest.TestCase):
	def test_usesWindowsUserShortDateFormat(self):
		date = datetime(2026, 7, 21)
		with patch(
			"utils.localisation.winKernel.GetDateFormatEx", return_value="21/07/2026"
		) as getDateFormat:
			self.assertEqual(formatDate(date), "21/07/2026")
		getDateFormat.assert_called_once_with(
			winKernel.LOCALE_NAME_USER_DEFAULT,
			winKernel.DateFormat.SHORTDATE,
			date,
			None,
		)

	def test_usesWindowsUserLongDateFormat(self):
		date = datetime(2026, 7, 21)
		with patch(
			"utils.localisation.winKernel.GetDateFormatEx",
			return_value="Tuesday, 21 July 2026",
		) as getDateFormat:
			self.assertEqual(formatDate(date, longFormat=True), "Tuesday, 21 July 2026")
		getDateFormat.assert_called_once_with(
			winKernel.LOCALE_NAME_USER_DEFAULT,
			winKernel.DateFormat.LONGDATE,
			date,
			None,
		)

	def test_ignoresProcessLocale(self):
		"""Changing the process locale to Arabic must not switch the calendar (#19681)."""
		date = datetime(2026, 7, 21)
		expected = formatDate(date)
		originalLocale = locale.setlocale(locale.LC_ALL)
		try:
			try:
				locale.setlocale(locale.LC_ALL, "Arabic_Saudi Arabia")
			except locale.Error:
				self.skipTest("Arabic locale is not available")
			self.assertEqual(formatDate(date), expected)
		finally:
			locale.setlocale(locale.LC_ALL, originalLocale)


class Test_TimeOutputFormat(unittest.TestCase):
	def _test_time_format(
		self,
		exampleTimeDelta: timedelta,
		expectedTimeOutputFormat: TimeOutputFormat,
		expectedOutputStr: str,
	):
		"""Covers testing convertTimeDeltaToTimeOutputFormat, parseTimeDeltaToFormatted"""
		actualTimeOutputFormat = TimeOutputFormat.convertTimeDeltaToTimeOutputFormat(exampleTimeDelta)
		actualOutputStr = TimeOutputFormat.parseTimeDeltaToFormatted(exampleTimeDelta)
		self.assertIs(expectedTimeOutputFormat, actualTimeOutputFormat)
		self.assertEqual(expectedOutputStr, actualOutputStr)

	def test_32days(self):
		self._test_time_format(
			exampleTimeDelta=timedelta(days=32, hours=23, minutes=54, seconds=33),
			expectedTimeOutputFormat=TimeOutputFormat.DAYS,
			expectedOutputStr="32 days 23:54:33",
		)

	def test_2days(self):
		self._test_time_format(
			exampleTimeDelta=timedelta(days=2, hours=23, minutes=54, seconds=33),
			expectedTimeOutputFormat=TimeOutputFormat.DAYS,
			expectedOutputStr="2 days 23:54:33",
		)

	def test_1day(self):
		self._test_time_format(
			exampleTimeDelta=timedelta(days=1, hours=23, minutes=54, seconds=33),
			expectedTimeOutputFormat=TimeOutputFormat.DAY,
			expectedOutputStr="1 day 23:54:33",
		)

	def test_hours(self):
		self._test_time_format(
			exampleTimeDelta=timedelta(hours=23, minutes=54, seconds=33),
			expectedTimeOutputFormat=TimeOutputFormat.HOURS,
			expectedOutputStr="23:54:33",
		)

	def test_minutes(self):
		self._test_time_format(
			exampleTimeDelta=timedelta(minutes=54, seconds=33),
			expectedTimeOutputFormat=TimeOutputFormat.MINUTES,
			expectedOutputStr="54:33",
		)

	def test_seconds(self):
		self._test_time_format(
			exampleTimeDelta=timedelta(seconds=33),
			expectedTimeOutputFormat=TimeOutputFormat.SECONDS,
			expectedOutputStr="33",
		)
