# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Mohamad Mehdi Hashembeigi
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for :class:`gui.addonStoreGui.controls.messageDialogs.UpdatableAddonsDialog`."""

import unittest
from collections.abc import Callable
from typing import Any, cast
from unittest.mock import Mock, patch

import wx
from config.configFlags import AddonsAutomaticUpdate
from gui.addonStoreGui.controls import messageDialogs
from gui.addonStoreGui.controls.messageDialogs import UpdatableAddonsDialog


class TestUpdatableAddonsDialogSingleton(unittest.TestCase):
	@staticmethod
	def _destroyWindow(window: wx.Window) -> None:
		if window and not window.IsBeingDeleted():
			window.Destroy()

	def setUp(self) -> None:
		self.app: wx.AppConsole = wx.GetApp() or wx.App(False)
		self.parentFrame: wx.Frame = wx.Frame(None)
		self.addCleanup(self._destroyWindow, self.parentFrame)
		UpdatableAddonsDialog._clearInstance()

	def tearDown(self) -> None:
		UpdatableAddonsDialog._clearInstance()

	def _createDialog(self) -> UpdatableAddonsDialog:
		with (
			patch.object(UpdatableAddonsDialog, "_setupUI"),
			patch.object(UpdatableAddonsDialog, "Raise"),
			patch.object(UpdatableAddonsDialog, "SetFocus"),
		):
			dialog = UpdatableAddonsDialog(self.parentFrame, cast(Any, [Mock()]))
		self.addCleanup(self._destroyWindow, dialog)
		return dialog

	def test_checkSkipsWhenDialogAlreadyOpen(self) -> None:
		existingDialog = self._createDialog()
		self.assertIs(UpdatableAddonsDialog._getActiveInstance(), existingDialog)
		assert messageDialogs.config.conf is not None
		mockDataManager = Mock()

		with (
			patch.object(messageDialogs.NVDAState, "shouldWriteToDisk", return_value=True),
			patch.dict(
				messageDialogs.config.conf["addonStore"],
				{"automaticUpdates": AddonsAutomaticUpdate.NOTIFY},
			),
			patch.object(messageDialogs, "addonDataManager", mockDataManager),
			patch.object(messageDialogs.wx, "CallAfter") as mockCallAfter,
		):
			UpdatableAddonsDialog._checkForUpdatableAddons()

		mockDataManager._addonsPendingUpdate.assert_not_called()
		mockCallAfter.assert_not_called()
		self.assertIs(UpdatableAddonsDialog._getActiveInstance(), existingDialog)

	def test_concurrentChecksCreateOnlyOneDialog(self) -> None:
		queuedCallbacks: list[Callable[[], None]] = []
		shownDialogs: list[UpdatableAddonsDialog] = []
		fakeAddon = Mock()
		mockDataManager = Mock()
		mockDataManager._addonsPendingUpdate.return_value = [fakeAddon]
		assert messageDialogs.config.conf is not None

		def fakeDisplayModal(dialog: UpdatableAddonsDialog) -> int:
			shownDialogs.append(dialog)
			self.addCleanup(self._destroyWindow, dialog)
			# Simulate a second queued callback running while the first modal dialog is still open.
			if len(queuedCallbacks) > 1:
				queuedCallbacks[1]()
			return wx.ID_CLOSE

		with (
			patch.object(messageDialogs.NVDAState, "shouldWriteToDisk", return_value=True),
			patch.dict(
				messageDialogs.config.conf["addonStore"],
				{"automaticUpdates": AddonsAutomaticUpdate.NOTIFY},
			),
			patch.object(messageDialogs, "addonDataManager", mockDataManager),
			patch.object(messageDialogs.wx, "CallAfter", side_effect=queuedCallbacks.append),
			patch.object(messageDialogs.winsound, "MessageBeep") as mockBeep,
			patch.object(messageDialogs, "displayDialogAsModal", side_effect=fakeDisplayModal) as mockModal,
			patch.object(messageDialogs.gui, "mainFrame", self.parentFrame),
			patch.object(UpdatableAddonsDialog, "_setupUI"),
			patch.object(UpdatableAddonsDialog, "Raise"),
			patch.object(UpdatableAddonsDialog, "SetFocus"),
		):
			# Two background checks complete before the GUI thread runs either callback.
			UpdatableAddonsDialog._checkForUpdatableAddons()
			UpdatableAddonsDialog._checkForUpdatableAddons()
			self.assertEqual(len(queuedCallbacks), 2)

			queuedCallbacks[0]()

		self.assertEqual(len(shownDialogs), 1)
		mockBeep.assert_called_once()
		mockModal.assert_called_once_with(shownDialogs[0])
		self.assertIsNone(UpdatableAddonsDialog._getActiveInstance())

	def test_checkCreatesDialogAgainAfterPreviousDialogCloses(self) -> None:
		queuedCallbacks: list[Callable[[], None]] = []
		shownDialogs: list[UpdatableAddonsDialog] = []
		fakeAddon = Mock()
		mockDataManager = Mock()
		mockDataManager._addonsPendingUpdate.return_value = [fakeAddon]
		assert messageDialogs.config.conf is not None

		def fakeDisplayModal(dialog: UpdatableAddonsDialog) -> int:
			shownDialogs.append(dialog)
			self.addCleanup(self._destroyWindow, dialog)
			return wx.ID_CLOSE

		with (
			patch.object(messageDialogs.NVDAState, "shouldWriteToDisk", return_value=True),
			patch.dict(
				messageDialogs.config.conf["addonStore"],
				{"automaticUpdates": AddonsAutomaticUpdate.NOTIFY},
			),
			patch.object(messageDialogs, "addonDataManager", mockDataManager),
			patch.object(messageDialogs.wx, "CallAfter", side_effect=queuedCallbacks.append),
			patch.object(messageDialogs.winsound, "MessageBeep") as mockBeep,
			patch.object(messageDialogs, "displayDialogAsModal", side_effect=fakeDisplayModal) as mockModal,
			patch.object(messageDialogs.gui, "mainFrame", self.parentFrame),
			patch.object(UpdatableAddonsDialog, "_setupUI"),
			patch.object(UpdatableAddonsDialog, "Raise"),
			patch.object(UpdatableAddonsDialog, "SetFocus"),
		):
			UpdatableAddonsDialog._checkForUpdatableAddons()
			queuedCallbacks.pop()()
			self.assertIsNone(UpdatableAddonsDialog._getActiveInstance())

			UpdatableAddonsDialog._checkForUpdatableAddons()
			queuedCallbacks.pop()()

		self.assertEqual(len(shownDialogs), 2)
		self.assertEqual(mockBeep.call_count, 2)
		self.assertEqual(mockModal.call_count, 2)
		self.assertIsNone(UpdatableAddonsDialog._getActiveInstance())

	def test_destroyedDialogIsClearedAutomatically(self) -> None:
		dialog = self._createDialog()
		self.assertIs(UpdatableAddonsDialog._getActiveInstance(), dialog)

		dialog.Destroy()
		wx.Yield()

		self.assertIsNone(UpdatableAddonsDialog._getActiveInstance())
		self.assertIsNone(UpdatableAddonsDialog._instance)

	def test_onOpenStoreButtonClearsInstanceAndDestroysDialog(self) -> None:
		dialog = self._createDialog()
		fakeMainFrame = Mock()

		with (
			patch.object(messageDialogs.gui, "mainFrame", fakeMainFrame),
			patch.object(messageDialogs.wx, "CallLater") as mockCallLater,
			patch.object(wx.Dialog, "EndModal") as mockEndModal,
			patch.object(wx.Dialog, "DestroyLater") as mockDestroyLater,
		):
			dialog.onOpenStoreButton(Mock())

		self.assertIsNone(UpdatableAddonsDialog._getActiveInstance())
		mockCallLater.assert_called_once_with(100, fakeMainFrame.onAddonStoreUpdatableCommand, None)
		mockEndModal.assert_called_once_with(wx.ID_CLOSE)
		mockDestroyLater.assert_called_once_with()

	def test_automaticUpdateModeStillRunsWhenNotificationDialogOpen(self) -> None:
		self._createDialog()
		fakeAddon = Mock()
		mockDataManager = Mock()
		mockDataManager._addonsPendingUpdate.return_value = [fakeAddon]
		assert messageDialogs.config.conf is not None

		with (
			patch.object(messageDialogs.NVDAState, "shouldWriteToDisk", return_value=True),
			patch.dict(
				messageDialogs.config.conf["addonStore"],
				{"automaticUpdates": AddonsAutomaticUpdate.UPDATE},
			),
			patch.object(messageDialogs, "addonDataManager", mockDataManager),
			patch.object(messageDialogs.wx, "CallAfter") as mockCallAfter,
			patch.object(messageDialogs.threading, "Thread") as mockThread,
		):
			UpdatableAddonsDialog._checkForUpdatableAddons()

		mockDataManager._addonsPendingUpdate.assert_called_once()
		mockCallAfter.assert_called_once()
		mockThread.assert_called_once()
		mockThread.return_value.start.assert_called_once()

	def test_updateModeChangedToDisabledDuringCheckDiscardsResult(self) -> None:
		fakeAddon = Mock()
		mockDataManager = Mock()
		assert messageDialogs.config.conf is not None
		addonStoreConf = messageDialogs.config.conf["addonStore"]

		def changeSettingDuringLookup(_onDisplayableError: Any) -> list[Any]:
			addonStoreConf["automaticUpdates"] = AddonsAutomaticUpdate.DISABLED
			return [fakeAddon]

		mockDataManager._addonsPendingUpdate.side_effect = changeSettingDuringLookup

		with (
			patch.object(messageDialogs.NVDAState, "shouldWriteToDisk", return_value=True),
			patch.dict(
				addonStoreConf,
				{"automaticUpdates": AddonsAutomaticUpdate.UPDATE},
			),
			patch.object(messageDialogs, "addonDataManager", mockDataManager),
			patch.object(messageDialogs.wx, "CallAfter") as mockCallAfter,
			patch.object(messageDialogs.threading, "Thread") as mockThread,
		):
			UpdatableAddonsDialog._checkForUpdatableAddons()

		mockCallAfter.assert_not_called()
		mockThread.assert_not_called()

	def test_updateModeChangedToNotifyDuringCheckDiscardsResult(self) -> None:
		fakeAddon = Mock()
		mockDataManager = Mock()
		assert messageDialogs.config.conf is not None
		addonStoreConf = messageDialogs.config.conf["addonStore"]

		def changeSettingDuringLookup(_onDisplayableError: Any) -> list[Any]:
			addonStoreConf["automaticUpdates"] = AddonsAutomaticUpdate.NOTIFY
			return [fakeAddon]

		mockDataManager._addonsPendingUpdate.side_effect = changeSettingDuringLookup

		with (
			patch.object(messageDialogs.NVDAState, "shouldWriteToDisk", return_value=True),
			patch.dict(
				addonStoreConf,
				{"automaticUpdates": AddonsAutomaticUpdate.UPDATE},
			),
			patch.object(messageDialogs, "addonDataManager", mockDataManager),
			patch.object(messageDialogs.wx, "CallAfter") as mockCallAfter,
			patch.object(messageDialogs.threading, "Thread") as mockThread,
		):
			UpdatableAddonsDialog._checkForUpdatableAddons()

		mockCallAfter.assert_not_called()
		mockThread.assert_not_called()

	def test_configClearedDuringCheckDiscardsResult(self) -> None:
		fakeAddon = Mock()
		mockDataManager = Mock()
		assert messageDialogs.config.conf is not None
		originalConf = messageDialogs.config.conf

		def clearConfigDuringLookup(_onDisplayableError: Any) -> list[Any]:
			messageDialogs.config.conf = None
			return [fakeAddon]

		mockDataManager._addonsPendingUpdate.side_effect = clearConfigDuringLookup

		with (
			patch.object(messageDialogs.NVDAState, "shouldWriteToDisk", return_value=True),
			patch.dict(
				originalConf["addonStore"],
				{"automaticUpdates": AddonsAutomaticUpdate.UPDATE},
			),
			patch.object(messageDialogs.config, "conf", originalConf),
			patch.object(messageDialogs, "addonDataManager", mockDataManager),
			patch.object(messageDialogs.wx, "CallAfter") as mockCallAfter,
			patch.object(messageDialogs.threading, "Thread") as mockThread,
		):
			UpdatableAddonsDialog._checkForUpdatableAddons()

		mockCallAfter.assert_not_called()
		mockThread.assert_not_called()

	def test_queuedNotificationSkippedWhenDisabledBeforeDialogRuns(self) -> None:
		queuedCallbacks: list[Callable[[], None]] = []
		fakeAddon = Mock()
		mockDataManager = Mock()
		mockDataManager._addonsPendingUpdate.return_value = [fakeAddon]
		assert messageDialogs.config.conf is not None
		addonStoreConf = messageDialogs.config.conf["addonStore"]

		with (
			patch.object(messageDialogs.NVDAState, "shouldWriteToDisk", return_value=True),
			patch.dict(
				addonStoreConf,
				{"automaticUpdates": AddonsAutomaticUpdate.NOTIFY},
			),
			patch.object(messageDialogs, "addonDataManager", mockDataManager),
			patch.object(messageDialogs.wx, "CallAfter", side_effect=queuedCallbacks.append),
			patch.object(messageDialogs.winsound, "MessageBeep") as mockBeep,
			patch.object(messageDialogs, "displayDialogAsModal") as mockModal,
			patch.object(messageDialogs.gui, "mainFrame", self.parentFrame),
		):
			UpdatableAddonsDialog._checkForUpdatableAddons()
			self.assertEqual(len(queuedCallbacks), 1)

			addonStoreConf["automaticUpdates"] = AddonsAutomaticUpdate.DISABLED
			queuedCallbacks[0]()

		mockBeep.assert_not_called()
		mockModal.assert_not_called()
		self.assertIsNone(UpdatableAddonsDialog._getActiveInstance())
