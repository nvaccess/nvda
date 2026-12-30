# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for caller attribution and secret redaction in the logHandler module."""

import logging
import sys
import types
import unittest
from unittest import mock

import logHandler


class TestLoggerStacklevel(unittest.TestCase):
	def setUp(self):
		self.logger = logHandler.Logger("testLogHandler")

	def _assertCaller(self, record: logging.LogRecord, codepath: str | None = None):
		caller = sys._getframe(1)
		self.assertEqual(vars(record)["codepath"], codepath or logHandler.getCodePath(caller))
		self.assertEqual(record.funcName, caller.f_code.co_name)
		self.assertEqual(record.pathname, caller.f_code.co_filename)

	def test_defaultStacklevelUsesImmediateCaller(self):
		with self.assertLogs(self.logger) as logs:
			self.logger.info("default")
			self.logger.info("explicit", stacklevel=1)

		self.assertEqual(len(logs.records), 2)
		for record in logs.records:
			self._assertCaller(record)

	def test_stacklevelSkipsNestedHelpers(self):
		def inner():
			self.logger.info("message", stacklevel=3)

		def outer():
			inner()

		with self.assertLogs(self.logger) as logs:
			callLine = sys._getframe().f_lineno + 1
			outer()

		self._assertCaller(logs.records[0])
		self.assertEqual(logs.records[0].lineno, callLine)

	def test_loggerAdapterFramesDoNotCountTowardsStacklevel(self):
		extra = {"session": "test"}
		adapter = logging.LoggerAdapter(self.logger, extra)

		def helper():
			adapter.info("message", stacklevel=2)

		with self.assertLogs(self.logger) as logs:
			helper()

		record = logs.records[0]
		self._assertCaller(record)
		self.assertEqual(vars(record)["session"], "test")
		self.assertEqual(extra, {"session": "test"})

	def test_customLoggingMethodsSkipHelper(self):
		def helper():
			self.logger.debugWarning("warning", stacklevel=2)
			self.logger.io("input", stacklevel=2)
			self.logger.exception("error", exc_info=ValueError(), stacklevel=2)

		with self.assertLogs(self.logger, level=logging.DEBUG) as logs:
			helper()

		self.assertEqual(len(logs.records), 3)
		for record in logs.records:
			self._assertCaller(record)

	def test_explicitCodepathPreservesCallerWithRedaction(self):
		def helper():
			self.logger.debugWarning("message", stacklevel=2, codepath="custom", redactSecrets=True)

		with self.assertLogs(self.logger, level=logging.DEBUG) as logs:
			helper()

		self._assertCaller(logs.records[0], "custom")

	def test_stackInfoEndsAtCallerRegardlessOfCodepath(self):
		def helper(codepath):
			self.logger.debugWarning("message", stacklevel=2, stack_info=True, codepath=codepath)

		for codepath in (None, "custom"):
			with self.subTest(codepath=codepath):
				with self.assertLogs(self.logger, level=logging.DEBUG) as logs:
					helper(codepath)

				record = logs.records[0]
				self._assertCaller(record, codepath)
				self.assertIsNone(record.stack_info)
				self.assertIn(f", in {self._testMethodName}", record.getMessage())
				self.assertNotIn(", in helper", record.getMessage())

	def test_excessiveStacklevelUsesOutermostFrame(self):
		frame = sys._getframe()
		while frame.f_back is not None:
			frame = frame.f_back

		with self.assertLogs(self.logger) as logs:
			self.logger.info("message", stacklevel=sys.maxsize)

		record = logs.records[0]
		self.assertEqual(vars(record)["codepath"], logHandler.getCodePath(frame))
		self.assertEqual(record.funcName, frame.f_code.co_name)


class TestLoggerSecretRedaction(unittest.TestCase):
	def setUp(self):
		self.logger = logHandler.Logger("testLogHandler")
		self.logger.setLevel(logging.INFO)
		self.logger.parent = None

	def test_logWithoutRedactionPassesMessageAndArgsThrough(self):
		with (
			mock.patch.object(logging.Logger, "_log") as superLog,
			mock.patch("detect_secrets.core.scan.scan_line") as scanLine,
		):
			self.logger._log(
				logging.INFO,
				"api key %s",
				("secret-value",),
				codepath="tests.unit.test_logHandler",
			)

		scanLine.assert_not_called()
		superLog.assert_called_once_with(
			logging.INFO,
			"api key %s",
			("secret-value",),
			None,
			{"codepath": "tests.unit.test_logHandler"},
			False,
			mock.ANY,
		)

	def test_logWithRedactionMasksDetectedSecrets(self):
		secret = types.SimpleNamespace(secret_value="secret-value")

		with (
			mock.patch.object(logging.Logger, "_log") as superLog,
			mock.patch(
				"detect_secrets.core.scan.scan_line",
				return_value=[secret],
			) as scanLine,
		):
			self.logger._log(
				logging.INFO,
				"api key %s and again %s",
				("secret-value", "secret-value"),
				codepath="tests.unit.test_logHandler",
				redactSecrets=True,
			)

		scanLine.assert_called_once_with("api key secret-value and again secret-value")
		superLog.assert_called_once_with(
			logging.INFO,
			"api key **** and again ****",
			(),
			None,
			{"codepath": "tests.unit.test_logHandler"},
			False,
			mock.ANY,
		)

	def test_logWithRedactionFallsBackWhenFormattingFails(self):
		with (
			mock.patch.object(logging.Logger, "_log") as superLog,
			mock.patch(
				"detect_secrets.core.scan.scan_line",
				return_value=[],
			) as scanLine,
			mock.patch.object(self.logger, "exception") as logException,
		):
			self.logger._log(
				logging.INFO,
				"expected int %d",
				("not-an-int",),
				codepath="tests.unit.test_logHandler",
				redactSecrets=True,
			)

		logException.assert_called_once_with(
			"Failed to format log message for secret redaction, logging unredacted exception.",
		)
		scanLine.assert_called_once_with("expected int %d")
		superLog.assert_called_once_with(
			logging.INFO,
			"expected int %d",
			(),
			None,
			{"codepath": "tests.unit.test_logHandler"},
			False,
			mock.ANY,
		)

	def test_logWithRealDetectSecretsMasksHash(self):
		with mock.patch.object(logging.Logger, "_log") as superLog:
			self.logger._log(
				logging.INFO,
				"Config loaded: %s",
				("{'key': '86851a5bab3f33abc2858eca0922c34c34c38f0a'}",),
				codepath="tests.unit.test_logHandler",
				redactSecrets=True,
			)

		loggedMsg = superLog.call_args.args[1]
		self.assertIn("****", loggedMsg)
		self.assertNotIn("86851a5bab3f33abc2858eca0922c34c34c38f0a", loggedMsg)

	def test_logWithRealDetectSecretsCanRedactMultipleMessages(self):
		with mock.patch.object(logging.Logger, "_log") as superLog:
			self.logger._log(
				logging.INFO,
				"first %s",
				("f7dc081e446d6975e462c6aacc4e84cced45e6e5",),
				codepath="tests.unit.test_logHandler",
				redactSecrets=True,
			)
			self.logger._log(
				logging.INFO,
				"second %s",
				("86851a5bab3f33abc2858eca0922c34c34c38f0a",),
				codepath="tests.unit.test_logHandler",
				redactSecrets=True,
			)

		loggedMessages = [call.args[1] for call in superLog.call_args_list]
		self.assertEqual(len(loggedMessages), 2)
		for loggedMsg in loggedMessages:
			self.assertIn("****", loggedMsg)
			self.assertNotIn("86851a5bab3f33abc2858eca0922c34c34c38f0a", loggedMsg)

	def test_logWithRedactionBypassesMaskingAtDebugUnredactedLevel(self):
		secret = types.SimpleNamespace(secret_value="secret-value")
		self.logger.setLevel(logHandler.Logger.DEBUG_UNREDACTED)

		with (
			mock.patch.object(logging.Logger, "_log") as superLog,
			mock.patch("detect_secrets.core.scan.scan_line", return_value=[secret]) as scanLine,
		):
			self.logger._log(
				logging.INFO,
				"api key %s",
				("secret-value",),
				codepath="tests.unit.test_logHandler",
				redactSecrets=True,
			)

		scanLine.assert_not_called()
		superLog.assert_called_once_with(
			logging.INFO,
			"api key %s",
			("secret-value",),
			None,
			{"codepath": "tests.unit.test_logHandler"},
			False,
			mock.ANY,
		)
