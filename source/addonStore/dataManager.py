# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2022-2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

import json
import os
import pathlib
import threading
from copy import deepcopy
from json import JSONDecodeError
from typing import TYPE_CHECKING

import addonAPIVersion
import config
import languageHandler
import NVDAState
import requests
from baseObject import AutoPropertyObject
from core import callLater
from logHandler import log
from NVDAState import WritePaths
from requests.structures import CaseInsensitiveDict

from .models.addon import (
	AddonStoreModel,
	CachedAddonsModel,
	InstalledAddonStoreModel,
	_createAddonGUICollection,
	_createInstalledStoreModelFromData,
	_createStoreCollectionFromJson,
)
from .models.channel import Channel
from .models.status import AvailableAddonStatus, _canUpdateAddon, _StatusFilterKey, getStatus
from .network import (
	_LATEST_API_VER,
	_getAddonStoreURL,
	_getCacheHashURL,
	_getCurrentApiVersionForURL,
)
from .settings import _AddonStoreSettings

if TYPE_CHECKING:
	from addonHandler import Addon as AddonHandlerModel  # noqa: I001

	# AddonGUICollectionT must only be imported when TYPE_CHECKING
	from .models.addon import AddonGUICollectionT, _AddonGUIModel, _AddonStoreModel
	from gui.addonStoreGui.viewModels.addonList import AddonListItemVM
	from gui.message import DisplayableError


addonDataManager: _DataManager | None = None
FETCH_TIMEOUT_S = 120  # seconds


def initialize():
	global addonDataManager
	log.debug("initializing addonStore data manager")
	addonDataManager = _DataManager()


def terminate():
	global addonDataManager
	addonDataManager.terminate()
	log.debug("terminating addonStore data manager")
	addonDataManager = None


class _DataManager:
	_cacheLatestFilename: str = "_cachedLatestAddons.json"
	_cacheCompatibleFilename: str = "_cachedCompatibleAddons.json"
	_downloadsPendingInstall: set[tuple[AddonListItemVM[_AddonStoreModel], os.PathLike]] = set()  # noqa: RUF012
	_downloadsPendingCompletion: set[AddonListItemVM[_AddonStoreModel]] = set()  # noqa: RUF012

	def __init__(self):
		self._lang = languageHandler.getLanguage()
		self._preferredChannel = Channel.ALL
		self._cacheLatestFile = os.path.join(WritePaths.addonStoreDir, _DataManager._cacheLatestFilename)
		self._cacheCompatibleFile = os.path.join(
			WritePaths.addonStoreDir,
			_DataManager._cacheCompatibleFilename,
		)
		self._installedAddonDataCacheDir = WritePaths.addonsDir

		if NVDAState.shouldWriteToDisk():
			# ensure caching dirs exist
			pathlib.Path(WritePaths.addonStoreDir).mkdir(parents=True, exist_ok=True)
			pathlib.Path(self._installedAddonDataCacheDir).mkdir(parents=True, exist_ok=True)

		self.storeSettings = _AddonStoreSettings()
		self._latestAddonCache: CachedAddonsModel | None = None
		self._compatibleAddonCache: CachedAddonsModel | None = None
		self._cacheLock = threading.Lock()
		"""Lock for synchronizing access to the _latestAddonCache and _compatibleAddonCache."""
		self._installedAddonsCache = _InstalledAddonsCache()
		# Load disk caches and fetch available add-ons in a background thread
		self._initialiseAvailableAddonsThread = threading.Thread(
			target=self._initialiseAvailableAddons,
			name="initialiseAvailableAddons",
			daemon=True,
		)
		self._initialiseAvailableAddonsThread.start()

	def terminate(self):
		if NVDAState.shouldWriteToDisk():
			self.storeSettings.save()
		if self._initialiseAvailableAddonsThread.is_alive():
			self._initialiseAvailableAddonsThread.join(timeout=1)
		if self._initialiseAvailableAddonsThread.is_alive():
			log.debugWarning("initialiseAvailableAddons thread did not terminate immediately")

	def _initialiseAvailableAddons(self):
		# Load disk caches here so the main thread isn't blocked by JSON parsing
		with self._cacheLock:
			self._latestAddonCache = self._getCachedAddonData(self._cacheLatestFile)
			self._compatibleAddonCache = self._getCachedAddonData(self._cacheCompatibleFile)
		self.getLatestCompatibleAddons()

	def _getLatestAddonsDataForVersion(self, apiVersion: str) -> bytes | None:
		url = _getAddonStoreURL(self._preferredChannel, self._lang, apiVersion)
		try:
			log.debug(f"Fetching add-on data from {url}")
			response = requests.get(url, timeout=FETCH_TIMEOUT_S)
		except requests.exceptions.RequestException as e:
			log.debugWarning(f"Unable to fetch addon data: {e}")
			return None
		if response.status_code != requests.codes.OK:
			log.error(
				f"Unable to get data from API ({url}), response ({response.status_code}): {response.content}",
			)
			return None
		return response.content

	def _getCacheHash(self) -> str | None:
		url = _getCacheHashURL()
		try:
			log.debug(f"Fetching add-on data from {url}")
			response = requests.get(url, timeout=FETCH_TIMEOUT_S)
		except requests.exceptions.RequestException as e:
			log.debugWarning(f"Unable to get cache hash: {e}")
			return None
		if response.status_code != requests.codes.OK:
			log.error(
				f"Unable to get data from API ({url}), response ({response.status_code}): {response.content}",
			)
			return None
		cacheHash = response.json()
		return cacheHash

	def _cacheCompatibleAddons(self, addonData: str, cacheHash: str | None):
		if not NVDAState.shouldWriteToDisk():
			return
		if not addonData or not cacheHash:
			return
		cacheData = {
			"cacheHash": cacheHash,
			"data": addonData,
			"cachedLanguage": self._lang,
			"nvdaAPIVersion": addonAPIVersion.CURRENT,
		}
		with open(self._cacheCompatibleFile, "w", encoding="utf-8") as cacheFile:
			json.dump(cacheData, cacheFile, ensure_ascii=False)

	def _cacheLatestAddons(self, addonData: str, cacheHash: str | None):
		if not NVDAState.shouldWriteToDisk():
			return
		if not addonData or not cacheHash:
			return
		cacheData = {
			"cacheHash": cacheHash,
			"data": addonData,
			"cachedLanguage": self._lang,
			"nvdaAPIVersion": _LATEST_API_VER,
		}
		with open(self._cacheLatestFile, "w", encoding="utf-8") as cacheFile:
			json.dump(cacheData, cacheFile, ensure_ascii=False)

	def _getCachedAddonData(self, cacheFilePath: str) -> CachedAddonsModel | None:
		if not os.path.exists(cacheFilePath):
			return None
		try:
			with open(cacheFilePath, "r", encoding="utf-8") as cacheFile:
				cacheData = json.load(cacheFile)
		except Exception:
			log.exception("Invalid add-on store cache")
			if NVDAState.shouldWriteToDisk():
				os.remove(cacheFilePath)
			return None
		try:
			data = cacheData["data"]
			cachedAddonData = _createStoreCollectionFromJson(data)
			cacheHash = cacheData["cacheHash"]
			cachedLanguage = cacheData["cachedLanguage"]
			nvdaAPIVersion = cacheData["nvdaAPIVersion"]
		except KeyError, JSONDecodeError:
			log.exception(f"Invalid add-on store cache:\n{cacheData}")
			if NVDAState.shouldWriteToDisk():
				os.remove(cacheFilePath)
			return None
		return CachedAddonsModel(
			cachedAddonData=cachedAddonData,
			cacheHash=cacheHash,
			cachedLanguage=cachedLanguage,
			nvdaAPIVersion=tuple(nvdaAPIVersion),  # loads as list,
		)

	# Translators: A title of the dialog shown when fetching add-on data from the store fails
	_updateFailureMessage = pgettext("addonStore", "Add-on data update failure")
	_updateFailureMirrorSuggestion = pgettext(
		"addonStore",
		# Translators: A suggestion of what to do when fetching add-on data from the store fails and a metadata mirror is being used.
		# {url} will be replaced with the mirror URL.
		"Make sure you are connected to the internet, and the Add-on Store mirror URL is valid.\n"
		"Mirror URL: {url}",
	)
	_updateFailureDefaultSuggestion = pgettext(
		"addonStore",
		# Translators: Presented when fetching add-on data from the store fails and the default metadata URL is being used.
		"Unable to establish a connection to the Add-on Store server.",
	)

	def getLatestCompatibleAddons(
		self,
		onDisplayableError: DisplayableError.OnDisplayableErrorT | None = None,
	) -> AddonGUICollectionT:
		cacheHash = self._getCacheHash()
		with self._cacheLock:
			currentCache = self._compatibleAddonCache
		shouldRefreshData = (
			not currentCache
			or currentCache.nvdaAPIVersion != addonAPIVersion.CURRENT
			or cacheHash is None
			or currentCache.cacheHash != cacheHash
			or currentCache.cachedLanguage != self._lang
		)
		if shouldRefreshData:
			apiData = self._getLatestAddonsDataForVersion(_getCurrentApiVersionForURL())
			if apiData:
				decodedApiData = apiData.decode()
				self._cacheCompatibleAddons(
					addonData=decodedApiData,
					cacheHash=cacheHash,
				)
				compatibleAddonsModel = CachedAddonsModel(
					cachedAddonData=_createStoreCollectionFromJson(decodedApiData),
					cacheHash=cacheHash,
					cachedLanguage=self._lang,
					nvdaAPIVersion=addonAPIVersion.CURRENT,
				)
				with self._cacheLock:
					self._compatibleAddonCache = compatibleAddonsModel
			else:
				self._do_displayError(
					onDisplayableError,
					# Translators: A message shown when fetching add-on data from the store fails
					pgettext("addonStore", "Unable to fetch latest add-on data for compatible add-ons."),
				)

		with self._cacheLock:
			cache = self._compatibleAddonCache
		if cache is None:
			return _createAddonGUICollection()
		return deepcopy(cache.cachedAddonData)

	def getLatestAddons(
		self,
		onDisplayableError: DisplayableError.OnDisplayableErrorT | None = None,
	) -> AddonGUICollectionT:
		cacheHash = self._getCacheHash()
		with self._cacheLock:
			currentCache = self._latestAddonCache
		shouldRefreshData = (
			not currentCache
			or cacheHash is None
			or currentCache.cacheHash != cacheHash
			or currentCache.cachedLanguage != self._lang
		)
		if shouldRefreshData:
			apiData = self._getLatestAddonsDataForVersion(_LATEST_API_VER)
			if apiData:
				decodedApiData = apiData.decode()
				self._cacheLatestAddons(
					addonData=decodedApiData,
					cacheHash=cacheHash,
				)
				latestAddonsModel = CachedAddonsModel(
					cachedAddonData=_createStoreCollectionFromJson(decodedApiData),
					cacheHash=cacheHash,
					cachedLanguage=self._lang,
					nvdaAPIVersion=_LATEST_API_VER,
				)
				with self._cacheLock:
					self._latestAddonCache = latestAddonsModel
			else:
				self._do_displayError(
					onDisplayableError,
					# Translators: A message shown when fetching add-on data from the store fails
					pgettext("addonStore", "Unable to fetch latest add-on data for incompatible add-ons."),
				)

		with self._cacheLock:
			cache = self._latestAddonCache
		if cache is None:
			return _createAddonGUICollection()
		return deepcopy(cache.cachedAddonData)

	def _do_displayError(
		self,
		onDisplayableError: DisplayableError.OnDisplayableErrorT | None,
		displayMessage: str,
		titleMessage: str | None = None,
	):
		"""Display a DisplayableMessage if an OnDisplayableError action is given.

		See gui.message.DisplayableError for further information.

		:param onDisplayableError: The displayable error action.
		:param displayMessage: Body of the displayable error.
		:param titleMessage: Title of the displayable error. If None, _updateFailureMessage will be used. Defaults to None.
		"""
		if onDisplayableError is None:
			return
		from gui.message import DisplayableError

		tip = (
			self._updateFailureMirrorSuggestion.format(url=url)
			if (url := config.conf["addonStore"]["baseServerURL"])
			else self._updateFailureDefaultSuggestion
		)
		displayMessage = f"{displayMessage}\n{tip}"
		displayableError = DisplayableError(displayMessage, titleMessage or self._updateFailureMessage)
		callLater(delay=0, callable=onDisplayableError.notify, displayableError=displayableError)

	def _deleteCacheInstalledAddon(self, addonId: str):
		addonCachePath = os.path.join(self._installedAddonDataCacheDir, f"{addonId}.json")
		if pathlib.Path(addonCachePath).exists():
			os.remove(addonCachePath)

	def _cacheInstalledAddon(self, addonData: AddonStoreModel):
		if not NVDAState.shouldWriteToDisk():
			return
		if not addonData:
			return
		addonCachePath = os.path.join(self._installedAddonDataCacheDir, f"{addonData.addonId}.json")
		with open(addonCachePath, "w", encoding="utf-8") as cacheFile:
			json.dump(addonData.asdict(), cacheFile, ensure_ascii=False)

	def _getCachedInstalledAddonData(self, addonId: str) -> InstalledAddonStoreModel | None:
		addonCachePath = os.path.join(self._installedAddonDataCacheDir, f"{addonId}.json")
		if not os.path.exists(addonCachePath):
			return None
		try:
			with open(addonCachePath, "r", encoding="utf-8") as cacheFile:
				cacheData = json.load(cacheFile)
		except Exception:
			log.exception(f"Invalid cached installed add-on data: {addonCachePath}")
			return None
		if not cacheData:
			return None
		return _createInstalledStoreModelFromData(cacheData)

	def _addonsPendingUpdate(
		self,
		onDisplayableError: DisplayableError.OnDisplayableErrorT | None = None,
	) -> list[_AddonGUIModel]:
		updatableAddonStatuses = {AvailableAddonStatus.UPDATE}
		addonsPendingUpdate: dict[str, _AddonGUIModel] = {}
		collections = [self.getLatestCompatibleAddons(onDisplayableError)]
		if config.conf["addonStore"]["allowIncompatibleUpdates"]:
			updatableAddonStatuses.add(AvailableAddonStatus.UPDATE_INCOMPATIBLE)
			# The latest version may be too new for this version of NVDA,
			# so this is checked as well as, rather than instead of, the latest compatible version.
			collections.append(self.getLatestAddons(onDisplayableError))
		for collection in collections:
			# Ensure add-on update channel is within the preferred update channels
			for addon in (addon for channelAddons in collection.values() for addon in channelAddons.values()):
				status = getStatus(addon, _StatusFilterKey.UPDATE)
				# Ensure add-on is updatable.
				# Legacy add-ons contain invalid metadata, so should not be offered.
				# Compatibility can't be overridden if the add-on requires a newer version of NVDA.
				if (
					status in updatableAddonStatuses
					and not addon.legacy
					and (status != AvailableAddonStatus.UPDATE_INCOMPATIBLE or addon.canOverrideCompatibility)
				):
					if (installedStoreData := addon._addonHandlerModel._addonStoreData) is not None:
						installedChannel = installedStoreData.channel
					else:
						installedChannel = Channel.EXTERNAL
					selectedUpdateChannel = addonDataManager.storeSettings.getAddonSettings(
						addon.addonId,
					).updateChannel
					availableUpdateChannels = selectedUpdateChannel._availableChannelsForAddonWithChannel(
						installedChannel,
					)
					# Ensure add-on channel is valid to update to given update preferences
					if addon.channel in availableUpdateChannels:
						if addon.name in addonsPendingUpdate:
							# See if this version is newer than the currently tracked versions
							if _canUpdateAddon(addon, addonsPendingUpdate[addon.name]):
								addonsPendingUpdate[addon.name] = addon
						else:
							addonsPendingUpdate[addon.name] = addon
		return list(addonsPendingUpdate.values())


class _InstalledAddonsCache(AutoPropertyObject):
	cachePropertiesByDefault = True

	installedAddons: CaseInsensitiveDict[AddonHandlerModel]
	installedAddonGUICollection: AddonGUICollectionT

	def _get_installedAddons(self) -> CaseInsensitiveDict[AddonHandlerModel]:
		"""
		Add-ons that have the same ID except differ in casing cause a path collision,
		as add-on IDs are installed to a case insensitive path.
		Therefore addon IDs should be treated as case insensitive.
		"""
		from addonHandler import getAvailableAddons

		return CaseInsensitiveDict({a.name: a for a in getAvailableAddons()})

	def _get_installedAddonGUICollection(self) -> AddonGUICollectionT:
		addons = _createAddonGUICollection()
		for addonId in self.installedAddons:
			addonStoreData = self.installedAddons[addonId]._addonStoreData
			if addonStoreData:
				addons[addonStoreData.channel][addonId] = addonStoreData
			else:
				addons[Channel.EXTERNAL][addonId] = self.installedAddons[addonId]._addonGuiModel
		return addons
