# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.
# Copyright (C) 2026 NV Access Limited

"""Unit tests for the argsParsing module."""

import argparse
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

import argsParsing
from argsParsing import logLevelFromString
from config.configFlags import LoggingLevel


class TestLogLevelFromString(unittest.TestCase):
	def test_namesAccepted(self):
		expectations = {
			"debug_unredacted": 5,
			"DEBUG": 10,
			"io": 12,
			"debugWarning": 15,
			"info": 20,
			"off": 100,
		}
		for name, level in expectations.items():
			with self.subTest(name=name):
				self.assertEqual(logLevelFromString(name), level)

	def test_numbersAccepted(self):
		for value in ("5", "10", "12", "15", "20", "100"):
			with self.subTest(value=value):
				self.assertEqual(logLevelFromString(value), int(value))

	def test_invalidRejected(self):
		for value in ("nonsense", "25", "", "true", "secrets"):
			with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
				logLevelFromString(value)

	def test_namesMatchConfigLevels(self):
		"""The accepted names must stay in step with the names used by general.loggingLevel."""
		expected = {level.name.casefold(): level.value for level in LoggingLevel}
		self.assertEqual(argsParsing._LOG_LEVEL_NAMES, expected)


class TestLogLevelArgument(unittest.TestCase):
	def test_parserAcceptsName(self):
		args, _ = argsParsing.getParser().parse_known_args(["--log-level=info"])
		self.assertEqual(args.logLevel, 20)

	def test_parserRejectsInvalid(self):
		with tempfile.TemporaryDirectory() as tmpDir:
			with (
				mock.patch.object(argsParsing.tempfile, "gettempdir", return_value=tmpDir),
				mock.patch.object(argsParsing.winUser, "MessageBox"),
				contextlib.redirect_stderr(io.StringIO()),
				self.assertRaises(SystemExit) as cm,
			):
				argsParsing.getParser().parse_known_args(["--log-level=nonsense"])
			self.assertEqual(cm.exception.code, 2)


class TestNoConsoleOptionParserError(unittest.TestCase):
	def test_errorRecordsDiagnostics(self):
		parser = argsParsing.NoConsoleOptionParser(prog="nvda")
		with tempfile.TemporaryDirectory() as tmpDir:
			with (
				mock.patch.object(argsParsing.tempfile, "gettempdir", return_value=tmpDir),
				mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
			):
				stderr = io.StringIO()
				with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as cm:
					parser.error("boom")
			self.assertEqual(cm.exception.code, 2)
			with open(os.path.join(tmpDir, "nvda-cli-error.log"), encoding="utf-8") as f:
				recorded = f.read()
			self.assertIn("error: boom", recorded)
			self.assertEqual(recorded.rstrip("\n"), stderr.getvalue().rstrip("\n"))
			self.assertIn(os.path.join(tmpDir, "nvda-cli-error.log"), messageBox.call_args.args[1])

	def test_errorHandlesTempDirectoryFailure(self):
		parser = argsParsing.NoConsoleOptionParser(prog="nvda")
		stderr = io.StringIO()
		with (
			mock.patch.object(argsParsing.tempfile, "gettempdir", side_effect=FileNotFoundError),
			mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
			contextlib.redirect_stderr(stderr),
			self.assertRaises(SystemExit) as cm,
		):
			parser.error("boom")
		self.assertEqual(cm.exception.code, 2)
		self.assertIn("error: boom", stderr.getvalue())
		messageBox.assert_called_once_with(
			0,
			stderr.getvalue().rstrip("\n"),
			"Command-line Argument Error",
			argsParsing.winUser.MB_ICONERROR,
		)

	def test_errorHandlesLogFileFailure(self):
		parser = argsParsing.NoConsoleOptionParser(prog="nvda")
		for operation in ("open", "write"):
			with self.subTest(operation=operation):
				logFile = mock.mock_open()
				if operation == "open":
					logFile.side_effect = PermissionError
				else:
					logFile.return_value.write.side_effect = OSError
				stderr = io.StringIO()
				with (
					mock.patch("builtins.open", logFile),
					mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
					contextlib.redirect_stderr(stderr),
					self.assertRaises(SystemExit) as cm,
				):
					parser.error("boom")
				self.assertEqual(cm.exception.code, 2)
				self.assertIn("error: boom", stderr.getvalue())
				messageBox.assert_called_once_with(
					0,
					stderr.getvalue().rstrip("\n"),
					"Command-line Argument Error",
					argsParsing.winUser.MB_ICONERROR,
				)

	def test_errorHandlesUnavailableStderr(self):
		parser = argsParsing.NoConsoleOptionParser(prog="nvda")
		closedStderr = io.StringIO()
		closedStderr.close()
		brokenStderr = mock.Mock(spec=io.TextIOBase)
		brokenStderr.write.side_effect = OSError
		for stderr in (None, closedStderr, brokenStderr):
			with self.subTest(stderr=stderr), tempfile.TemporaryDirectory() as tmpDir:
				with (
					mock.patch.object(argsParsing.tempfile, "gettempdir", return_value=tmpDir),
					mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
					mock.patch.object(argsParsing.sys, "stderr", stderr),
					self.assertRaises(SystemExit) as cm,
				):
					parser.error("boom")
				self.assertEqual(cm.exception.code, 2)
				logPath = os.path.join(tmpDir, "nvda-cli-error.log")
				with open(logPath, encoding="utf-8") as f:
					recorded = f.read()
				self.assertIn("error: boom", recorded)
				messageBox.assert_called_once_with(
					0,
					f"{recorded}\n\nThe error has been saved to {logPath}",
					"Command-line Argument Error",
					argsParsing.winUser.MB_ICONERROR,
				)
