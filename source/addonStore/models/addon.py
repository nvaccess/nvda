# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2022-2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

from collections.abc import Generator  # noqa: I001
import dataclasses
import json
import os
from datetime import datetime
from typing import (
	TYPE_CHECKING,
	Any,
	Protocol,
)

from requests.structures import CaseInsensitiveDict

import addonAPIVersion
import winKernel
from NVDAState import WritePaths

from .channel import Channel
from .scanResults import VirusTotalScanResults
from .status import SupportsAddonState
from .version import (
	MajorMinorPatch,
	SupportsVersionCheck,
)

if TYPE_CHECKING:
	from addonHandler import (  # noqa: I001
		Addon as AddonHandlerModel,
		AddonBase as AddonHandlerBaseModel,
		AddonManifest,
	)

	AddonGUICollectionT = dict[Channel, CaseInsensitiveDict["_AddonGUIModel"]]
	"""
	Add-ons that have the same ID except differ in casing cause a path collision,
	as add-on IDs are installed to a case insensitive path.
	Therefore addon IDs should be treated as case insensitive.
	"""


AddonHandlerModelGeneratorT = Generator["AddonHandlerModel"]


class _AddonGUIModel(SupportsAddonState, SupportsVersionCheck, Protocol):
	"""Needed to display information in add-on store.
	May come from manifest or add-on store data.
	"""

	addonId: str
	displayName: str
	description: str
	addonVersionName: str
	channel: Channel
	homepage: str | None
	changelog: str | None
	minNVDAVersion: MajorMinorPatch
	lastTestedVersion: MajorMinorPatch
	legacy: bool
	"""
	Legacy add-ons contain invalid metadata
	and should not be accessible through the add-on store.
	"""

	@property
	def minimumNVDAVersion(self) -> addonAPIVersion.AddonApiVersionT:
		"""In order to support SupportsVersionCheck"""
		return self.minNVDAVersion

	@property
	def lastTestedNVDAVersion(self) -> addonAPIVersion.AddonApiVersionT:
		"""In order to support SupportsVersionCheck"""
		return self.lastTestedVersion

	@property
	def _addonHandlerModel(self) -> AddonHandlerModel | None:
		"""Returns the Addon model tracked in addonHandler, if it exists."""
		from ..dataManager import addonDataManager

		if addonDataManager is None:
			return None
		return addonDataManager._installedAddonsCache.installedAddons.get(self.addonId)

	@property
	def name(self) -> str:
		"""In order to support SupportsVersionCheck"""
		return self.addonId

	@property
	def listItemVMId(self) -> str:
		return f"{self.addonId}-{self.channel}"

	def asdict(self) -> dict[str, Any]:
		assert dataclasses.is_dataclass(self)
		jsonData = dataclasses.asdict(self)
		jsonDataCopy = jsonData.copy()
		for field in jsonDataCopy:
			# dataclasses.asdict parses NamedTuples to JSON arrays,
			# rather than JSON object dictionaries,
			# which is expected by add-on infrastructure.
			fieldValue = getattr(self, field)
			if isinstance(fieldValue, MajorMinorPatch):
				jsonData[field] = fieldValue._asdict()
			elif isinstance(fieldValue, VirusTotalScanResults):
				jsonData["vtScanUrl"] = fieldValue.scanUrl
				jsonData[field] = fieldValue.toDict()
		return jsonData


class _AddonStoreModel(_AddonGUIModel):
	addonId: str
	displayName: str
	description: str
	addonVersionName: str
	channel: Channel
	homepage: str | None
	changelog: str | None
	minNVDAVersion: MajorMinorPatch
	lastTestedVersion: MajorMinorPatch
	legacy: bool
	publisher: str
	license: str
	licenseURL: str | None
	sourceURL: str
	URL: str
	sha256: str
	addonVersionNumber: MajorMinorPatch
	reviewURL: str | None
	submissionTime: int | None
	scanResults: VirusTotalScanResults | None = None

	@property
	def tempDownloadPath(self) -> str:
		"""
		Path where this add-on should be downloaded to.
		After download completion, the add-on is moved to cachedDownloadPath.

		Usage should be protected by AddonFileDownloader.DOWNLOAD_LOCK.
		"""
		return os.path.join(
			WritePaths.addonStoreDownloadDir,
			f"{self.name}.download",
		)

	@property
	def cachedDownloadPath(self) -> str:
		"""
		Path where this add-on file should be cached,
		after a successful download.
		A file at this path may or may not be currently installed to the NVDA system.
		"""
		return os.path.join(
			WritePaths.addonStoreDownloadDir,
			f"{self.name}-{self.addonVersionName}.nvda-addon",
		)

	@property
	def isPendingInstall(self) -> bool:
		"""True if this addon has not yet been fully installed.

		Note: That the download might not be completed yet.
		"""
		from ..dataManager import addonDataManager

		assert addonDataManager
		nameInDownloadsPendingInstall = filter(
			lambda m: m[0].model.name == self.name,
			# add-ons which have been downloaded but
			# have not been installed yet
			addonDataManager._downloadsPendingInstall,
		)
		nameInDownloadsPendingCompletion = filter(
			lambda m: m.model.name == self.name,
			# add-ons which are currently being downloaded
			# and have not been cancelled
			addonDataManager._downloadsPendingCompletion,
		)
		return (
			super().isPendingInstall
			# True if this add-on has been downloaded but
			# has not been installed yet
			or bool(next(nameInDownloadsPendingInstall, False))
			# True if this add-on is currently being downloaded
			# and the download has not been cancelled
			or bool(next(nameInDownloadsPendingCompletion, False))
		)

	@property
	def publicationDate(self) -> str | None:
		if self.submissionTime is None:
			return None
		# Convert `self.submissionTime` to seconds.
		return formatDateForGUI(datetime.fromtimestamp(self.submissionTime // 1000))


def formatDateForGUI(date: datetime) -> str:
	"""Format a date for display, using the short date format and calendar from the user's Windows settings.

	Python's strftime("%x") follows the process locale, which NVDA sets from its interface language.
	For some languages, such as Arabic, the default calendar of that locale is not Gregorian,
	so dates were shown in a different calendar from the one the user chose in Windows.
	"""
	return winKernel.GetDateFormatEx(
		winKernel.LOCALE_NAME_USER_DEFAULT,
		winKernel.DATE_SHORTDATE,
		date,
		None,
	)


class _AddonManifestModel(_AddonGUIModel):
	"""Get data from an add-on's manifest.
	Can be from an add-on bundle or installed add-on.
	"""

	addonId: str
	addonVersionName: str
	channel: Channel
	homepage: str | None
	minNVDAVersion: MajorMinorPatch
	lastTestedVersion: MajorMinorPatch
	manifest: AddonManifest
	legacy: bool = False
	"""
	Legacy add-ons contain invalid metadata
	and should not be accessible through the add-on store.
	"""

	@property
	def displayName(self) -> str:
		return self.manifest["summary"]

	@property
	def description(self) -> str:
		description: str | None = self.manifest.get("description")
		if description is None:
			return ""
		return description

	@property
	def changelog(self) -> str | None:
		changelog: str | None = self.manifest.get("changelog")
		return changelog

	@property
	def installDate(self) -> datetime | None:
		try:
			return datetime.fromtimestamp(os.path.getctime(self.installPath))
		except FileNotFoundError:
			# When add-ons are "pending install", they are not yet at their final path.
			return None

	@property
	def author(self) -> str:
		return self.manifest["author"]


@dataclasses.dataclass(frozen=True)  # once created, it should not be modified.
class AddonManifestModel(_AddonManifestModel):
	"""Get data from an add-on's manifest.
	Can be from an add-on bundle or installed add-on.
	"""

	addonId: str
	addonVersionName: str
	channel: Channel
	homepage: str | None
	minNVDAVersion: MajorMinorPatch
	lastTestedVersion: MajorMinorPatch
	manifest: AddonManifest
	legacy: bool = False
	"""
	Legacy add-ons contain invalid metadata
	and should not be accessible through the add-on store.
	"""


@dataclasses.dataclass(frozen=True)  # once created, it should not be modified.
class InstalledAddonStoreModel(_AddonManifestModel, _AddonStoreModel):
	"""
	Data from an add-on installed from the add-on store.
	"""

	addonId: str
	publisher: str
	addonVersionName: str
	channel: Channel
	homepage: str | None
	license: str
	licenseURL: str | None
	sourceURL: str
	URL: str
	sha256: str
	addonVersionNumber: MajorMinorPatch
	minNVDAVersion: MajorMinorPatch
	lastTestedVersion: MajorMinorPatch
	reviewURL: str | None
	submissionTime: int | None
	scanResults: VirusTotalScanResults | None = None
	legacy: bool = False
	"""
	Legacy add-ons contain invalid metadata
	and should not be accessible through the add-on store.
	"""

	@property
	def manifest(self) -> AddonManifest:
		from ..dataManager import addonDataManager

		assert addonDataManager
		return addonDataManager._installedAddonsCache.installedAddons[self.name].manifest


@dataclasses.dataclass(frozen=True)  # once created, it should not be modified.
class AddonStoreModel(_AddonStoreModel):
	"""
	Data from an add-on from the add-on store.
	"""

	addonId: str
	displayName: str
	description: str
	publisher: str
	addonVersionName: str
	channel: Channel
	homepage: str | None
	changelog: str | None
	license: str
	licenseURL: str | None
	sourceURL: str
	URL: str
	sha256: str
	addonVersionNumber: MajorMinorPatch
	minNVDAVersion: MajorMinorPatch
	lastTestedVersion: MajorMinorPatch
	reviewURL: str | None
	submissionTime: int | None
	legacy: bool = False
	scanResults: VirusTotalScanResults | None = None
	"""
	Legacy add-ons contain invalid metadata
	and should not be accessible through the add-on store.
	"""


@dataclasses.dataclass
class CachedAddonsModel:
	cachedAddonData: AddonGUICollectionT
	cacheHash: str | None
	cachedLanguage: str
	# AddonApiVersionT or the string .network._LATEST_API_VER
	nvdaAPIVersion: addonAPIVersion.AddonApiVersionT | str


def _createInstalledStoreModelFromData(addon: dict[str, Any]) -> InstalledAddonStoreModel:
	return InstalledAddonStoreModel(
		addonId=addon["addonId"],
		publisher=addon["publisher"],
		channel=Channel(addon["channel"]),
		addonVersionName=addon["addonVersionName"],
		addonVersionNumber=MajorMinorPatch(**addon["addonVersionNumber"]),
		homepage=addon.get("homepage"),
		license=addon["license"],
		licenseURL=addon.get("licenseURL"),
		sourceURL=addon["sourceURL"],
		URL=addon["URL"],
		sha256=addon["sha256"],
		minNVDAVersion=MajorMinorPatch(**addon["minNVDAVersion"]),
		lastTestedVersion=MajorMinorPatch(**addon["lastTestedVersion"]),
		reviewURL=addon.get("reviewURL"),
		submissionTime=addon.get("submissionTime"),
		scanResults=VirusTotalScanResults.fromDict(addon),
		legacy=addon.get("legacy", False),
	)


def _createStoreModelFromData(addon: dict[str, Any]) -> AddonStoreModel:
	return AddonStoreModel(
		addonId=addon["addonId"],
		displayName=addon["displayName"],
		description=addon["description"],
		publisher=addon["publisher"],
		channel=Channel(addon["channel"]),
		addonVersionName=addon["addonVersionName"],
		addonVersionNumber=MajorMinorPatch(**addon["addonVersionNumber"]),
		homepage=addon.get("homepage"),
		changelog=addon.get("changelog"),
		license=addon["license"],
		licenseURL=addon.get("licenseURL"),
		sourceURL=addon["sourceURL"],
		URL=addon["URL"],
		sha256=addon["sha256"],
		minNVDAVersion=MajorMinorPatch(**addon["minNVDAVersion"]),
		lastTestedVersion=MajorMinorPatch(**addon["lastTestedVersion"]),
		reviewURL=addon.get("reviewUrl"),
		submissionTime=addon.get("submissionTime"),
		scanResults=VirusTotalScanResults.fromDict(addon),
		legacy=addon.get("legacy", False),
	)


def _createGUIModelFromManifest(addon: AddonHandlerBaseModel) -> AddonManifestModel:
	homepage: str | None = addon.manifest.get("url")
	if homepage == "None":
		# Manifest strings can be set to "None"
		homepage = None
	return AddonManifestModel(
		addonId=addon.name,
		channel=Channel.EXTERNAL,
		addonVersionName=addon.version,
		homepage=homepage,
		minNVDAVersion=MajorMinorPatch(*addon.minimumNVDAVersion),
		lastTestedVersion=MajorMinorPatch(*addon.lastTestedNVDAVersion),
		manifest=addon.manifest,
	)


def _createAddonGUICollection() -> AddonGUICollectionT:
	"""
	Add-ons that have the same ID except differ in casing cause a path collision,
	as add-on IDs are installed to a case insensitive path.
	Therefore addon IDs should be treated as case insensitive.
	"""
	return {channel: CaseInsensitiveDict() for channel in Channel if channel != Channel.ALL}


def _createStoreCollectionFromJson(jsonData: str) -> AddonGUICollectionT:
	"""Use json string to construct a listing of available addons.
	See https://github.com/nvaccess/addon-datastore#api-data-generation-details
	for details of the data.
	"""
	data: list[dict[str, Any]] = json.loads(jsonData)
	addonCollection = _createAddonGUICollection()

	for addon in data:
		addonCollection[addon["channel"]][addon["addonId"]] = _createStoreModelFromData(addon)
	return addonCollection
