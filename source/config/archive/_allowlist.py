# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

"""Single source of truth for which files are included in a .nvda-config bundle.

All paths are relative to WritePaths.configDir unless otherwise noted.
"""

#: Individual files at the config dir root to always include.
CORE_CONFIG_FILES: tuple[str, ...] = (
	"nvda.ini",
	"gestures.ini",
	"profileTriggers.ini",
)

#: Glob pattern for configuration profiles, relative to configDir.
PROFILES_GLOB = "profiles/*.ini"

#: Directory subtree for speech dictionaries, relative to configDir.
SPEECH_DICTS_DIR = "speechDicts"

#: Glob pattern for custom symbol pronunciation files, relative to configDir.
CUSTOM_SYMBOLS_GLOB = "symbols-*.dic"

#: Add-on state filename at the config dir root.
ADDON_STATE_FILE = "addonsState.json"

#: Directory containing installed add-ons, relative to configDir.
ADDONS_DIR = "addons"

#: Subdirectory names inside an add-on's tree that are always excluded.
EXCLUDED_ADDON_SUBDIRS: frozenset[str] = frozenset({"__pycache__"})
