# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2024-2026 NV Access Limited, Leonard de Ruijter, Shimmy0530, Andrew Johnson
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the installer module."""

import os
import pathlib
import tempfile
import unittest
from typing import NamedTuple
from unittest.mock import MagicMock, PropertyMock, call, patch

import _installer as installer
import psutil
from gui import _installerGui as installerGui
from gui.message import DisplayableError
from parameterized import parameterized


class Test_tryCopyFile(unittest.TestCase):
	_sourcePath = r"C:\source.txt"
	_destPath = r"C:\destination.txt"
	_qualifiedSourcePath = rf"\\?\{_sourcePath}"
	_qualifiedDestPath = rf"\\?\{_destPath}"

	@patch("_installer.time.sleep")
	@patch("_installer.winBindings.kernel32.CopyFile", return_value=1)
	def test_successDoesNotRetry(self, copyFileMock: MagicMock, sleepMock: MagicMock):
		installer.tryCopyFile(self._sourcePath, self._destPath)

		copyFileMock.assert_called_once_with(
			self._qualifiedSourcePath,
			self._qualifiedDestPath,
			False,
		)
		sleepMock.assert_not_called()

	def test_temporaryFailuresAreRetried(self):
		with (
			patch(
				"_installer.winBindings.kernel32.CopyFile",
				side_effect=(0, 0, 1),
			) as copyFileMock,
			patch("_installer.ctypes.GetLastError", return_value=33),
			patch("_installer.os.path.exists", return_value=False),
			patch("_installer.time.sleep") as sleepMock,
		):
			installer.tryCopyFile(
				self._sourcePath,
				self._destPath,
				numRetries=3,
				retryInterval=0.25,
			)

		self.assertEqual(copyFileMock.call_count, 3)
		self.assertEqual(
			sleepMock.call_args_list,
			[call(0.25), call(0.25)],
		)

	def test_exhaustedRetriesRaiseOriginalError(self):
		with (
			patch(
				"_installer.winBindings.kernel32.CopyFile",
				return_value=0,
			) as copyFileMock,
			patch("_installer.ctypes.GetLastError", return_value=33),
			patch("_installer.os.path.exists", return_value=False),
			patch("_installer.time.sleep") as sleepMock,
			self.assertRaisesRegex(OSError, r"error 33 copying"),
		):
			installer.tryCopyFile(
				self._sourcePath,
				self._destPath,
				numRetries=3,
				retryInterval=0.25,
			)

		self.assertEqual(copyFileMock.call_count, 3)
		self.assertEqual(
			sleepMock.call_args_list,
			[call(0.25), call(0.25), call(0.25)],
		)

	def test_existingDestinationUsesOverwriteFallbackWithoutRetry(self):
		tempPath = r"C:\temporary.txt"
		with (
			patch(
				"_installer.winBindings.kernel32.CopyFile",
				side_effect=(0, 1),
			) as copyFileMock,
			patch("_installer.ctypes.GetLastError", return_value=5),
			patch("_installer.os.path.exists", return_value=True),
			patch(
				"_installer._createEmptyTempFileForDeletingFile",
				return_value=tempPath,
			) as createTempFileMock,
			patch("_installer.os.replace") as replaceMock,
			patch("_installer.winKernel.moveFileEx") as moveFileMock,
			patch("_installer.time.sleep") as sleepMock,
		):
			installer.tryCopyFile(self._sourcePath, self._destPath)

		self.assertEqual(
			copyFileMock.call_args_list,
			[
				call(
					self._qualifiedSourcePath,
					self._qualifiedDestPath,
					False,
				),
				call(
					self._qualifiedSourcePath,
					self._qualifiedDestPath,
					False,
				),
			],
		)
		createTempFileMock.assert_called_once()
		replaceMock.assert_called_once_with(self._qualifiedDestPath, tempPath)
		moveFileMock.assert_called_once_with(
			tempPath,
			None,
			installer.winKernel.MOVEFILE_DELAY_UNTIL_REBOOT,
		)
		sleepMock.assert_not_called()


class Test_BatchDeletion(unittest.TestCase):
	"""Tests for deleting previous installation files safely in a batch for the installation process.
	If any file fails to be deleted, the entire operation should be aborted.
	This ensure installations don't end up in a partially uninstalled state.
	"""

	def setUp(self) -> None:
		self._originalTempDir = tempfile.mkdtemp()
		self._sampleFiles = [
			"file1.txt",
			"file2.txt",
			"file3.txt",
		]
		for file in self._sampleFiles:
			pathlib.Path(self._originalTempDir, file).touch(exist_ok=False)

	def tearDown(self) -> None:
		for file in self._sampleFiles:
			f = pathlib.Path(self._originalTempDir, file)
			if f.exists():
				f.unlink()

	def test_deleteFilesSuccess(self):
		installer._deleteFileGroupOrFail(self._originalTempDir, self._sampleFiles)
		for file in self._sampleFiles:
			self.assertFalse(pathlib.Path(self._originalTempDir, file).exists())

	def test_deleteFilesFailure(self):
		with self.assertRaises(installer.RetriableFailure):  # noqa: SIM117
			with open(pathlib.Path(self._originalTempDir, self._sampleFiles[1]), "r"):
				installer._deleteFileGroupOrFail(self._originalTempDir, self._sampleFiles)

		# Assert files are back where they started
		for file in self._sampleFiles:
			self.assertTrue(pathlib.Path(self._originalTempDir, file).exists())

	def test_deleteNonExistantFilesSuccess(self):
		# Delete all expected files
		for file in self._sampleFiles:
			pathlib.Path(self._originalTempDir, file).unlink()

		installer._deleteFileGroupOrFail(self._originalTempDir, self._sampleFiles)
		for file in self._sampleFiles:
			self.assertFalse(pathlib.Path(self._originalTempDir, file).exists())

	def test_deleteNonExistantFileSuccess(self):
		# Delete 1 file
		pathlib.Path(self._originalTempDir, self._sampleFiles[1]).unlink()

		installer._deleteFileGroupOrFail(self._originalTempDir, self._sampleFiles)
		for file in self._sampleFiles:
			self.assertFalse(pathlib.Path(self._originalTempDir, file).exists())


class Test_terminateRunningNVDA(unittest.TestCase):
	"""Tests for finding and ending copies of NVDA which run from the installation folder."""

	_installDir = "C:\\Program Files\\NVDA"
	_installDirX86 = "C:\\Program Files (x86)\\NVDA"

	@staticmethod
	def _fakeProcess(pid: int, exe: str | None) -> MagicMock:
		"""Create a stand-in for a process as returned by :func:`psutil.process_iter` with exe."""
		process = MagicMock(spec=psutil.Process)
		process.pid = pid
		process.info = {"exe": exe}
		return process

	@parameterized.expand(
		(
			("nvda", "C:\\Program Files\\NVDA\\nvda.exe", True),
			("slave", "C:\\Program Files\\NVDA\\nvda_slave.exe", True),
			("differentCase", "c:\\program files\\nvda\\NVDA.EXE", True),
			("x86Dir", "C:\\Program Files (x86)\\NVDA\\nvda.exe", True),
			("otherExe", "C:\\Program Files\\NVDA\\notepad.exe", False),
			("subfolder", "C:\\Program Files\\NVDA\\lib\\nvda.exe", False),
			("otherFolder", "C:\\Temp\\launcher\\nvda.exe", False),
			("unknown", None, False),
		),
	)
	def test_getRunningNVDAProcesses_matchesPath(self, _name: str, imagePath: str | None, expected: bool):
		"""The NVDA executables are found when they run directly from an installation folder.
		Other executables, subfolders and other folders are not found.
		"""
		with patch("_installer.psutil.process_iter", return_value=iter([self._fakeProcess(100, imagePath)])):
			found = list(installer._getRunningNVDAProcesses([self._installDir, self._installDirX86]))
		self.assertEqual(bool(found), expected)

	def test_getRunningNVDAProcesses_skipsCurrentProcess(self):
		"""The current process is never found."""
		process = self._fakeProcess(os.getpid(), f"{self._installDir}\\nvda.exe")
		with patch("_installer.psutil.process_iter", return_value=iter([process])):
			found = list(installer._getRunningNVDAProcesses([self._installDir]))
		self.assertEqual(found, [])

	def test_waitForRunningNVDAProcesses(self):
		"""A copy that exits during the wait is not returned, a copy that keeps running is."""
		exiting = self._fakeProcess(100, f"{self._installDir}\\nvda.exe")
		exiting.is_running.side_effect = [True, False]
		staying = self._fakeProcess(200, f"{self._installDir}\\nvda.exe")
		staying.is_running.return_value = True
		with (
			patch("_installer._getRunningNVDAProcesses", return_value=iter([exiting, staying])),
			patch("_installer.time.monotonic", side_effect=[0, 1, 4]),
			patch("_installer.time.sleep"),
		):
			remaining = installer._waitForRunningNVDAProcesses([self._installDir], timeout=3)
		self.assertEqual(remaining, [staying])

	def test_waitForRunningNVDAProcesses_noneRunning(self):
		"""Without running copies, nothing is waited for."""
		with (
			patch("_installer._getRunningNVDAProcesses", return_value=iter([])),
			patch("_installer.time.sleep") as sleepMock,
		):
			self.assertEqual(installer._waitForRunningNVDAProcesses([self._installDir]), [])
		sleepMock.assert_not_called()

	def test_terminateProcesses(self):
		"""Every copy is ended. A copy that can't be ended doesn't stop the others, and isn't waited for."""
		failing = self._fakeProcess(100, f"{self._installDir}\\nvda.exe")
		failing.kill.side_effect = psutil.AccessDenied(100)
		ending = self._fakeProcess(200, f"{self._installDir}\\nvda.exe")
		with patch("_installer.psutil.wait_procs", return_value=([ending], [])) as waitProcsMock:
			installer._terminateProcesses([failing, ending])
		ending.kill.assert_called_once_with()
		waitProcsMock.assert_called_once_with([ending], timeout=2)


class Test_doInstallTerminateRunningNVDA(unittest.TestCase):
	"""Tests for asking whether to end running copies of NVDA before installing."""

	def setUp(self):
		self.progressDialogMock = self.enterContext(patch("gui._installerGui._DeterminateProgressDialog"))
		self.errorMock = self.enterContext(patch("gui._installerGui._showInstallationFailedError"))
		self.enterContext(patch("gui._installerGui._isOtherNVDARunning", return_value=True))
		self.isUserAnAdminMock = self.enterContext(
			patch("gui._installerGui.shell32.IsUserAnAdmin", return_value=False),
		)
		self.execElevatedMock = self.enterContext(
			patch("gui._installerGui.systemUtils.execElevated", return_value=1),
		)

	@parameterized.expand(((False, "0"), (True, "1")))
	def test_passesTerminateFlagToSlave(self, isOtherNVDARunning: bool, expected: str):
		"""After the user agrees, the elevated slave is told to end the running copies."""
		with (
			patch("gui._installerGui._isOtherNVDARunning", return_value=isOtherNVDARunning),
			patch("gui._installerGui._confirmTerminateRunningNVDA", return_value=True),
		):
			installerGui.doInstall(isUpdate=True)
		self.execElevatedMock.assert_called_once_with(
			installerGui.config.SLAVE_FILENAME,
			["install", "1", "0", expected],
			wait=True,
			handleAlreadyElevated=True,
		)

	def test_noFailsInstallation(self):
		"""Answering No closes the progress dialog, shows the installation failed error and doesn't install."""
		with patch("gui._installerGui._confirmTerminateRunningNVDA", return_value=False):
			installerGui.doInstall(isUpdate=True)
		self.progressDialogMock.return_value.done.assert_called_once_with()
		self.errorMock.assert_called_once_with()
		self.execElevatedMock.assert_not_called()

	@parameterized.expand((("freshInstall", False, False), ("silent", True, True)))
	def test_neverAsks(self, _name: str, isUpdate: bool, silent: bool):
		"""Fresh and silent installations never ask and never end running copies."""
		with patch("gui._installerGui._confirmTerminateRunningNVDA") as confirmMock:
			installerGui.doInstall(isUpdate=isUpdate, silent=silent)
		confirmMock.assert_not_called()
		self.progressDialogMock.return_value.setStep.assert_called_once_with(installer._InstallStep.ELEVATE)
		self.assertEqual(self.execElevatedMock.call_args.args[1][3], "0")

	def test_reportsWaitAndElevateSteps(self):
		"""The progress dialog reports the wait step while looking for running copies, then the elevate step."""
		with patch("gui._installerGui._confirmTerminateRunningNVDA", return_value=True):
			installerGui.doInstall(isUpdate=True)
		self.assertEqual(
			self.progressDialogMock.return_value.setStep.call_args_list,
			[call(installer._InstallStep.WAIT_FOR_RUNNING_COPIES), call(installer._InstallStep.ELEVATE)],
		)

	def test_alreadyElevated_skipsElevateStep(self):
		"""When NVDA already runs as administrator, the progress dialog doesn't report the elevate step."""
		self.isUserAnAdminMock.return_value = True
		with patch("gui._installerGui._confirmTerminateRunningNVDA", return_value=True):
			installerGui.doInstall(isUpdate=True)
		self.progressDialogMock.return_value.setStep.assert_called_once_with(
			installer._InstallStep.WAIT_FOR_RUNNING_COPIES,
		)


class _ShouldWarnBeforeUpdateFactors(NamedTuple):
	remoteEnabled: bool
	isConnectedAsFollower: bool
	isUserAnAdmin: bool
	expectedReturn: bool = False


class testFollowerWarning(unittest.TestCase):
	@parameterized.expand(
		(
			_ShouldWarnBeforeUpdateFactors(
				remoteEnabled=False,
				isConnectedAsFollower=False,
				isUserAnAdmin=False,
			),
			_ShouldWarnBeforeUpdateFactors(
				remoteEnabled=False,
				isConnectedAsFollower=False,
				isUserAnAdmin=True,
			),
			_ShouldWarnBeforeUpdateFactors(
				remoteEnabled=False,
				isConnectedAsFollower=True,
				isUserAnAdmin=False,
			),
			_ShouldWarnBeforeUpdateFactors(
				remoteEnabled=False,
				isConnectedAsFollower=True,
				isUserAnAdmin=True,
			),
			_ShouldWarnBeforeUpdateFactors(
				remoteEnabled=True,
				isConnectedAsFollower=False,
				isUserAnAdmin=False,
			),
			_ShouldWarnBeforeUpdateFactors(
				remoteEnabled=True,
				isConnectedAsFollower=False,
				isUserAnAdmin=True,
			),
			_ShouldWarnBeforeUpdateFactors(
				remoteEnabled=True,
				isConnectedAsFollower=True,
				isUserAnAdmin=False,
				expectedReturn=True,
			),
			_ShouldWarnBeforeUpdateFactors(
				remoteEnabled=True,
				isConnectedAsFollower=True,
				isUserAnAdmin=True,
			),
		),
	)
	def test_shouldWarnBeforeUpdate(
		self,
		remoteEnabled: bool,
		isConnectedAsFollower: bool,
		isUserAnAdmin: bool,
		expectedReturn: bool,
	):
		with (
			patch("winBindings.shell32.IsUserAnAdmin", return_value=isUserAnAdmin),
			patch(
				"_remoteClient.client.RemoteClient",
				isConnectedAsFollower=isConnectedAsFollower,
			) as patchedRemoteClient,
			patch.dict(
				"_remoteClient.__dict__",
				_remoteClient=patchedRemoteClient if remoteEnabled else None,
			),
		):
			self.assertEqual(installerGui._shouldWarnBeforeUpdate(), expectedReturn)


class Test_comparePreviousInstall(unittest.TestCase):
	def test_freshInstall_whenNoInstallDirsExist(self):
		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value="C:\\Program Files\\NVDA",
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value="C:\\Program Files (x86)\\NVDA",
			),
			patch("_installer.os.path.isdir", return_value=False),
			patch("_installer.fileUtils.getFileVersionInfo") as getVersionMock,
		):
			result = installer._comparePreviousInstall()
			self.assertEqual(result, installer.ComparisonState.FRESH_INSTALL)
			getVersionMock.assert_not_called()

	def test_unknown_whenOldVersionLookupFails_inInstallDir(self):
		installDir = "C:\\Program Files\\NVDA"
		oldSlavePath = str(pathlib.Path(installDir) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path == installDir

		def _getVersion(path: str, field: str):
			if path == oldSlavePath:
				raise OSError("locked")
			self.fail("Current version lookup should not occur when old version lookup fails.")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value="C:\\Program Files (x86)\\NVDA",
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.UNKNOWN)

	def test_unknown_whenOldVersionLookupFails_inX86InstallDir(self):
		installDir = "C:\\Program Files\\NVDA"
		installDirX86 = "C:\\Program Files (x86)\\NVDA"
		oldSlavePathX86 = str(pathlib.Path(installDirX86) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path == installDirX86

		def _getVersion(path: str, field: str):
			if path == oldSlavePathX86:
				raise RuntimeError("bad version metadata")
			self.fail("Current version lookup should not occur when old version lookup fails.")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value=installDirX86,
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.UNKNOWN)

	def test_unknown_whenCurrentVersionLookupFails(self):
		installDir = "C:\\Program Files\\NVDA"
		oldSlavePath = str(pathlib.Path(installDir) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path == installDir

		def _getVersion(path: str, field: str):
			if path == oldSlavePath:
				return {"FileVersion": "2025.1.0"}
			if path == "nvda_slave.exe":
				raise OSError("missing current executable version")
			self.fail(f"Unexpected path: {path}")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value=None,
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.UNKNOWN)

	def test_unknown_whenVersionParsingFails(self):
		installDir = "C:\\Program Files\\NVDA"
		oldSlavePath = str(pathlib.Path(installDir) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path == installDir

		def _getVersion(path: str, field: str):
			if path == oldSlavePath:
				return {"FileVersion": None}
			if path == "nvda_slave.exe":
				return {"FileVersion": "2025.1.0"}
			self.fail(f"Unexpected path: {path}")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value=None,
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.UNKNOWN)

	def test_unknown_whenPreviousVersionContainsPrereleaseTag(self):
		installDir = "C:\\Program Files\\NVDA"
		oldSlavePath = str(pathlib.Path(installDir) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path == installDir

		def _getVersion(path: str, field: str):
			if path == oldSlavePath:
				return {"FileVersion": "2026.1.beta1"}
			if path == "nvda_slave.exe":
				return {"FileVersion": "2025.1.0"}
			self.fail(f"Unexpected path: {path}")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value=None,
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.UNKNOWN)

	def test_downgrade_whenPreviousInstallIsNewer(self):
		installDir = "C:\\Program Files\\NVDA"
		oldSlavePath = str(pathlib.Path(installDir) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path == installDir

		def _getVersion(path: str, field: str):
			if path == oldSlavePath:
				return {"FileVersion": "2026.1.0"}
			if path == "nvda_slave.exe":
				return {"FileVersion": "2025.1.0"}
			self.fail(f"Unexpected path: {path}")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value=None,
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.DOWNGRADE)

	def test_upgrade_whenPreviousInstallIsOlder(self):
		installDir = "C:\\Program Files\\NVDA"
		oldSlavePath = str(pathlib.Path(installDir) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path == installDir

		def _getVersion(path: str, field: str):
			if path == oldSlavePath:
				return {"FileVersion": "2024.4.0"}
			if path == "nvda_slave.exe":
				return {"FileVersion": "2025.1.0"}
			self.fail(f"Unexpected path: {path}")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value=None,
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.UPGRADE)

	def test_reinstall_whenVersionsAreEqual(self):
		installDir = "C:\\Program Files\\NVDA"
		oldSlavePath = str(pathlib.Path(installDir) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path == installDir

		def _getVersion(path: str, field: str):
			if path == oldSlavePath:
				return {"FileVersion": "2025.1.0"}
			if path == "nvda_slave.exe":
				return {"FileVersion": "2025.1.0"}
			self.fail(f"Unexpected path: {path}")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value=None,
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.REINSTALL)

	def test_prefersPrimaryInstallDir_whenBothPrimaryAndX86Exist(self):
		installDir = "C:\\Program Files\\NVDA"
		installDirX86 = "C:\\Program Files (x86)\\NVDA"
		oldSlavePath = str(pathlib.Path(installDir) / "nvda_slave.exe")
		oldSlavePathX86 = str(pathlib.Path(installDirX86) / "nvda_slave.exe")

		def _isdir(path: str) -> bool:
			return path in (installDir, installDirX86)

		def _getVersion(path: str, field: str):
			if path == oldSlavePath:
				return {"FileVersion": "2024.4.0"}
			if path == oldSlavePathX86:
				self.fail("x86 install path should not be used when primary install dir exists.")
			if path == "nvda_slave.exe":
				return {"FileVersion": "2025.1.0"}
			self.fail(f"Unexpected path: {path}")

		with (
			patch.object(
				installer.WritePaths.__class__,
				"installDir",
				new_callable=PropertyMock,
				return_value=installDir,
			),
			patch.object(
				installer.WritePaths.__class__,
				"_installDirX86",
				new_callable=PropertyMock,
				return_value=installDirX86,
			),
			patch("_installer.os.path.isdir", side_effect=_isdir),
			patch(
				"_installer.fileUtils.getFileVersionInfo",
				side_effect=_getVersion,
			),
		):
			self.assertEqual(installer._comparePreviousInstall(), installer.ComparisonState.UPGRADE)


class Test_validatePortableDirectory(unittest.TestCase):
	"""Tests for the destination directory check in the Create Portable NVDA dialog (#20159)."""

	def test_emptyDirectory_raises(self):
		with self.assertRaises(DisplayableError) as cm:
			installerGui._validatePortableDirectory("")
		self.assertIn("Please specify a directory", cm.exception.displayMessage)

	@parameterized.expand(
		[
			("bareDrive", "D:", "D:"),
			("lowercaseBareDrive", "c:", "c:"),
			("driveRelativeFolder", "D:folder", "D:"),
		],
	)
	def test_driveWithoutBackslash_raisesDriveMessage(self, _name: str, path: str, drive: str):
		with self.assertRaises(DisplayableError) as cm:
			installerGui._validatePortableDirectory(path)
		message = cm.exception.displayMessage
		self.assertIn(f"use {drive}\\ for the root of the drive", message)
		self.assertIn(f"Current path: {path}.", message)

	@parameterized.expand(
		[
			("relativeFolder", "folder"),
			("rootedWithoutDrive", "\\folder"),
		],
	)
	def test_pathWithoutDrive_raisesGeneralMessage(self, _name: str, path: str):
		with self.assertRaises(DisplayableError) as cm:
			installerGui._validatePortableDirectory(path)
		message = cm.exception.displayMessage
		self.assertIn("(e.g. C:\\)", message)
		self.assertNotIn("The drive letter must be followed by a backslash", message)

	@parameterized.expand(
		[
			("driveRoot", "D:\\", "D:\\"),
			("driveFolder", "D:\\portable\\NVDA", "D:\\portable\\NVDA"),
			("uncShare", "\\\\server\\share\\NVDA", "\\\\server\\share\\NVDA"),
		],
	)
	def test_absolutePath_returnsPath(self, _name: str, path: str, expected: str):
		self.assertEqual(installerGui._validatePortableDirectory(path), expected)

	def test_systemVariable_isExpanded(self):
		with patch.dict(os.environ, {"NVDA_TEST_PORTABLE_DIR": "D:\\portable"}):
			self.assertEqual(
				installerGui._validatePortableDirectory("%NVDA_TEST_PORTABLE_DIR%\\NVDA"),
				"D:\\portable\\NVDA",
			)


class Test_walkProgramFiles(unittest.TestCase):
	def setUp(self) -> None:
		self._tempDir = tempfile.TemporaryDirectory()
		for relPath in (
			"nvda.exe",
			"nvda_slave.exe",
			"userConfig/nvda.ini",
			"systemConfig/nvda.ini",
			"lib/nvda.exe",
			"lib/userConfig/file.txt",
		):
			path = pathlib.Path(self._tempDir.name, relPath)
			path.parent.mkdir(parents=True, exist_ok=True)
			path.touch()
		pathlib.Path(self._tempDir.name, "emptyDir").mkdir()

	def tearDown(self) -> None:
		self._tempDir.cleanup()

	def test_skipsConfigDirectoriesAndNvdaExeOnlyAtTopLevel(self):
		self.assertEqual(
			{relDir: set(fileNames) for relDir, fileNames in installer._walkProgramFiles(self._tempDir.name)},
			{
				".": {"nvda_slave.exe"},
				"lib": {"nvda.exe"},
				os.path.join("lib", "userConfig"): {"file.txt"},
				"emptyDir": set(),
			},
		)


class Test_InstallingOverNewerVersionDialog_warningText(unittest.TestCase):
	"""Tests for the warning shown when installing over a newer or unknown version of NVDA."""

	_DOWNGRADE_START = "You are attempting to install an earlier version of NVDA"
	_CONFIG_RESET = "your configuration will be reset to factory defaults"

	def _getWarningText(
		self,
		dialogClass: type[installerGui.InstallingOverNewerVersionDialog],
		*,
		isLauncher: bool,
		baseConfigError: bool,
		installState: installer.ComparisonState = installer.ComparisonState.DOWNGRADE,
	) -> str:
		# Construct the Python object only; the warning text does not depend on the native dialog.
		dialog = dialogClass.__new__(dialogClass)
		dialog.installState = installState
		with (
			patch.object(installerGui.globalVars.appArgs, "launcher", isLauncher),
			patch.object(installerGui.config.conf, "baseConfigError", baseConfigError),
		):
			return dialog._warningText

	@parameterized.expand(
		[
			("launcherWithConfigError", True, True, True),
			("launcherWithValidConfig", True, False, False),
			("runningCopyWithConfigError", False, True, False),
		],
	)
	def test_installer_configResetWarning(
		self,
		_name: str,
		isLauncher: bool,
		baseConfigError: bool,
		shouldWarn: bool,
	):
		text = self._getWarningText(
			installerGui.InstallingOverNewerVersionDialog,
			isLauncher=isLauncher,
			baseConfigError=baseConfigError,
		)
		self.assertTrue(text.startswith(self._DOWNGRADE_START))
		self.assertEqual(self._CONFIG_RESET in text, shouldWarn)

	def test_installer_unknownVersion_configResetWarning(self):
		text = self._getWarningText(
			installerGui.InstallingOverNewerVersionDialog,
			isLauncher=True,
			baseConfigError=True,
			installState=installer.ComparisonState.UNKNOWN,
		)
		self.assertTrue(text.startswith("An existing NVDA installation has been detected"))
		self.assertIn(self._CONFIG_RESET, text)

	def test_portableCopy_neverWarnsAboutConfigReset(self):
		text = self._getWarningText(
			installerGui.PortableCopyOverNewerVersionDialog,
			isLauncher=True,
			baseConfigError=True,
		)
		self.assertTrue(text.startswith("You are attempting to replace an existing portable copy"))
		self.assertNotIn(self._CONFIG_RESET, text)
