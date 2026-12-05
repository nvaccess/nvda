# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Import an NVDA configuration from a .nvda-config zip bundle."""

import json
import os
import shutil
import stat
import zipfile
from typing import Any

from logHandler import log
from NVDAState import WritePaths
from addonHandler import ADDON_PENDINGINSTALL_SUFFIX, state as addonState
from addonStore.models.status import AddonStateCategory
from config.configSpec import latestSchemaVersion

from .manifest import (
	ConfigArchiveManifest,
	FORMAT_VERSION,
	MANIFEST_FILENAME,
)
from ._allowlist import ADDON_STATE_FILE, ADDONS_DIR

#: Maximum total uncompressed size accepted (500 MB).
_MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024

#: addonsState categories that are transient and must be stripped on import.
_TRANSIENT_ADDON_STATE_KEYS: frozenset[str] = frozenset(
	{
		"pendingInstallsSet",
		"pendingRemovesSet",
		"pendingEnableSet",
		"pendingDisableSet",
		"PENDING_OVERRIDE_COMPATIBILITY",
		"blocked",
	}
)


class ArchiveFormatError(Exception):
	"""Raised when the archive is structurally invalid or its format version is unsupported."""


class IncompatibleSchemaError(Exception):
	"""Raised when the archive's configSchemaVersion is newer than this NVDA build supports."""


def _validateZip(zf: zipfile.ZipFile) -> None:
	"""Raise ArchiveFormatError for any unsafe entry in *zf*."""
	totalUncompressed = 0
	for info in zf.infolist():
		# Guard against path traversal.
		normalized = info.filename.replace("\\", "/")
		if ".." in normalized.split("/") or normalized.startswith("/"):
			raise ArchiveFormatError(f"Unsafe path in archive: {info.filename!r}")
		# Guard against Unix symlinks encoded in external_attr.
		unixMode = (info.external_attr >> 16) & 0xFFFF
		if unixMode and stat.S_ISLNK(unixMode):
			raise ArchiveFormatError(f"Symlink in archive: {info.filename!r}")
		totalUncompressed += info.file_size

	if totalUncompressed > _MAX_UNCOMPRESSED_BYTES:
		raise ArchiveFormatError(
			f"Archive uncompressed size ({totalUncompressed} bytes) exceeds the {_MAX_UNCOMPRESSED_BYTES}-byte limit"
		)


def _sanitizeAddonState(raw: dict[str, Any]) -> dict[str, Any]:
	"""Return a copy of *raw* with transient addon state keys removed."""
	return {k: v for k, v in raw.items() if k not in _TRANSIENT_ADDON_STATE_KEYS}


def importConfig(archivePath: str, includeAddons: bool = True) -> None:
	"""Import an NVDA configuration from a .nvda-config zip bundle.

	Existing config files are overwritten in-place. Add-ons are staged as
	pending installs so they take effect on the next NVDA restart.

	:param archivePath: Path to the .nvda-config bundle to import.
	:param includeAddons: Whether to extract add-ons from the archive.
	:raises ArchiveFormatError: Archive is missing, malformed, or its format version
	    is newer than this implementation supports.
	:raises IncompatibleSchemaError: Archive configSchemaVersion is newer than
	    this NVDA's latestSchemaVersion (importing would corrupt settings).
	"""
	with zipfile.ZipFile(archivePath, "r") as zf:
		_validateZip(zf)

		# --- Read and parse manifest ---
		try:
			manifestBytes = zf.read(MANIFEST_FILENAME)
		except KeyError:
			raise ArchiveFormatError("Archive is missing manifest.json")

		try:
			manifestData = json.loads(manifestBytes)
		except json.JSONDecodeError as exc:
			raise ArchiveFormatError(f"manifest.json is not valid JSON: {exc}") from exc

		archiveFormatVersion = manifestData.get("formatVersion", 0)
		if archiveFormatVersion > FORMAT_VERSION:
			raise ArchiveFormatError(
				f"Archive format version {archiveFormatVersion} is newer than the supported version ({FORMAT_VERSION})"
			)

		manifest = ConfigArchiveManifest.from_dict(manifestData)

		if manifest.configSchemaVersion > latestSchemaVersion:
			raise IncompatibleSchemaError(
				f"Archive config schema version {manifest.configSchemaVersion} is newer than "
				f"this NVDA's schema version ({latestSchemaVersion}). "
				"Importing may corrupt your configuration."
			)

		configDir = WritePaths.configDir
		addonsPrefix = ADDONS_DIR + "/"

		# Partition archive entries.
		configEntries = []
		addonEntries = []
		addonStateEntry = None

		for info in zf.infolist():
			if info.filename == MANIFEST_FILENAME:
				continue
			if info.is_dir():
				continue
			if info.filename == ADDON_STATE_FILE:
				addonStateEntry = info
			elif info.filename.startswith(addonsPrefix):
				addonEntries.append(info)
			else:
				configEntries.append(info)

		# --- Extract config files ---
		for info in configEntries:
			targetPath = os.path.normpath(os.path.join(configDir, info.filename))
			# Confirm the resolved path is still inside configDir (belt-and-suspenders).
			if not targetPath.startswith(os.path.normpath(configDir) + os.sep):
				log.warning("importConfig: skipping out-of-tree path %r", info.filename)
				continue
			os.makedirs(os.path.dirname(targetPath), exist_ok=True)
			with zf.open(info) as src:
				data = src.read()
			with open(targetPath, "wb") as dst:
				dst.write(data)

		# --- Extract and sanitize addonsState.json ---
		if addonStateEntry is not None:
			try:
				rawState = json.loads(zf.read(addonStateEntry))
				sanitized = _sanitizeAddonState(rawState)
				with open(WritePaths.addonStateFile, "w", encoding="utf-8") as f:
					json.dump(sanitized, f, indent="\t")
			except (json.JSONDecodeError, OSError) as exc:
				log.warning("importConfig: failed to restore addonsState.json: %s", exc)

		# --- Extract add-ons ---
		if includeAddons and manifest.contents.get("addons"):
			addonsDir = WritePaths.addonsDir
			os.makedirs(addonsDir, exist_ok=True)

			# Group entries by their immediate addon name (first component after "addons/").
			addonFileMap: dict[str, list[zipfile.ZipInfo]] = {}
			for info in addonEntries:
				parts = info.filename.split("/", 2)
				# Expected: ["addons", "<addonName>", "<rest>"]
				if len(parts) == 3 and parts[1] and parts[2]:
					addonFileMap.setdefault(parts[1], []).append(info)

			for addonName, entries in addonFileMap.items():
				pendingPath = os.path.join(addonsDir, addonName + ADDON_PENDINGINSTALL_SUFFIX)
				# Remove any stale pending-install directory first.
				if os.path.isdir(pendingPath):
					shutil.rmtree(pendingPath)

				for info in entries:
					parts = info.filename.split("/", 2)
					relPath = parts[2].replace("/", os.sep)
					targetPath = os.path.normpath(os.path.join(pendingPath, relPath))
					# Confirm the resolved path stays inside the pending install dir.
					if not targetPath.startswith(os.path.normpath(pendingPath) + os.sep):
						log.warning("importConfig: skipping out-of-tree addon path %r", info.filename)
						continue
					os.makedirs(os.path.dirname(targetPath), exist_ok=True)
					with zf.open(info) as src:
						data = src.read()
					with open(targetPath, "wb") as dst:
						dst.write(data)

				addonState[AddonStateCategory.PENDING_INSTALL].add(addonName)
				log.debug("importConfig: staged add-on %r for install", addonName)

	log.info("importConfig: successfully imported config from %s", archivePath)
