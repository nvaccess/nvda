# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2006-2026 NV Access Limited, Bill Dengler, Joseph Lee, Leonard de Ruijter
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""A module used to record Windows versions.
It is also used to define feature checks such as
making sure NVDA can run on a minimum supported version of Windows.

When working on this file, consider moving to winAPI.
"""

from typing import Any  # noqa: I001
import sys
import os
import functools
import winreg
from ctypes import WinError, byref
from ctypes.wintypes import USHORT
import NVDAState
import winBindings.kernel32
from config.registry import RegistryKey
from logHandler import log


# Records a mapping between Windows builds and release names.
# These include build 10240 for Windows 10 1507 and releases with multiple release builds.
# These are applicable to Windows 10 and later as they report the same system version (10.0).
_BUILDS_TO_RELEASE_NAMES: dict[int, str] = {
	10240: "Windows 10 1507",
	10586: "Windows 10 1511",
	14393: "Windows 10 1607",
	15063: "Windows 10 1703",
	16299: "Windows 10 1709",
	17134: "Windows 10 1803",
	17763: "Windows 10 1809",
	18362: "Windows 10 1903",
	18363: "Windows 10 1909",
	19041: "Windows 10 2004",
	19042: "Windows 10 20H2",
	19043: "Windows 10 21H1",
	19044: "Windows 10 21H2",
	19045: "Windows 10 22H2",
	20348: "Windows Server 2022",
	22000: "Windows 11 21H2",
	22621: "Windows 11 22H2",
	22631: "Windows 11 23H2",
	26100: "Windows 11 24H2",
	26200: "Windows 11 25H2",
	26300: "Windows 11 26H2",
}

_NATIVE_MACHINE_NAMES: dict[int, str] = {
	winBindings.kernel32.IMAGE_FILE_MACHINE.AMD64: "AMD64",
	winBindings.kernel32.IMAGE_FILE_MACHINE.ARM64: "ARM64",
}
"""Maps native machine values to processor architecture names."""


@functools.lru_cache(maxsize=1)
def _getRunningVersionNameFromWinReg() -> str:
	"""Returns the Windows release name defined in Windows Registry.
	This is applicable on Windows 10 Version 1511 (build 10586) and later.
	"""
	# Cache the version in use on the system.
	with winreg.OpenKey(
		winreg.HKEY_LOCAL_MACHINE,
		RegistryKey.NT_CURRENT_VERSION.value,
	) as currentVersion:
		# Version 20H2 and later where a separate display version string is used.
		try:
			releaseId = winreg.QueryValueEx(currentVersion, "DisplayVersion")[0]
		except OSError:
			# Don't set anything if this is Windows 10 1507 or earlier.
			try:
				releaseId = winreg.QueryValueEx(currentVersion, "ReleaseID")[0]
			except OSError:
				raise RuntimeError(
					"Release name is not recorded in Windows Registry on this version of Windows",
				) from None
	return releaseId


@functools.total_ordering
class WinVersion:
	"""
	Represents a Windows release.
	Includes version major, minor, build, service pack information, machine architecture,
	as well as tools such as checking for specific Windows 10 releases.
	"""

	def __init__(
		self,
		major: int = 0,
		minor: int = 0,
		build: int = 0,
		revision: int = 0,
		releaseName: str | None = None,
		servicePack: str = "",
		productType: str = "",
		processorArchitecture: str = "",
	):
		self.major = major
		self.minor = minor
		self.build = build
		self.revision = revision
		if releaseName:
			self.releaseName = releaseName
		else:
			self.releaseName = self._getWindowsReleaseName()
		self.servicePack = servicePack
		self.productType = productType
		self.processorArchitecture = processorArchitecture

	def _getWindowsReleaseName(self) -> str:
		"""Returns the public release name for a given Windows release based on major, minor, and build.
		This also includes feature update release name.
		This is useful if release names are not defined when constructing this class.
		On server systems, unless noted otherwise, client release names will be returned.
		For example, 'Windows 11 24H2' will be returned on Server 2025 systems.
		"""
		match (self.major, self.minor):
			# From Windows 10 1511 (build 10586), release Id/display version comes from Windows Registry.
			# However there are builds with no release name (Version 1507/10240)
			# or releases with different builds.
			# Look these up first before asking Windows Registry.
			case (10, 0) if self.build in _BUILDS_TO_RELEASE_NAMES:
				return _BUILDS_TO_RELEASE_NAMES[self.build]
			# #15992: 10.0.22000 or later is Windows 11.
			case (10, 0) if self.build >= 22000:
				return "Windows 11 unknown"
			case (10, 0):
				return "Windows 10 unknown"
			case _:
				return "Windows release unknown"

	def __repr__(self):
		winVersionText = [self.releaseName]
		winVersionText.append(f"({self.major}.{self.minor}.{self.build}.{self.revision})")
		if self.servicePack != "":
			winVersionText.append(f"service pack {self.servicePack}")
		if self.productType != "":
			winVersionText.append(self.productType)
		if self.processorArchitecture != "":
			winVersionText.append(self.processorArchitecture)
		return " ".join(winVersionText)

	def __eq__(self, other):
		return (self.major, self.minor, self.build) == (other.major, other.minor, other.build)

	def __ge__(self, other):
		return (self.major, self.minor, self.build) >= (other.major, other.minor, other.build)


# Windows releases to WinVersion instances for easing comparisons.
WIN10 = WIN10_1507 = WinVersion(major=10, minor=0, build=10240)
WIN10_1511 = WinVersion(major=10, minor=0, build=10586)
WIN10_1607 = WinVersion(major=10, minor=0, build=14393)
WIN10_1703 = WinVersion(major=10, minor=0, build=15063)
WIN10_1709 = WinVersion(major=10, minor=0, build=16299)
WIN10_1803 = WinVersion(major=10, minor=0, build=17134)
WIN10_1809 = WinVersion(major=10, minor=0, build=17763)
WIN10_1903 = WinVersion(major=10, minor=0, build=18362)
WIN10_1909 = WinVersion(major=10, minor=0, build=18363)
WIN10_2004 = WinVersion(major=10, minor=0, build=19041)
WIN10_20H2 = WinVersion(major=10, minor=0, build=19042)
WIN10_21H1 = WinVersion(major=10, minor=0, build=19043)
WIN10_21H2 = WinVersion(major=10, minor=0, build=19044)
WIN10_22H2 = WinVersion(major=10, minor=0, build=19045)
WINSERVER_2022 = WinVersion(major=10, minor=0, build=20348)
WIN11 = WIN11_21H2 = WinVersion(major=10, minor=0, build=22000)
WIN11_22H2 = WinVersion(major=10, minor=0, build=22621)
WIN11_23H2 = WinVersion(major=10, minor=0, build=22631)
WIN11_24H2 = WinVersion(major=10, minor=0, build=26100)
WIN11_25H2 = WinVersion(major=10, minor=0, build=26200)
WIN11_26H2 = WinVersion(major=10, minor=0, build=26300)


@functools.lru_cache(maxsize=1)
def getWinVer() -> WinVersion:
	"""Returns a record of current Windows version NVDA is running on."""
	winVer = sys.getwindowsversion()
	# #12509: on Windows 10, fetch whatever Windows Registry says for the current build.
	# #12626: note that not all Windows 10 releases are labeled "Windows 10"
	# (build 22000 is Windows 11 despite major.minor being 10.0).
	try:
		if (
			WinVersion(
				major=winVer.major,
				minor=winVer.minor,
				build=winVer.build,
			)
			>= WIN11
		):
			releaseName = f"Windows 11 {_getRunningVersionNameFromWinReg()}"
		else:
			releaseName = f"Windows 10 {_getRunningVersionNameFromWinReg()}"
	except RuntimeError:
		releaseName = None
	# #18266: ask Windows Registry for update build revision (UBR).
	# UBR is updated whenever cumulative updates are applied.
	with winreg.OpenKey(
		winreg.HKEY_LOCAL_MACHINE,
		RegistryKey.NT_CURRENT_VERSION.value,
	) as currentVersion:
		# #18617: in Windows 8.1, attempting to access the below registry path results inn an error.
		# Therefore, set UBR (update build revision) to 0.
		try:
			buildRevision = winreg.QueryValueEx(currentVersion, "UBR")[0]
		except FileNotFoundError:
			buildRevision = 0
	processMachine = USHORT()
	nativeMachine = USHORT()
	if not winBindings.kernel32.IsWow64Process2(
		winBindings.kernel32.GetCurrentProcess(),
		byref(processMachine),
		byref(nativeMachine),
	):
		raise WinError()
	return WinVersion(
		major=winVer.major,
		minor=winVer.minor,
		build=winVer.build,
		revision=buildRevision,
		releaseName=releaseName,
		servicePack=winVer.service_pack,
		productType=("workstation", "domain controller", "server")[winVer.product_type - 1],
		processorArchitecture=_NATIVE_MACHINE_NAMES[nativeMachine.value],
	)


def isSupportedOS() -> bool:
	# NVDA can only run on Windows 10 and above
	return getWinVer() >= WIN10


UWP_OCR_DATA_PATH = os.path.expandvars(r"$windir\OCR")


def isUwpOcrAvailable() -> bool:
	return os.path.isdir(UWP_OCR_DATA_PATH)


def __getattr__(attrName: str) -> Any:
	"""Module level `__getattr__` used to preserve backward compatibility."""
	if attrName == "WIN7" and NVDAState._allowDeprecatedAPI():
		log.warning("WIN7 is deprecated.")
		return WinVersion(major=6, minor=1, build=7600, releaseName="Windows 7")
	if attrName == "WIN7_SP1" and NVDAState._allowDeprecatedAPI():
		log.warning("WIN7_SP1 is deprecated.")
		return WinVersion(major=6, minor=1, build=7601, releaseName="Windows 7", servicePack="1")
	if attrName == "WIN8" and NVDAState._allowDeprecatedAPI():
		log.warning("WIN8 is deprecated.")
		return WinVersion(major=6, minor=2, build=9200, releaseName="Windows 8")
	if attrName == "WIN81" and NVDAState._allowDeprecatedAPI():
		log.warning("WIN81 is deprecated.")
		return WinVersion(major=6, minor=3, build=9600, releaseName="Windows 8.1")
	raise AttributeError(f"module {__name__!r} has no attribute {attrName!r}")
