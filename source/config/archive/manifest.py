# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

#: The current bundle format version. Importers refuse versions they don't understand.
FORMAT_VERSION = 1

#: File extension for NVDA config archive bundles.
ARCHIVE_EXTENSION = ".nvda-config"

#: Filename of the manifest inside the bundle.
MANIFEST_FILENAME = "manifest.json"


@dataclass
class AddonArchiveEntry:
	"""Metadata for a single add-on recorded in the archive manifest."""

	id: str
	version: str
	channel: str
	sideloaded: bool

	def to_dict(self) -> dict[str, Any]:
		return {
			"id": self.id,
			"version": self.version,
			"channel": self.channel,
			"sideloaded": self.sideloaded,
		}

	@classmethod
	def from_dict(cls, data: dict[str, Any]) -> "AddonArchiveEntry":
		return cls(
			id=data["id"],
			version=data["version"],
			channel=data["channel"],
			sideloaded=data["sideloaded"],
		)


@dataclass
class ConfigArchiveManifest:
	"""Represents the manifest.json stored at the root of a .nvda-config bundle."""

	formatVersion: int
	configSchemaVersion: int
	nvdaVersion: str
	createdAt: datetime
	#: Maps component names (e.g. "config", "addons", "speechDicts") to inclusion booleans.
	contents: dict[str, bool] = field(default_factory=dict)
	#: Metadata list of add-ons included in the bundle.
	addons: list[AddonArchiveEntry] = field(default_factory=list)

	def to_dict(self) -> dict[str, Any]:
		return {
			"formatVersion": self.formatVersion,
			"configSchemaVersion": self.configSchemaVersion,
			"nvdaVersion": self.nvdaVersion,
			"createdAt": self.createdAt.isoformat(),
			"contents": self.contents,
			"addons": [a.to_dict() for a in self.addons],
		}

	@classmethod
	def from_dict(cls, data: dict[str, Any]) -> "ConfigArchiveManifest":
		return cls(
			formatVersion=data["formatVersion"],
			configSchemaVersion=data["configSchemaVersion"],
			nvdaVersion=data["nvdaVersion"],
			createdAt=datetime.fromisoformat(data["createdAt"]),
			contents=data.get("contents", {}),
			addons=[AddonArchiveEntry.from_dict(a) for a in data.get("addons", [])],
		)
