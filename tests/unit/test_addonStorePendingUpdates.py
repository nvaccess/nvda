# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, BelGuan
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the list of add-ons shown in the add-on updates available dialog."""

import unittest
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, patch

from addonStore.dataManager import _DataManager
from addonStore.models.addon import _AddonGUIModel
from addonStore.models.status import AvailableAddonStatus
from gui.addonStoreGui.viewModels.store import _PendingUpdatesVM


def _makeAddon(addonId: str) -> _AddonGUIModel:
	addon = SimpleNamespace(
		addonId=addonId,
		name=addonId,
		displayName=addonId,
		listItemVMId=f"{addonId}-stable",
	)
	return cast(_AddonGUIModel, addon)


class TestPendingUpdatesVM(unittest.TestCase):
	def setUp(self):
		self.statuses = {
			"addonA": AvailableAddonStatus.UPDATE,
			"addonB": AvailableAddonStatus.UPDATE,
		}
		for patcher in (
			patch("core.callLater"),
			patch(
				"gui.addonStoreGui.viewModels.store.getStatus",
				side_effect=lambda model, context: self.statuses[model.addonId],
			),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		dataManagerPatcher = patch("gui.addonStoreGui.viewModels.store.addonDataManager")
		self.dataManager = dataManagerPatcher.start()
		self.addCleanup(dataManagerPatcher.stop)
		self.storeVM = _PendingUpdatesVM([_makeAddon("addonB"), _makeAddon("addonA")])

	def _getListedAddons(self) -> list[str]:
		listVM = self.storeVM.listVM
		return [listVM.getAddonAtIndex(i).model.addonId for i in range(listVM.getCount())]

	def test_onlyListsPendingUpdates(self):
		self.assertEqual(self._getListedAddons(), ["addonA", "addonB"])

	def test_refresh_doesNotFetchOtherUpdates(self):
		self.storeVM.refresh()
		self.assertEqual(self._getListedAddons(), ["addonA", "addonB"])
		self.dataManager.getLatestCompatibleAddons.assert_not_called()
		self.dataManager.getLatestAddons.assert_not_called()

	def test_refresh_hidesRemovedAddon(self):
		self.statuses["addonA"] = AvailableAddonStatus.PENDING_REMOVE
		self.storeVM.refresh()
		self.assertEqual(self._getListedAddons(), ["addonB"])

	def test_updateAll_updatesListedItems(self):
		listVM = self.storeVM.listVM
		listed = {listVM.getAddonAtIndex(i) for i in range(listVM.getCount())}
		with patch.object(_PendingUpdatesVM, "getAddons") as getAddons:
			self.storeVM.updateAll()
		# The same instances must be used, so that status changes are shown on the correct row.
		self.assertEqual(set(getAddons.call_args.args[0]), listed)

	def test_updateAll_retriesFailedDownload(self):
		listVM = self.storeVM.listVM
		failed = next(
			item
			for item in (listVM.getAddonAtIndex(i) for i in range(listVM.getCount()))
			if item.model.addonId == "addonA"
		)
		failed.status = AvailableAddonStatus.DOWNLOAD_FAILED
		with patch.object(_PendingUpdatesVM, "getAddons") as getAddons:
			self.storeVM.updateAll()
		self.assertIn(failed, getAddons.call_args.args[0])
		self.assertEqual(failed.status, AvailableAddonStatus.UPDATE)


class TestAddonsPendingUpdate(unittest.TestCase):
	"""Tests which add-ons are considered to have a pending update."""

	def setUp(self):
		self.conf = {"addonStore": {"allowIncompatibleUpdates": True}}
		self.dataManager = MagicMock(spec=_DataManager)
		self.dataManager.getLatestCompatibleAddons.return_value = {}
		self.dataManager.getLatestAddons.return_value = {}
		storeSettings = MagicMock()
		updateChannel = storeSettings.storeSettings.getAddonSettings.return_value.updateChannel
		updateChannel._availableChannelsForAddonWithChannel.return_value = {"stable"}
		for patcher in (
			patch("addonStore.dataManager.addonDataManager", storeSettings),
			patch("addonStore.dataManager.config", SimpleNamespace(conf=self.conf)),
			patch("addonStore.dataManager.getStatus", side_effect=lambda model, context: model.status),
			patch(
				"addonStore.dataManager._canUpdateAddon",
				side_effect=lambda addon, other: addon.version > other.version,
			),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def _makeUpdate(
		self,
		status: AvailableAddonStatus = AvailableAddonStatus.UPDATE,
		version: int = 1,
		legacy: bool = False,
		canOverrideCompatibility: bool = True,
	) -> SimpleNamespace:
		return SimpleNamespace(
			addonId="addonA",
			name="addonA",
			channel="stable",
			status=status,
			version=version,
			legacy=legacy,
			canOverrideCompatibility=canOverrideCompatibility,
			_addonHandlerModel=MagicMock(),
		)

	def _getPendingUpdates(
		self,
		compatible: SimpleNamespace | None = None,
		latest: SimpleNamespace | None = None,
	) -> list[_AddonGUIModel]:
		if compatible:
			self.dataManager.getLatestCompatibleAddons.return_value = {"stable": {"addonA": compatible}}
		if latest:
			self.dataManager.getLatestAddons.return_value = {"stable": {"addonA": latest}}
		return _DataManager._addonsPendingUpdate(self.dataManager)

	def test_compatibleUpdate(self):
		update = self._makeUpdate()
		self.assertEqual(self._getPendingUpdates(compatible=update, latest=update), [update])

	def test_legacyExcluded(self):
		legacy = self._makeUpdate(legacy=True)
		self.assertEqual(self._getPendingUpdates(compatible=legacy, latest=legacy), [])

	def test_overridableIncompatibleUpdate(self):
		update = self._makeUpdate(AvailableAddonStatus.UPDATE_INCOMPATIBLE)
		self.assertEqual(self._getPendingUpdates(latest=update), [update])

	def test_incompatibleUpdatesNotAllowed(self):
		self.conf["addonStore"]["allowIncompatibleUpdates"] = False
		update = self._makeUpdate(AvailableAddonStatus.UPDATE_INCOMPATIBLE)
		self.assertEqual(self._getPendingUpdates(latest=update), [])

	def test_tooNewUpdateExcluded(self):
		tooNew = self._makeUpdate(AvailableAddonStatus.UPDATE_INCOMPATIBLE, canOverrideCompatibility=False)
		self.assertEqual(self._getPendingUpdates(latest=tooNew), [])

	def test_tooNewUpdateDoesNotHideCompatibleUpdate(self):
		compatible = self._makeUpdate(version=1)
		tooNew = self._makeUpdate(
			AvailableAddonStatus.UPDATE_INCOMPATIBLE,
			version=2,
			canOverrideCompatibility=False,
		)
		self.assertEqual(self._getPendingUpdates(compatible=compatible, latest=tooNew), [compatible])
