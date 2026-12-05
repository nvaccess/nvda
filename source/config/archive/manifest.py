# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Data classes and constants describing the manifest.json stored inside a .nvda-config bundle."""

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

	#: The add-on's unique identifier (``name`` field from its manifest.ini).
	id: str
	#: Display version string as reported by the add-on manifest.
	version: str
	#: Store channel the add-on was installed from (e.g. ``"stable"``, ``"external"``).
	channel: str
	#: ``True`` if the add-on was installed from outside the add-on store.
	sideloaded: bool

	def to_dict(self) -> dict[str, Any]:
		"""Serialize this entry to a JSON-compatible dictionary.

		:return: Dictionary with keys ``id``, ``version``, ``channel``, ``sideloaded``.
		"""
		return {
			"id": self.id,
			"version": self.version,
			"channel": self.channel,
			"sideloaded": self.sideloaded,
		}

	@classmethod
	def from_dict(cls, data: dict[str, Any]) -> "AddonArchiveEntry":
		"""Deserialize an :class:`AddonArchiveEntry` from a dictionary.

		:param data: Dictionary as produced by :meth:`to_dict`.
		:return: A new :class:`AddonArchiveEntry` instance.
		"""
		return cls(
			id=data["id"],
			version=data["version"],
			channel=data["channel"],
			sideloaded=data["sideloaded"],
		)


@dataclass
class ConfigArchiveManifest:
	"""Represents the ``manifest.json`` stored at the root of a ``.nvda-config`` bundle."""

	#: Bundle format version; importers refuse values greater than :data:`FORMAT_VERSION`.
	formatVersion: int
	#: NVDA config schema version at export time; used to detect forward-incompatible archives.
	configSchemaVersion: int
	#: Human-readable NVDA version string (e.g. ``"2026.1.0.0"``), informational only.
	nvdaVersion: str
	#: UTC timestamp of when the archive was created.
	createdAt: datetime
	#: Maps component names (e.g. ``"config"``, ``"addons"``, ``"speechDicts"``) to inclusion booleans.
	contents: dict[str, bool] = field(default_factory=dict)
	#: Metadata list of add-ons included in the bundle.
	addons: list[AddonArchiveEntry] = field(default_factory=list)

	def to_dict(self) -> dict[str, Any]:
		"""Serialize this manifest to a JSON-compatible dictionary.

		:return: Dictionary suitable for passing to :func:`json.dumps`.
		"""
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
		"""Deserialize a :class:`ConfigArchiveManifest` from a dictionary.

		:param data: Dictionary as produced by :meth:`to_dict` or parsed from ``manifest.json``.
		:return: A new :class:`ConfigArchiveManifest` instance.
		"""
		return cls(
			formatVersion=data["formatVersion"],
			configSchemaVersion=data["configSchemaVersion"],
			nvdaVersion=data["nvdaVersion"],
			createdAt=datetime.fromisoformat(data["createdAt"]),
			contents=data.get("contents", {}),
			addons=[AddonArchiveEntry.from_dict(a) for a in data.get("addons", [])],
		)
