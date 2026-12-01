# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Chris Nestrud
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the argsParsing module."""

import argparse
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

import argsParsing
import globalVars
import NVDAState
import systemUtils
from argsParsing import logLevelFromString
from config.configFlags import LoggingLevel


class TestLogLevelFromString(unittest.TestCase):
	def test_namesAccepted(self) -> None:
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

	def test_numbersAccepted(self) -> None:
		for value in ("5", "10", "12", "15", "20", "100"):
			with self.subTest(value=value):
				self.assertEqual(logLevelFromString(value), int(value))

	def test_invalidRejected(self) -> None:
		for value in ("nonsense", "25", "", "true", "secrets"):
			with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
				logLevelFromString(value)

	def test_namesMatchConfigLevels(self) -> None:
		"""The accepted names must stay in step with the names used by general.loggingLevel."""
		expected = {level.name.casefold(): level.value for level in LoggingLevel}
		self.assertEqual(argsParsing._LOG_LEVEL_NAMES, expected)


class TestLogLevelArgument(unittest.TestCase):
	def test_parserAcceptsName(self) -> None:
		args, _ = argsParsing.getParser().parse_known_args(["--log-level=info"])
		self.assertEqual(args.logLevel, 20)

	def test_parserRejectsInvalid(self) -> None:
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
	def test_errorRecordsDiagnostics(self) -> None:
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

	def test_errorHandlesTempDirectoryFailure(self) -> None:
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

	def test_errorHandlesLogFileFailure(self) -> None:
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

	def test_errorHandlesUnavailableStderr(self) -> None:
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

	def test_errorDiagnosticsRespectStartupPolicy(self) -> None:
		invalid = "--log-level=invalid"
		cases = (
			("secure before", ["--secure", invalid], False, False, False, "Default", False, False),
			("secure after", [invalid, "--secure"], False, False, False, "Default", False, False),
			("short secure before", ["-s", invalid], False, False, False, "Default", False, False),
			("short secure after", [invalid, "-s"], False, False, False, "Default", False, False),
			("combined short flags", [invalid, "-ms"], False, False, False, "Default", False, False),
			("launcher before", ["--launcher", invalid], False, False, False, "Default", False, False),
			("launcher after", [invalid, "--launcher"], False, False, False, "Default", False, False),
			("initialized secure", [invalid], True, False, False, "Default", False, False),
			("initialized launcher", [invalid], False, True, False, "Default", False, False),
			("forced secure", [invalid], False, False, True, "Default", False, False),
			("secure desktop", [invalid], False, False, False, "Winlogon", False, False),
			("service debugging", [invalid], False, False, False, "Winlogon", True, True),
			("forced overrides debugging", [invalid], False, False, True, "Winlogon", True, False),
			(
				"flag as option value",
				["--config-path=--secure", invalid],
				False,
				False,
				False,
				"Default",
				False,
				True,
			),
			("ordinary launch", [invalid], False, False, False, "Default", False, True),
		)
		for name, argv, secure, launcher, forced, desktop, serviceDebug, shouldRecordDiagnostics in cases:
			with self.subTest(name=name), tempfile.TemporaryDirectory() as tmpDir:
				parser = argsParsing._createNVDAArgParser()
				stderr = io.StringIO()
				with (
					mock.patch.object(argsParsing.tempfile, "gettempdir", return_value=tmpDir),
					mock.patch.object(argsParsing.sys, "argv", ["nvda"]),
					mock.patch.object(globalVars.appArgs, "secure", secure),
					mock.patch.object(globalVars.appArgs, "launcher", launcher),
					mock.patch.object(NVDAState, "_forceSecureModeEnabled", return_value=forced),
					mock.patch.object(NVDAState, "_serviceDebugEnabled", return_value=serviceDebug),
					mock.patch.object(systemUtils, "_getDesktopName", return_value=desktop),
					mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
					contextlib.redirect_stderr(stderr),
					self.assertRaises(SystemExit) as cm,
				):
					parser.parse_known_args(argv)
				self.assertEqual(cm.exception.code, 2)
				self.assertEqual(
					os.path.exists(os.path.join(tmpDir, "nvda-cli-error.log")),
					shouldRecordDiagnostics,
				)
				self.assertEqual(bool(stderr.getvalue()), shouldRecordDiagnostics)
				messageBox.assert_called_once()
				self.assertIn("error:", messageBox.call_args.args[1])
				self.assertEqual(
					"The error has been saved to" in messageBox.call_args.args[1],
					shouldRecordDiagnostics,
				)

	def test_errorSuppressesDiagnosticsWhenDesktopCheckFails(self) -> None:
		parser = argsParsing._createNVDAArgParser()
		stderr = io.StringIO()
		with tempfile.TemporaryDirectory() as tmpDir:
			with (
				mock.patch.object(argsParsing.tempfile, "gettempdir", return_value=tmpDir),
				mock.patch.object(NVDAState, "_forceSecureModeEnabled", return_value=False),
				mock.patch.object(systemUtils, "_getDesktopName", side_effect=OSError),
				mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
				contextlib.redirect_stderr(stderr),
				self.assertRaises(SystemExit) as cm,
			):
				parser.parse_known_args(["--log-level=invalid"])
			self.assertEqual(cm.exception.code, 2)
			self.assertFalse(os.path.exists(os.path.join(tmpDir, "nvda-cli-error.log")))
			self.assertEqual(stderr.getvalue(), "")
			messageBox.assert_called_once()

	def test_errorRecordsUnencodableText(self) -> None:
		parser = argsParsing.NoConsoleOptionParser(prog="nvda")
		message = "invalid argument: " + chr(0xD800)
		with tempfile.TemporaryDirectory() as tmpDir:
			with (
				mock.patch.object(argsParsing.tempfile, "gettempdir", return_value=tmpDir),
				mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
				contextlib.redirect_stderr(io.StringIO()),
				self.assertRaises(SystemExit) as cm,
			):
				parser.error(message)
			self.assertEqual(cm.exception.code, 2)
			with open(os.path.join(tmpDir, "nvda-cli-error.log"), encoding="utf-8") as f:
				recorded = f.read()
			self.assertIn(r"invalid argument: \ud800", recorded)
			messageBox.assert_called_once()
			self.assertIn(message, messageBox.call_args.args[1])

	def test_errorRespectsNoLogging(self) -> None:
		invalid = "--log-level=invalid"
		cases = (
			(["--no-logging", invalid], False),
			([invalid, "--no-logging"], False),
			([invalid, "--no-logging", "--debug-logging"], False),
			([invalid, "--no-logging", "--log-level=debug"], False),
			([invalid], True),
		)
		for argv, initializedNoLogging in cases:
			with (
				self.subTest(argv=argv, initialized=initializedNoLogging),
				tempfile.TemporaryDirectory() as tmpDir,
			):
				stderr = io.StringIO()
				with (
					mock.patch.object(argsParsing.tempfile, "gettempdir", return_value=tmpDir),
					mock.patch.object(globalVars.appArgs, "noLogging", initializedNoLogging),
					mock.patch.object(NVDAState, "_forceSecureModeEnabled", return_value=False),
					mock.patch.object(systemUtils, "_getDesktopName", return_value="Default"),
					mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
					contextlib.redirect_stderr(stderr),
					self.assertRaises(SystemExit) as cm,
				):
					argsParsing._createNVDAArgParser().parse_known_args(argv)
				self.assertEqual(cm.exception.code, 2)
				self.assertFalse(os.path.exists(os.path.join(tmpDir, "nvda-cli-error.log")))
				self.assertEqual(stderr.getvalue(), "")
				messageBox.assert_called_once()
				self.assertIn("error:", messageBox.call_args.args[1])
				self.assertNotIn("The error has been saved to", messageBox.call_args.args[1])

	def test_errorHandlesParserWithPositionalArgument(self) -> None:
		parser = argsParsing._createNVDAArgParser()
		parser.add_argument("path")
		stderr = io.StringIO()
		with tempfile.TemporaryDirectory() as tmpDir:
			with (
				mock.patch.object(argsParsing.tempfile, "gettempdir", return_value=tmpDir),
				mock.patch.object(NVDAState, "_forceSecureModeEnabled", return_value=False),
				mock.patch.object(systemUtils, "_getDesktopName", return_value="Default"),
				mock.patch.object(argsParsing.winUser, "MessageBox") as messageBox,
				contextlib.redirect_stderr(stderr),
				self.assertRaises(SystemExit) as cm,
			):
				parser.parse_known_args(["--log-level=invalid", "example.txt"])
			self.assertEqual(cm.exception.code, 2)
			self.assertTrue(os.path.exists(os.path.join(tmpDir, "nvda-cli-error.log")))
			self.assertIn("error:", stderr.getvalue())
			messageBox.assert_called_once()
