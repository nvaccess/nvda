# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Export NVDA configuration to a .nvda-config zip bundle."""

import glob
import json
import os
import zipfile
from datetime import datetime, timezone

import buildVersion
from logHandler import log
from NVDAState import WritePaths
from addonHandler import getAvailableAddons, state as addonState
from addonStore.models.channel import Channel
from addonStore.models.status import AddonStateCategory
from config.configSpec import latestSchemaVersion

from .manifest import (
	AddonArchiveEntry,
	ConfigArchiveManifest,
	FORMAT_VERSION,
	MANIFEST_FILENAME,
)
from ._allowlist import (
	ADDON_STATE_FILE,
	ADDONS_DIR,
	CORE_CONFIG_FILES,
	CUSTOM_SYMBOLS_GLOB,
	EXCLUDED_ADDON_SUBDIRS,
	SPEECH_DICTS_DIR,
)


def exportConfig(outputPath: str, includeAddons: bool = True) -> None:
	"""Export the current NVDA configuration to a .nvda-config zip bundle.

	:param outputPath: Destination path for the bundle (should end in ``.nvda-config``).
	:param includeAddons: Whether to include installed add-ons in the archive.
	"""
	configDir = WritePaths.configDir

	# Collect installed addons once; skip those pending removal.
	installedAddons = [
		addon
		for addon in getAvailableAddons()
		if addon.name not in addonState[AddonStateCategory.PENDING_REMOVE]
		and not addon.isPendingInstall
	]

	# Build addon manifest entries.
	addonEntries: list[AddonArchiveEntry] = []
	if includeAddons:
		for addon in installedAddons:
			storeData = addon._addonStoreData
			if storeData is not None and storeData.channel != Channel.EXTERNAL:
				channel = storeData.channel.value
				sideloaded = False
			else:
				channel = Channel.EXTERNAL.value
				sideloaded = True
			addonEntries.append(
				AddonArchiveEntry(
					id=addon.name,
					version=addon.version,
					channel=channel,
					sideloaded=sideloaded,
				)
			)

	manifest = ConfigArchiveManifest(
		formatVersion=FORMAT_VERSION,
		configSchemaVersion=latestSchemaVersion,
		nvdaVersion=buildVersion.version,
		createdAt=datetime.now(timezone.utc),
		contents={
			"config": True,
			"speechDicts": True,
			"addons": includeAddons,
		},
		addons=addonEntries,
	)

	with zipfile.ZipFile(outputPath, "w", zipfile.ZIP_DEFLATED) as zf:
		# Manifest is always the first entry.
		zf.writestr(MANIFEST_FILENAME, json.dumps(manifest.to_dict(), indent="\t"))

		# Core config files at the config dir root.
		for filename in CORE_CONFIG_FILES:
			fullPath = os.path.join(configDir, filename)
			if os.path.isfile(fullPath):
				zf.write(fullPath, filename)
			else:
				log.debug("exportConfig: skipping missing file %s", filename)

		# Configuration profiles.
		profilesDir = WritePaths.profilesDir
		if os.path.isdir(profilesDir):
			for iniFile in glob.glob(os.path.join(profilesDir, "*.ini")):
				arcname = "profiles/" + os.path.basename(iniFile)
				zf.write(iniFile, arcname)

		# Speech dictionaries (full subtree).
		speechDictsDir = WritePaths.speechDictsDir
		if os.path.isdir(speechDictsDir):
			for root, dirs, files in os.walk(speechDictsDir):
				dirs[:] = [d for d in dirs if d not in EXCLUDED_ADDON_SUBDIRS]
				for filename in files:
					fullPath = os.path.join(root, filename)
					arcname = os.path.relpath(fullPath, configDir).replace(os.sep, "/")
					zf.write(fullPath, arcname)

		# Custom symbol pronunciation files.
		for symFile in glob.glob(os.path.join(configDir, CUSTOM_SYMBOLS_GLOB)):
			zf.write(symFile, os.path.basename(symFile))

		# Add-on state file.
		addonStatePath = WritePaths.addonStateFile
		if os.path.isfile(addonStatePath):
			zf.write(addonStatePath, ADDON_STATE_FILE)

		# Add-on directory trees (optional).
		if includeAddons:
			addonsDir = WritePaths.addonsDir
			for addon in installedAddons:
				for root, dirs, files in os.walk(addon.path):
					dirs[:] = [d for d in dirs if d not in EXCLUDED_ADDON_SUBDIRS]
					for filename in files:
						fullPath = os.path.join(root, filename)
						arcname = (
							ADDONS_DIR
							+ "/"
							+ os.path.relpath(fullPath, addonsDir).replace(os.sep, "/")
						)
						zf.write(fullPath, arcname)

	log.info("exportConfig: wrote archive to %s", outputPath)
