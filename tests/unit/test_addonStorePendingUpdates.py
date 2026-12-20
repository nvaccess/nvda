# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, BelGuan
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the list of add-ons shown in the add-on updates available dialog."""

import unittest
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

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
