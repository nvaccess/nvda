# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Tests for the ART logging indirection, :mod:`_art._log`."""

import logging
import unittest

import exceptions
from _art import _log
from _art.session.loggerAdapter import getLogger
from logHandler import Logger, log


class TestSessionLogging(unittest.TestCase):
	def test_sessionNamesStaySeparate(self) -> None:
		first = getLogger("first")
		second = getLogger("50%")
		with self.assertLogs(log, level=logging.DEBUG) as captured:
			first.debug("Started")
			second.log(logging.INFO, "Ready in %d ms", 10)
			log.warning("Shared")
			first.debugWarning("Stopped")
		self.assertEqual(
			[record.getMessage() for record in captured.records],
			["ART[first]: Started", "ART[50%]: Ready in 10 ms", "Shared", "ART[first]: Stopped"],
		)
		self.assertEqual(captured.records[-1].levelno, Logger.DEBUGWARNING)
		for record in captured.records:
			self.assertEndsWith(
				record.__dict__["codepath"],
				"TestSessionLogging.test_sessionNamesStaySeparate",
			)

	def test_exceptionPreservesNVDASeverity(self) -> None:
		logger = getLogger("example")
		with self.assertLogs(log, level=logging.DEBUG) as captured:
			try:
				raise exceptions.CallCancelled()
			except exceptions.CallCancelled:
				logger.exception("Cancelled")
		record = captured.records[0]
		self.assertEqual(record.levelno, Logger.DEBUGWARNING)
		self.assertEqual(record.getMessage(), "ART[example]: Cancelled")
		self.assertEndsWith(
			record.__dict__["codepath"],
			"TestSessionLogging.test_exceptionPreservesNVDASeverity",
		)
		assert record.exc_info
		self.assertIsInstance(record.exc_info[1], exceptions.CallCancelled)

	def test_stacklevelSkipsWrapper(self) -> None:
		logger = getLogger("example")

		def wrapper() -> None:
			logger.warning("Warning", stacklevel=2, stack_info=True)

		with self.assertLogs(log, level=logging.WARNING) as captured:
			wrapper()
		record = captured.records[0]
		self.assertEndsWith(record.__dict__["codepath"], "TestSessionLogging.test_stacklevelSkipsWrapper")
		self.assertIn("in test_stacklevelSkipsWrapper", record.getMessage())
		self.assertNotIn("in wrapper", record.getMessage())


class TestWarningLevels(unittest.TestCase):
	"""
	``_art._log`` duplicates NVDA's ``DEBUGWARNING`` because the host cannot import it.
	This test is the coupling that catches the copy drifting from NVDA's own.
	If further levels are copied, cases should be added for them, too.
	"""

	def test_debugWarningMatchesNVDA(self) -> None:
		self.assertEqual(_log._DEBUGWARNING_LEVEL, Logger.DEBUGWARNING)
