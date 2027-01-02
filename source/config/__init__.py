# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2006-2026 NV Access Limited, Aleksey Sadovoy, Peter Vágner, Rui Batista, Zahari Yurukov,
# Joseph Lee, Babbage B.V., Łukasz Golonka, Julien Cochuyt, Cyrille Bougot, Cary-rowen, Andrew Johnson
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Manages NVDA configuration.
The heart of NVDA's configuration is Configuration Manager, which records current options, profile information and functions to load, save, and switch amongst configuration profiles.
In addition, this module provides three actions: profile switch notifier, an action to be performed when NVDA saves settings, and action to be performed when NVDA is asked to reload configuration from disk or reset settings to factory defaults.
For the latter two actions, one can perform actions prior to and/or after they take place.
"""

from collections.abc import Collection  # noqa: I001
from enum import Enum
from typing import Any
from addonAPIVersion import BACK_COMPAT_TO

import globalVars
import winreg
import os
import sys
import errno
import itertools
import contextlib
from copy import deepcopy
from collections import OrderedDict
from configobj import ConfigObj, Section
from configobj.validate import Validator
from logHandler import log
import logging
from utils.caseInsensitiveCollections import CaseInsensitiveSet
import winBindings.shell32
from shlobj import FolderId, SHGetKnownFolderPath
import baseObject
import easeOfAccess
from fileUtils import FaultTolerantFile
import extensionPoints
import functools

from . import profileUpgrader
from . import aggregatedSection
from .configSections import _loadCustomSections
from .configSpec import confspec
from .featureFlagEnums import BrailleTextWrapFlag
from .featureFlag import (
	_transformSpec_AddFeatureFlagDefault,
	_validateConfig_featureFlag,
)
from .registry import RegistryKey as _RegistryKey
import NVDAState
from NVDAState import WritePaths

#: The active configuration, C{None} if it has not yet been loaded.
#: @type: ConfigManager
conf = None

pre_configProfileSwitch = extensionPoints.Action()
"""Notifies before switching configuration profiles, while the current configuration is readable and writable.

Handlers receive no arguments. Changes grouped by :meth:`ConfigManager.atomicProfileSwitch`
notify once, only if the active profile stack changes.
Not called during initialization, reset, or speech-only profile switches.
"""

#: Notifies after the configuration profile has been switched.
#: This allows components and add-ons to apply changes required by the new configuration.
#: For example, braille switches braille displays if necessary.
#: Handlers receive ``prevConf``, the previous configuration after pre-switch saves.
post_configProfileSwitch = extensionPoints.Action()
#: Notifies when NVDA is saving current configuration.
#: Handlers can listen to "pre" and/or "post" action to perform tasks prior to and/or after NVDA's own configuration is saved.
#: Handlers are called with no arguments.
pre_configSave = extensionPoints.Action()
post_configSave = extensionPoints.Action()
#: Notifies when configuration is reloaded from disk or factory defaults are applied.
#: Handlers can listen to "pre" and/or "post" action to perform tasks prior to and/or after NVDA's own configuration is reloaded.
#: Handlers are called with a boolean argument indicating whether this is a factory reset (True) or just reloading from disk (False).
pre_configReset = extensionPoints.Action()
post_configReset = extensionPoints.Action()


def __getattr__(attrName: str) -> Any:
	"""Module level `__getattr__` used to preserve backward compatibility."""
	if attrName == "RegistryKey" and NVDAState._allowDeprecatedAPI():
		log.warning("Importing RegistryKey from here is deprecated, use config.registry.RegistryKey instead.")
		return _RegistryKey
	if attrName == "NVDA_REGKEY" and NVDAState._allowDeprecatedAPI():
		log.warning("NVDA_REGKEY is deprecated, use RegistryKey.NVDA instead.")
		return _RegistryKey.NVDA.value
	if attrName == "RUN_REGKEY" and NVDAState._allowDeprecatedAPI():
		log.warning("RUN_REGKEY is deprecated, use RegistryKey.RUN instead.")
		return _RegistryKey.RUN.value
	if attrName == "addConfigDirsToPythonPackagePath" and NVDAState._allowDeprecatedAPI():
		log.warning(
			"addConfigDirsToPythonPackagePath is deprecated, "
			"use addonHandler.packaging.addDirsToPythonPackagePath instead.",
		)
		from addonHandler.packaging import addDirsToPythonPackagePath

		return addDirsToPythonPackagePath
	if attrName == "CONFIG_IN_LOCAL_APPDATA_SUBKEY" and NVDAState._allowDeprecatedAPI():
		# Note: this should only log in situations where it will not be excessively noisy.
		log.warning(
			"CONFIG_IN_LOCAL_APPDATA_SUBKEY is deprecated. "
			"Instead use RegistryKey.CONFIG_IN_LOCAL_APPDATA_SUBKEY. ",
			stack_info=True,
		)
		return _RegistryKey.CONFIG_IN_LOCAL_APPDATA_SUBKEY.value
	raise AttributeError(f"module {__name__!r} has no attribute {attrName!r}")


def initialize():
	_loadCustomSections()
	global conf
	conf = ConfigManager()


def saveOnExit():
	"""Save the configuration if configured to save on exit.
	This should only be called if NVDA is about to exit.
	Errors are ignored.
	"""
	if conf["general"]["saveConfigurationOnExit"]:
		try:
			conf.save()
		except:  # noqa: E722, S110
			pass


def isInstalledCopy() -> bool:
	"""Checks to see if this running copy of NVDA is installed on the system"""
	try:
		k = winreg.OpenKey(
			winreg.HKEY_LOCAL_MACHINE,
			_RegistryKey.INSTALLED_COPY.value,
		)
	except FileNotFoundError:
		log.debug(
			f"Unable to find isInstalledCopy registry key {_RegistryKey.INSTALLED_COPY}"
			"- this is not an installed copy.",
		)
		return False
	except OSError:
		log.error(  # noqa: G201
			f"Unable to open isInstalledCopy registry key {_RegistryKey.INSTALLED_COPY}",
			exc_info=True,
		)
		return False

	try:
		instDir = winreg.QueryValueEx(k, "UninstallDirectory")[0]
	except FileNotFoundError:
		log.debug(
			f"Unable to find UninstallDirectory value for {_RegistryKey.INSTALLED_COPY}"
			"- this may not be an installed copy.",
		)
		return False
	except OSError:
		log.error("Unable to query isInstalledCopy registry key", exc_info=True)  # noqa: G201
		return False

	k.Close()
	try:
		return os.stat(instDir) == os.stat(globalVars.appDir)
	except OSError, FileNotFoundError:
		log.error(  # noqa: G201
			"Failed to access the installed NVDA directory,"
			"or, a portable copy failed to access the current NVDA app directory",
			exc_info=True,
		)
		return False


def getInstalledUserConfigPath() -> str | None:
	try:
		winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _RegistryKey.NVDA.value)
	except FileNotFoundError:
		log.debug("Could not find nvda registry key, NVDA is not currently installed")
		return None
	except OSError:
		log.error("Could not open nvda registry key", exc_info=True)  # noqa: G201
		return None

	if NVDAState._configInLocalAppDataEnabled():
		configFolder = FolderId.LOCAL_APP_DATA
	else:
		configFolder = FolderId.ROAMING_APP_DATA

	configParent = SHGetKnownFolderPath(configFolder)
	try:
		return os.path.join(configParent, "nvda")
	except OSError:
		# (#13242) There is some uncertainty as to how this could be caused
		log.debugWarning("Installed user config is not in local app data", exc_info=True)
		return None


def getUserDefaultConfigPath(useInstalledPathIfExists=False):
	"""Get the default path for the user configuration directory.
	This is the default path and doesn't reflect overriding from the command line,
	which includes temporary copies.
	Most callers will want the C{NVDAState.WritePaths.configDir variable} instead.
	"""
	installedUserConfigPath = getInstalledUserConfigPath()
	if installedUserConfigPath and (
		isInstalledCopy() or (useInstalledPathIfExists and os.path.isdir(installedUserConfigPath))
	):
		return installedUserConfigPath
	return os.path.join(globalVars.appDir, "userConfig")


SCRATCH_PAD_ONLY_DIRS = (
	"appModules",
	"brailleDisplayDrivers",
	"brailleTables",
	"globalPlugins",
	"synthDrivers",
	"visionEnhancementProviders",
)


def getScratchpadDir(ensureExists: bool = False) -> str:
	"""Returns the path where custom appModules, globalPlugins and drivers can be placed while being developed."""
	path = WritePaths.scratchpadDir
	if ensureExists:
		if not os.path.isdir(path):
			os.makedirs(path)
		for subdir in SCRATCH_PAD_ONLY_DIRS:
			subpath = os.path.join(path, subdir)
			if not os.path.isdir(subpath):
				os.makedirs(subpath)
	return path


def initConfigPath(configPath: str | None = None) -> None:
	"""
	Creates the current configuration path if it doesn't exist. Also makes sure that various sub directories also exist.
	:param configPath: an optional path which should be used instead (only useful when being called from outside of NVDA)
	"""
	if not configPath:
		configPath = WritePaths.configDir
	if not os.path.isdir(configPath):
		os.makedirs(configPath)
	else:
		OLD_CODE_DIRS = ("appModules", "brailleDisplayDrivers", "globalPlugins", "synthDrivers")
		# #10014: Since #9238 code from these directories is no longer loaded.
		# However they still exist in config for older installations. Remove them if empty to minimize confusion.
		for dir in OLD_CODE_DIRS:
			dir = os.path.join(configPath, dir)
			if os.path.isdir(dir):
				try:
					os.rmdir(dir)
					log.info("Removed old plugins dir: %s", dir)
				except OSError as ex:
					if ex.errno == errno.ENOTEMPTY:
						log.info("Failed to remove old plugins dir: %s. Directory not empty.", dir)
	subdirs = ["speechDicts", "profiles", "addons"]
	for subdir in subdirs:
		subdir = os.path.join(configPath, subdir)
		if not os.path.isdir(subdir):
			os.makedirs(subdir)


def getStartAfterLogon() -> bool:
	"""Not to be confused with getStartOnLogonScreen.

	Checks if NVDA is set to start after a logon.
	Checks related easeOfAccess current user registry keys.
	"""
	return easeOfAccess.willAutoStart(easeOfAccess.AutoStartContext.AFTER_LOGON)


def setStartAfterLogon(enable: bool) -> None:
	"""Not to be confused with setStartOnLogonScreen.

	Toggle if NVDA automatically starts after a logon.
	Sets easeOfAccess related registry keys.

	:raises OSError: For registry errors.
	:raises TypeError: If the configuration data is not a string.
	"""
	easeOfAccess.setAutoStart(easeOfAccess.AutoStartContext.AFTER_LOGON, enable)


SLAVE_FILENAME = os.path.join(globalVars.appDir, "nvda_slave.exe")


def getStartOnLogonScreen() -> bool:
	"""Not to be confused with getStartAfterLogon.

	Checks if NVDA is set to start on the logon screen.

	Checks related easeOfAccess local machine registry keys.
	"""
	return easeOfAccess.willAutoStart(easeOfAccess.AutoStartContext.ON_LOGON_SCREEN)


def _setStartOnLogonScreen(enable: bool) -> None:
	easeOfAccess.setAutoStart(easeOfAccess.AutoStartContext.ON_LOGON_SCREEN, enable)


def setSystemConfigToCurrentConfig(*, addonsToCopy: Collection[str] = ()):
	"""
	Replaces the system configuration with the current user configuration.

	:param addonsToCopy: IDs of the add-ons to copy, defaults to ()
		.. warning::
			Only enabled add-ons should be copied.
			Providing IDs of add-ons that are disabled may cause unexpected results,
			especially for add-ons that are not compatible with the current API version.
	:raises _installer.RetriableFailure: If copying the user to the system config fails.
	:raises RuntimeError: If calling ``nvda_slave`` fails for some other reason.
	"""
	fromPath = WritePaths.configDir
	if winBindings.shell32.IsUserAnAdmin():
		_setSystemConfig(fromPath, addonsToCopy=addonsToCopy)
	else:
		import systemUtils

		res = systemUtils.execElevated(
			SLAVE_FILENAME,
			("setNvdaSystemConfig", fromPath, *addonsToCopy),
			wait=True,
		)
		if res == 2:
			import _installer as installer

			raise installer.RetriableFailure
		elif res != 0:
			raise RuntimeError("Slave failure")


def _setSystemConfig(
	fromPath: str,
	*,
	prefix: str = sys.prefix,
	addonsToCopy: Collection[str] = (),
	isMigration: bool = False,
):
	"""
	Sets the system config to that in ``fromPath``.

	:param fromPath: Path to config directory to copy.
	:param prefix: Directory in which to set the system config, defaults to :attr:`sys.prefix`.
			The system config will be in a ``systemConfig`` subdirectory of this directory.
	:param addonsToCopy: List of add-on IDs to include in the system configuration, defaults to `()`.
	:param isMigration: Whether this is a migration from one system config location to another, defaults to ``False``.
		When this is ``True``, the ``addons/`` directory and ``addonsState.json`` in ``fromPath`` will be copied as-is, if they exist.
	"""
	import _installer as installer
	import addonHandler

	toPath = os.path.join(prefix, "systemConfig")
	log.debug("Copying config to systemconfig dir: %s", toPath)
	if os.path.isdir(toPath):
		installer.tryRemoveFile(toPath)
	for curSourceDir, subDirs, files in os.walk(fromPath):
		if curSourceDir == fromPath:
			curDestDir = toPath
			# Don't copy from top-level config dirs we know will be ignored due to security risks.
			removeSubs = set(SCRATCH_PAD_ONLY_DIRS).intersection(subDirs)
			for subPath in removeSubs:
				log.debug("Ignored folder that may contain unpackaged addons: %s", subPath)
				subDirs.remove(subPath)
			if not isMigration:
				# Don't copy the addons state file,
				# as we will generate a new one based on which add-ons are being copied.
				# Just in case it still exists, also exclude the old one.
				stateFilenames = (
					addonHandler.STATE_FILENAME.casefold(),
					addonHandler._OLD_STATE_FILENAME.casefold(),
				)
				files = [filename for filename in files if filename.casefold() not in stateFilenames]
		else:
			relativePath = os.path.relpath(curSourceDir, fromPath)
			curDestDir = os.path.join(toPath, relativePath)
			if not isMigration and relativePath.casefold() == "addons":
				_prepareToCopyAddons(fromPath, toPath, subDirs, addonsToCopy)
		if not os.path.isdir(curDestDir):
			os.makedirs(curDestDir)
		for f in files:
			# Do not copy executables to the system configuration, as this may cause security risks.
			# This will also exclude pending updates.
			if f.casefold().endswith(".exe"):
				log.debug(
					"Ignored file %s while copying current user configuration to system configuration" % f,  # noqa: UP031
				)
				continue
			sourceFilePath = os.path.join(curSourceDir, f)
			destFilePath = os.path.join(curDestDir, f)
			installer.tryCopyFile(sourceFilePath, destFilePath)


def _prepareToCopyAddons(fromPath: str, toPath: str, addonDirs: list[str], addonsToCopy: Collection[str]):
	"""Determine which add-on directories to copy to the system profile, and create the appropriate addonsState file.

	.. Note::
		While this function returns ``None``, it has two major side-effects:
		1. The ``addonDirs`` list is mutated to contain only the add-ons that should be copied.
		2. A new `addonsState.json` is created in ``toPath``.

	:param fromPath: Root of the source configuration directory.
	:param toPath: Root of the destination configuration directory
	:param addonDirs: Subdirectories of ``addons/`` in ``fromPath``.
		This will be mutated to only contain the add-ons that should be copied.
	:param addonsToCopy: Add-on IDs of the add-ons that should be copied.
	"""
	from addonStore.models.status import AddonStateCategory  # noqa: I001
	import addonHandler

	addonsToCopy = CaseInsensitiveSet(addonsToCopy)
	allAddons = addonDirs[:]
	addonDirs.clear()
	addonDirs.extend(addon for addon in allAddons if addon.casefold() in addonsToCopy)
	if addonDirs:
		log.debug(f"Copying add-ons: {', '.join(addonDirs)}")
		# We are copying add-ons, so we need to generate a new addons state file.
		# If no add-ons have their compatibility overridden, the file will not be saved, but this is fine.
		userAddonsState = addonHandler.AddonsState()
		userAddonsState._load(os.path.join(fromPath, addonHandler.STATE_FILENAME))
		systemAddonsState = addonHandler.AddonsState()
		systemAddonsState.manualOverridesAPIVersion = userAddonsState.manualOverridesAPIVersion
		systemAddonsState[AddonStateCategory.OVERRIDE_COMPATIBILITY] = (
			userAddonsState[AddonStateCategory.OVERRIDE_COMPATIBILITY] & addonsToCopy
		)
		systemAddonsState._save(statePath=os.path.join(toPath, addonHandler.STATE_FILENAME))
	else:
		log.debug("No add-ons to copy.")


def setStartOnLogonScreen(enable: bool) -> None:
	"""
	Not to be confused with setStartAfterLogon.

	Toggle whether NVDA starts on the logon screen automatically.
	On permission errors, retries with escalated permissions.

	:raises RuntimeError: If the elevated process fails.
	:raises OSError: For registry or elevation errors.
	:raises TypeError: If the configuration data is not a string.
	"""
	try:
		# Try setting it directly.
		_setStartOnLogonScreen(enable)
	except PermissionError:
		log.debugWarning(
			"Failed to set start on logon screen's config, retrying elevated.",
			exc_info=True,
		)
		# We probably don't have admin privs, so we need to elevate to do this using the slave.
		import systemUtils

		if (
			systemUtils.execElevated(
				SLAVE_FILENAME,
				("config_setStartOnLogonScreen", "%d" % enable),  # noqa: UP031
				wait=True,
			)
			!= 0
		):
			raise RuntimeError("Slave failed to set startOnLogonScreen")


def _transformSpec(spec: ConfigObj):
	"""To make the spec less verbose, transform the spec:
	- Add default="default" to all featureFlag items. This is required so that the key can be read,
	even if it is missing from the config.
	"""
	spec.configspec = spec
	spec.validate(
		Validator(
			{
				"featureFlag": _transformSpec_AddFeatureFlagDefault,
			},
		),
		preserve_errors=True,
	)


class ConfigManager:
	"""Manages and provides access to configuration.
	In addition to the base configuration, there can be multiple active configuration profiles.
	Settings in more recently activated profiles take precedence,
	with the base configuration being consulted last.
	This allows a profile to override settings in profiles activated earlier and the base configuration.
	A profile need only include a subset of the available settings.
	Changed settings are written to the most recently activated profile.
	"""

	BASE_ONLY_SECTIONS = {  # noqa: RUF012
		"general",
		"magnifier",
		"update",
		"development",
		"addonStore",
		"remote",
		"math",
		"screenCurtain",
	}
	"""
	Sections that only apply to the base configuration;
	i.e. they cannot be overridden in profiles.
	Note this set may be extended by add-ons.
	"""

	def __init__(self):
		self.spec = confspec
		_transformSpec(self.spec)
		#: All loaded profiles by name.
		self._profileCache: dict[str | None, ConfigObj] = {}
		#: The active profiles.
		self.profiles: list[ConfigObj] = []
		#: Whether profile triggers are enabled (read-only).
		self.profileTriggersEnabled: bool = True
		self.validator: Validator = Validator(
			{
				"_featureFlag": _validateConfig_featureFlag,
			},
		)
		self.rootSection: AggregatedSection | None = None
		self._shouldHandleProfileSwitch: bool = True
		self._pendingProfiles: list[ConfigObj] | None = None
		self._pendingProfileSwitchNotify: bool = False
		self._suspendedTriggers: list[ProfileTrigger] | None = None
		self._initBaseConf()
		#: Maps triggers to profiles.
		self.triggersToProfiles: dict[ProfileTrigger, ConfigObj] | None = None
		self._loadProfileTriggers()
		#: The names of all profiles that have been modified since they were last saved.
		self._dirtyProfiles: set[str] = set()

	def _getProfileStack(self) -> list[ConfigObj]:
		"""Return a copy of the target stack, including any pending atomic changes."""
		return (self._pendingProfiles if self._pendingProfiles is not None else self.profiles).copy()

	def _handleProfileSwitch(self, profiles: list[ConfigObj], shouldNotify: bool = True) -> None:
		if not self._shouldHandleProfileSwitch and self.rootSection is not None:
			self._pendingProfiles = profiles
			self._pendingProfileSwitchNotify |= shouldNotify
			return
		currentRootSection = self.rootSection
		init = currentRootSection is None
		if (
			not init
			and len(profiles) == len(self.profiles)
			and all(old is new for old, new in zip(self.profiles, profiles))
		):
			return
		if not init and shouldNotify:
			pre_configProfileSwitch.notify()
			prevConf = currentRootSection.dict()
		self.profiles = profiles
		# Reset the cache.
		self.rootSection = AggregatedSection(self, (), self.spec, self.profiles)
		if init:
			# We're still initialising, so don't notify anyone about this change.
			return
		if shouldNotify:
			post_configProfileSwitch.notify(prevConf=prevConf)

	def _initBaseConf(self, factoryDefaults=False):
		fn = WritePaths.nvdaConfigFile
		if factoryDefaults:
			profile = self._loadConfig(None)
			profile.filename = fn
		else:
			try:
				profile = self._loadConfig(fn)  # a blank config returned if fn does not exist
				self.baseConfigError = False
			except:  # noqa: E722
				self.baseConfigError = True
				# Load factory defaults before logging, as handling a logged error reads the configuration,
				# which is empty while it is being reset.
				self._initBaseConf(factoryDefaults=True)
				if NVDAState.shouldWriteToDisk():
					backupFileName = fn + ".corrupted.bak"
					log.exception(
						"Error loading base configuration; the base configuration file will be reinitialized."
						f" A copy of your previous configuration file will be saved at {backupFileName}",
					)
					try:
						if os.path.exists(backupFileName):
							os.unlink(backupFileName)
						os.rename(fn, backupFileName)
					except Exception:
						log.exception(
							f"Unable to save a copy of the corrupted configuration to {backupFileName}",
						)
				else:
					log.exception(
						"Error loading base configuration; using factory defaults."
						" The configuration file has not been changed.",
					)
				return

		for key in self.BASE_ONLY_SECTIONS:
			# These sections are returned directly from the base config, so validate them here.
			try:
				sect = profile[key]
			except KeyError:
				profile[key] = {}
				# ConfigObj mutates this into a configobj.Section.
				sect = profile[key]
			sect.configspec = self.spec[key]
			profile.validate(self.validator, section=sect)
			_BaseOnlySection.convert(sect)

		self._profileCache[None] = profile
		self._handleProfileSwitch([profile])

	@staticmethod
	def _shouldLogConfigAtStartup(profile: ConfigObj) -> bool:
		"""since profile settings are not yet imported we have to "peek" to see
		if debug level logging is enabled.

		:param profile: The profile to check for logging settings.
		:return: True if debug level logging is enabled, False otherwise.
		"""
		try:
			logLevelName: str = profile["general"]["loggingLevel"]
			if not logLevelName:
				level = None
			else:
				level = logging.getLevelNamesMapping().get(logLevelName)
		except KeyError:
			level = None
		return log.isEnabledFor(log.DEBUG) or (level and logging.DEBUG >= level)

	def _loadConfig(self, fn: str | None, fileError: bool = False) -> ConfigObj:
		"""Load a configuration from a file.

		:param fn: The filename of the configuration file to load.
		:param fileError: Whether to raise an error if the file cannot be read, defaults to False
		:raises e: Re-raises any exception that occurs during the profile upgrade process.
		:return: The loaded configuration object.
		"""
		log.info(f"Loading config: {fn}")
		profile = ConfigObj(fn, indent_type="\t", encoding="UTF-8", file_error=fileError)
		# Python converts \r\n to \n when reading files in Windows, so ConfigObj can't determine the true line ending.
		profile.newlines = "\r\n"
		profileCopy = deepcopy(profile)
		if NVDAState.shouldWriteToDisk() and profile.filename is not None:
			writeProfileFunc = self._writeProfileToFile
		else:
			writeProfileFunc = None
		try:
			profileUpgrader.upgrade(profile, self.validator, writeProfileFunc)
		except Exception as e:
			if self._shouldLogConfigAtStartup(profileCopy):
				# We must log at info level here as the logHandler hasn't been set to log at debug level yet.
				log.info(f"Config before schema update:\n{profileCopy}", redactSecrets=True)
			raise e  # noqa: TRY201

		if self._shouldLogConfigAtStartup(profile):
			# We must log at info level here as the logHandler hasn't been set to log at debug level yet.
			log.info(
				f"Config loaded (after upgrade, and in the state it will be used by NVDA):\n{profile}",
				redactSecrets=True,
			)
		return profile

	def __getitem__(self, key):
		if key in self.BASE_ONLY_SECTIONS:
			# Return these directly from the base configuration.
			return self.profiles[0][key]
		return self.rootSection[key]

	def __contains__(self, key):
		return key in self.rootSection

	def get(self, key, default=None):
		return self.rootSection.get(key, default)

	def __setitem__(self, key, val):
		self.rootSection[key] = val

	def dict(self):
		return self.rootSection.dict()

	def listProfiles(self):
		try:
			profileFiles = os.listdir(WritePaths.profilesDir)
		except FileNotFoundError:
			log.debugWarning("Profiles directory does not exist.")
			profileFiles = []
		for name in profileFiles:
			name, ext = os.path.splitext(name)
			if ext == ".ini":
				yield name

	def _getProfileFn(self, name: str) -> str:
		return WritePaths.getProfileConfigFile(name)

	def _getProfile(self, name, load=True):
		try:
			return self._profileCache[name]
		except KeyError:
			if not load:
				raise KeyError(name)

		# Load the profile.
		fn = self._getProfileFn(name)
		profile = self._loadConfig(fn, fileError=True)  # file must exist.
		profile.name = name
		profile.manual = False
		profile.triggered = False
		self._profileCache[name] = profile
		return profile

	def getProfile(self, name):
		"""Get a profile given its name.
		This is useful for checking whether a profile has been manually activated or triggered.
		@param name: The name of the profile.
		@type name: str
		@return: The profile object.
		@raise KeyError: If the profile is not loaded.
		"""
		return self._getProfile(name, load=False)

	def manualActivateProfile(self, name):
		"""Manually activate a profile.
		Only one profile can be manually active at a time.
		If another profile was manually activated, deactivate it first.
		If C{name} is C{None}, a profile will not be activated.
		@param name: The name of the profile or C{None} for no profile.
		@type name: str
		"""
		newProfile = self._getProfile(name) if name else None
		profiles = self._getProfileStack()
		if len(profiles) > 1:
			profile = profiles[-1]
			if profile.manual:
				del profiles[-1]
				profile.manual = False
		if newProfile is not None:
			newProfile.manual = True
			profiles.append(newProfile)
		self._handleProfileSwitch(profiles)

	def _markWriteProfileDirty(self, profile: ConfigObj):
		if profile.name is None:
			# The base config is always saved.
			return
		name = profile.name
		if name in self._profileCache:
			# An active profile may have been deleted during an atomic switch.
			self._dirtyProfiles.add(name)

	def _writeProfileToFile(self, filename: str, profile: ConfigObj):
		with FaultTolerantFile(filename) as f:
			profile.write(f)

	def save(self):
		"""Save all modified profiles and the base configuration to disk."""
		# #7598: give others a chance to either save settings early or terminate tasks.
		pre_configSave.notify()
		if not NVDAState.shouldWriteToDisk():
			log.info("Not writing profile, either --secure or --launcher args present")
			return
		try:
			self._writeProfileToFile(self.profiles[0].filename, self.profiles[0])
			log.info("Base configuration saved")
			for name in self._dirtyProfiles:
				self._writeProfileToFile(self._profileCache[name].filename, self._profileCache[name])
				log.info("Saved configuration profile %s" % name)  # noqa: UP031
			self._dirtyProfiles.clear()
		except PermissionError as e:
			log.warning("Error saving configuration; probably read only file system", exc_info=True)
			raise e  # noqa: TRY201
		except Exception as e:
			log.warning("Error saving configuration", exc_info=True)
			raise e  # noqa: TRY201
		post_configSave.notify()

	def reset(self, factoryDefaults=False):
		"""Reset the configuration to saved settings or factory defaults.
		@param factoryDefaults: C{True} to reset to factory defaults, C{False} to reset to saved configuration.
		@type factoryDefaults: bool
		"""
		pre_configReset.notify(factoryDefaults=factoryDefaults)
		self._pendingProfiles = None
		self._pendingProfileSwitchNotify = False
		self.profiles = []
		self._profileCache.clear()
		self._dirtyProfiles.clear()
		# Signal that we're initialising.
		self.rootSection = None
		self._initBaseConf(factoryDefaults=factoryDefaults)
		post_configReset.notify(factoryDefaults=factoryDefaults)

	def createProfile(self, name):
		"""Create a profile.
		@param name: The name of the profile to create.
		@type name: str
		@raise ValueError: If a profile with this name already exists.
		"""
		if not NVDAState.shouldWriteToDisk():
			log.debug("Not creating configuration profile, as shouldWriteToDisk returned False.")
			return
		if not name:
			raise ValueError("Missing name.")
		fn = self._getProfileFn(name)
		if os.path.isfile(fn):
			raise ValueError("A profile with the same name already exists: %s" % name)  # noqa: UP031
		# Just create an empty file to make sure we can.
		open(fn, "w").close()
		# Register a script for the new profile.
		# Import late to avoid circular import.
		from globalCommands import ConfigProfileActivationCommands

		ConfigProfileActivationCommands.addScriptForProfile(name)

	def deleteProfile(self, name):
		"""Delete a profile.
		@param name: The name of the profile to delete.
		@type name: str
		@raise LookupError: If the profile doesn't exist.
		"""
		if not NVDAState.shouldWriteToDisk():
			log.debug("Not deleting profile, as shouldSaveToDisk returned False.")
			return
		fn = self._getProfileFn(name)
		if not os.path.isfile(fn):
			raise LookupError("No such profile: %s" % name)  # noqa: UP031
		os.remove(fn)
		# Remove the script for the deleted profile from the script collector.
		# Import late to avoid circular import.
		from globalCommands import ConfigProfileActivationCommands

		ConfigProfileActivationCommands.removeScriptForProfile(name)
		# Remove any triggers associated with this profile.
		allTriggers = self.triggersToProfiles
		# You can't delete from a dict while iterating through it.
		delTrigs = [trigSpec for trigSpec, trigProfile in allTriggers.items() if trigProfile == name]
		if delTrigs:
			for trigSpec in delTrigs:
				del allTriggers[trigSpec]
			self.saveProfileTriggers()
		# Check if this profile was active.
		delProfile = None
		profiles = self._getProfileStack()
		for index in range(len(profiles) - 1, -1, -1):
			profile = profiles[index]
			if profile.name == name:
				# Deactivate it.
				del profiles[index]
				delProfile = profile
		self._handleProfileSwitch(profiles)
		self._profileCache.pop(name, None)
		self._dirtyProfiles.discard(name)
		if not delProfile:
			return
		if self._suspendedTriggers:
			# Remove any suspended triggers referring to this profile.
			# As the dictionary changes during iteration, wrap this inside a list call.
			for trigger in list(self._suspendedTriggers):
				if trigger._profile == delProfile:
					del self._suspendedTriggers[trigger]

	def renameProfile(self, oldName, newName):
		"""Rename a profile.
		@param oldName: The current name of the profile.
		@type oldName: str
		@param newName: The new name for the profile.
		@type newName: str
		@raise LookupError: If the profile doesn't exist.
		@raise ValueError: If a profile with the new name already exists.
		"""
		if not NVDAState.shouldWriteToDisk():
			log.debug("Not renaming profile, as shouldWriteToDisk returned False.")
			return
		if newName == oldName:
			return
		if not newName:
			raise ValueError("Missing newName")
		oldFn = self._getProfileFn(oldName)
		newFn = self._getProfileFn(newName)
		if not os.path.isfile(oldFn):
			raise LookupError("No such profile: %s" % oldName)  # noqa: UP031
		# Windows file names are case insensitive,
		# so only test for file existence if the names don't match case insensitively.
		if oldName.lower() != newName.lower() and os.path.isfile(newFn):
			raise ValueError("A profile with the same name already exists: %s" % newName)  # noqa: UP031

		os.rename(oldFn, newFn)
		# Update any associated triggers.
		allTriggers = self.triggersToProfiles
		saveTrigs = False
		for trigSpec, trigProfile in allTriggers.items():
			if trigProfile == oldName:
				allTriggers[trigSpec] = newName
				saveTrigs = True
		if saveTrigs:
			self.saveProfileTriggers()
		# Rename the script for the profile.
		# Import late to avoid circular import.
		from globalCommands import ConfigProfileActivationCommands

		ConfigProfileActivationCommands.updateScriptForRenamedProfile(oldName, newName)
		try:
			profile = self._profileCache.pop(oldName)
		except KeyError:
			# The profile hasn't been loaded, so there's nothing more to do.
			return
		profile.name = newName
		self._profileCache[newName] = profile
		try:
			self._dirtyProfiles.remove(oldName)
		except KeyError:
			# The profile wasn't dirty.
			return
		self._dirtyProfiles.add(newName)

	def _triggerProfileEnter(self, trigger):
		"""Called by L{ProfileTrigger.enter}}}."""
		if not self.profileTriggersEnabled:
			return
		if self._suspendedTriggers is not None:
			self._suspendedTriggers[trigger] = "enter"
			return

		log.debug("Activating triggered profile %s" % trigger.profileName)  # noqa: UP031
		try:
			profile = trigger._profile = self._getProfile(trigger.profileName)
		except:
			trigger._profile = None
			raise
		profile.triggered = True
		profiles = self._getProfileStack()
		if len(profiles) > 1 and profiles[-1].manual:
			# There's a manually activated profile.
			# Manually activated profiles must be at the top of the stack, so insert this one below.
			profiles.insert(-1, profile)
		else:
			profiles.append(profile)
		self._handleProfileSwitch(profiles, trigger._shouldNotifyProfileSwitch)

	def _triggerProfileExit(self, trigger):
		"""Called by L{ProfileTrigger.exit}}}."""
		if not self.profileTriggersEnabled:
			return
		if self._suspendedTriggers is not None:
			if trigger in self._suspendedTriggers:
				# This trigger was entered and is now being exited.
				# These cancel each other out.
				del self._suspendedTriggers[trigger]
			else:
				self._suspendedTriggers[trigger] = "exit"
			return

		profile = trigger._profile
		if profile is None:
			return
		log.debug("Deactivating triggered profile %s" % trigger.profileName)  # noqa: UP031
		profile.triggered = False
		profiles = self._getProfileStack()
		try:
			profiles.remove(profile)
		except ValueError:
			# This is probably due to the user resetting the configuration.
			log.debugWarning("Profile not active when exiting trigger")
			return
		self._handleProfileSwitch(profiles, trigger._shouldNotifyProfileSwitch)

	@contextlib.contextmanager
	def atomicProfileSwitch(self):
		"""Indicate that multiple profile switches should be treated as one.
		This is useful when multiple triggers may be exited/entered at once;
		e.g. when switching applications.
		While multiple switches aren't harmful, they might take longer;
		e.g. unnecessarily switching speech synthesizers or braille displays.
		This is a context manager to be used with the C{with} statement.
		"""
		wasHandlingProfileSwitch = self._shouldHandleProfileSwitch
		self._shouldHandleProfileSwitch = False
		try:
			yield
		finally:
			self._shouldHandleProfileSwitch = wasHandlingProfileSwitch
			if wasHandlingProfileSwitch and self._pendingProfiles is not None:
				profiles = self._pendingProfiles
				shouldNotify = self._pendingProfileSwitchNotify
				self._pendingProfiles = None
				self._pendingProfileSwitchNotify = False
				self._handleProfileSwitch(profiles, shouldNotify)

	def suspendProfileTriggers(self):
		"""Suspend handling of profile triggers.
		Any triggers that currently apply will continue to apply.
		Subsequent enters or exits will not apply until triggers are resumed.
		@see: L{resumeTriggers}
		"""
		if self._suspendedTriggers is not None:
			return
		self._suspendedTriggers = OrderedDict()

	def resumeProfileTriggers(self):
		"""Resume handling of profile triggers after previous suspension.
		Any trigger enters or exits that occurred while triggers were suspended will be applied.
		Trigger handling will then return to normal.
		@see: L{suspendTriggers}
		"""
		if self._suspendedTriggers is None:
			return
		triggers = self._suspendedTriggers
		self._suspendedTriggers = None
		with self.atomicProfileSwitch():
			for trigger, action in triggers.items():
				trigger.enter() if action == "enter" else trigger.exit()

	def disableProfileTriggers(self):
		"""Temporarily disable all profile triggers.
		Any triggered profiles will be deactivated and subsequent triggers will not apply.
		Call L{enableTriggers} to re-enable triggers.
		"""
		if not self.profileTriggersEnabled:
			return
		self.profileTriggersEnabled = False
		profiles = self._getProfileStack()
		for profile in profiles[1:]:
			profile.triggered = False
		if len(profiles) > 1 and profiles[-1].manual:
			del profiles[1:-1]
		else:
			del profiles[1:]
		self._suspendedTriggers = None
		self._handleProfileSwitch(profiles)

	def enableProfileTriggers(self):
		"""Re-enable profile triggers after they were previously disabled."""
		self.profileTriggersEnabled = True

	def _loadProfileTriggers(self):
		fn = WritePaths.profileTriggersFile
		try:
			cobj = ConfigObj(fn, indent_type="\t", encoding="UTF-8")
		except:  # noqa: E722
			log.error("Error loading profile triggers", exc_info=True)  # noqa: G201
			cobj = ConfigObj(None, indent_type="\t", encoding="UTF-8")
			cobj.filename = fn
		# Python converts \r\n to \n when reading files in Windows, so ConfigObj can't determine the true line ending.
		cobj.newlines = "\r\n"
		try:
			self.triggersToProfiles = cobj["triggersToProfiles"]
		except KeyError:
			cobj["triggersToProfiles"] = {}
			# ConfigObj will have mutated this into a configobj.Section.
			self.triggersToProfiles = cobj["triggersToProfiles"]

	def saveProfileTriggers(self):
		"""Save profile trigger information to disk.
		This should be called whenever L{profilesToTriggers} is modified.
		"""
		if not NVDAState.shouldWriteToDisk():
			# Never save if running securely.
			log.debug("Not saving profile triggers, as shouldWriteToDisk returned False.")
			return
		self.triggersToProfiles.parent.write()
		log.info("Profile triggers saved")

	def _getSpecFromKeyPath(self, keyPath):
		if not keyPath or len(keyPath) < 1:
			raise ValueError("Key path not provided")

		spec = conf.spec
		for nextKey in keyPath:
			spec = spec[nextKey]
		return spec

	def _getConfigValidation(self, spec):
		"""returns a tuple with the spec for the config spec:
		("type", [], {}, "default value") EG:
		- (u'boolean', [], {}, u'false')
		- (u'integer', [], {'max': u'255', 'min': u'1'}, u'192')
		- (u'option', [u'changedContext', u'fill', u'scroll'], {}, u'changedContext')
		"""
		return conf.validator._parse_with_caching(spec)

	def getConfigValidation(self, keyPath):
		"""Get a config validation details
		This can be used to get a L{ConfigValidationData} containing the type, default, options list, or
		other validation parameters (min, max, etc) for a config key.
		@param keyPath: a sequence of the identifiers leading to the config key. EG ("braille", "messageTimeout")
		@return ConfigValidationData
		"""
		spec = self._getSpecFromKeyPath(keyPath)
		parsedSpec = self._getConfigValidation(spec)
		data = ConfigValidationData(parsedSpec[0])
		data.args = parsedSpec[1]
		data.kwargs = parsedSpec[2]
		data.default = conf.validator.get_default_value(spec)
		return data

	def getConfigValue(self, *keyPath: *tuple[str, str, *tuple[str, ...]]) -> any:
		"""
		Retrieves the value of a configuration key.
		:param keyPath: The path to the configuration key to retrieve.
		:return: The value of the specified configuration key.
		"""
		return functools.reduce(lambda d, x: d.get(x), keyPath, self)

	def setConfigValue(
		self,
		value: bool | float | str,
		*keyPath: *tuple[str, str, *tuple[str, ...]],
	) -> None:
		"""
		Sets the value of a configuration key.
		:param value: The value to set for the configuration key.
		:param keyPath: The path to the configuration key to set.
		:return: None.
		"""
		dictToUpdate = functools.reduce(lambda d, x: d.get(x), keyPath[:-1], self)
		dictToUpdate[keyPath[-1]] = value

	def _getConfigValueRange(self, *keyPath: tuple[str, str, *tuple[str, ...]]) -> tuple[float, float]:
		"""
		Gets the minimum and maximum allowed values for a configuration key.
		:param keyPath: The path to The configuration key to evaluate.
		:return: A tuple of (minValue, maxValue).
		"""
		validation = self.getConfigValidation(keyPath)
		minValue = float(validation.kwargs["min"])
		maxValue = float(validation.kwargs["max"])
		return minValue, maxValue

	def _clampValue(self, currentValue: float, minValue: float, maxValue: float, step: float) -> float:
		"""
		Calculates a new value by applying a step, constrained within min/max bounds.
		:param currentValue: The current value.
		:param minValue: The minimum allowed value.
		:param maxValue: The maximum allowed value.
		:param step: The amount to change the value by (positive or negative).
		:return: The new value, clamped between min and max.
		"""
		return min(max(currentValue + step, minValue), maxValue)

	def valueToPercentage(self, *keyPath: tuple[str, str, *tuple[str, ...]]) -> int:
		"""
		Calculates the percentage representation of a configuration value within its defined range.
		:param keyPath: The path to the configuration key to evaluate.
		:return: The percentage (0-100) of the value within the range.
		"""
		minValue, maxValue = self._getConfigValueRange(*keyPath)
		currentValue = self.getConfigValue(*keyPath)
		return round((currentValue - minValue) / (maxValue - minValue) * 100)

	def percentageToValue(self, *keyPath: tuple[str, str, *tuple[str, ...]], percentage: int) -> float:
		"""
		Calculates the configuration value corresponding to a given percentage within its defined range.
		:param keyPath: The path to the configuration key to evaluate.
		:param percentage: The percentage (0-100) to convert to a value.
		:return: The value corresponding to the given percentage within the defined range.
		"""
		minValue, maxValue = self._getConfigValueRange(*keyPath)
		percentage = max(0, min(100, percentage))
		value = minValue + (maxValue - minValue) * (percentage / 100)
		return value

	def clampedIncrementAndUpdateConfig(
		self,
		*keyPath: tuple[str, str, *tuple[str, ...]],
		step: float,
	) -> None:
		"""
		Updates a configuration value by applying a step, constrained within its valid range.
		:param keyPath: The path to the configuration key to update.
		:param step: The step adjustment value (positive, negative, or 0).
		"""
		currentValue = self.getConfigValue(*keyPath)
		minValue, maxValue = self._getConfigValueRange(*keyPath)
		newValue = self._clampValue(currentValue, minValue, maxValue, step)
		self.setConfigValue(newValue, *keyPath)


class ConfigValidationData:
	validationFuncName: str | None = None

	def __init__(self, validationFuncName):
		self.validationFuncName = validationFuncName
		super().__init__()

	# args passed to the convert function
	args: list[Any] = []  # noqa: RUF012

	# kwargs passed to the convert function.
	kwargs: dict[str, Any] = {}  # noqa: RUF012
	# the default value, used when config is missing.
	default = None  # converted to the appropriate type


class _BaseOnlySection(Section):
	"""A section of the base configuration which converts values set for feature flags to FeatureFlag objects.
	Base only sections are returned directly from the base configuration,
	so they don't benefit from the validation in AggregatedSection.
	"""

	_validator: Validator = Validator({"_featureFlag": _validateConfig_featureFlag})

	@classmethod
	def convert(cls, section: Section) -> None:
		"""Convert a validated section and its subsections in place.

		:param section: The section to convert.
		"""
		# ConfigObj always creates plain sections, and copying them would lose comments from the file.
		section.__class__ = cls
		for name in section.sections:
			cls.convert(section[name])

	def __setitem__(self, key: str, value: Any, unrepr: bool = False) -> None:
		spec = self.configspec.get(key) if self.configspec else None
		if isinstance(spec, str) and spec.startswith("_featureFlag("):
			value = self._validator.check(spec, value)
		super().__setitem__(key, value, unrepr)


class AggregatedSection:
	"""A view of a section of configuration which aggregates settings from a stack of profiles."""

	# TODO: move to config.aggregatedSection

	def __init__(
		self,
		manager: ConfigManager,
		path: tuple[str, ...],
		spec: ConfigObj,
		profiles: list[ConfigObj],
		*,
		_rootSection: AggregatedSection | None = None,
	):
		self.manager = manager
		self.path = path
		self._spec = spec
		#: The relevant section in all of the profiles.
		self.profiles = profiles
		# Keep writes bound to this view even if the manager switches profiles.
		self._rootSection = _rootSection if _rootSection is not None else self
		self._cache: aggregatedSection._cacheT = {}

	@staticmethod
	def _isSection(val: Any) -> bool:
		"""Checks if a given value or spec is a section of a config profile."""
		return isinstance(val, dict)

	def __getitem__(
		self,
		key: aggregatedSection._cacheKeyT,
		checkValidity: bool = True,
	):
		# Try the cache first.
		try:
			val = self._cache[key]
		except KeyError:
			pass
		else:
			if val is KeyError:
				# We know there's no such setting.
				raise KeyError(key)
			return val

		spec = self._spec.get(key)
		foundSection = False
		if self._isSection(spec):
			foundSection = True

		# Walk through the profiles looking for the key.
		# If it's a section, collect that section from all profiles.
		subProfiles = []
		for profile in reversed(self.profiles):
			try:
				val = profile[key]
			except KeyError, TypeError:
				# Indicate that this key doesn't exist in this profile.
				subProfiles.append(None)
				continue
			if self._isSection(val):
				foundSection = True
				subProfiles.append(val)
			else:
				# This is a setting.
				if not checkValidity:
					return val  # Never cache unvalidated values
				return self._cacheLeaf(key, spec, val)
		subProfiles.reverse()

		if not foundSection and spec:
			# This might have a default.
			try:
				val = self.manager.validator.get_default_value(spec)
			except KeyError:
				pass
			else:
				self._cache[key] = val
				return val

		if not foundSection:
			# The key doesn't exist, so cache this fact.
			self._cache[key] = KeyError
			raise KeyError(key)

		if spec is None:
			# Create this section in the config spec.
			self._spec[key] = {}
			# ConfigObj might have mutated this into a configobj.Section.
			spec = self._spec[key]
		sect = self._cache[key] = AggregatedSection(
			self.manager,
			self.path + (key,),
			spec,
			subProfiles,
			_rootSection=self._rootSection,
		)
		return sect

	def __contains__(self, key):
		try:
			self[key]
			return True
		except KeyError:
			return False

	def get(self, key, default=None):
		try:
			return self[key]
		except KeyError:
			return default

	def isSet(self, key):
		"""Check whether a given key has been explicitly set.
		This is sometimes useful because it can return C{False} even if there is a default for the key.
		@return: C{True} if the key has been explicitly set, C{False} if not.
		@rtype: bool
		"""
		for profile in self.profiles:
			if not profile:
				continue
			if key in profile:
				return True
		return False

	def _cacheLeaf(self, key, spec, val):
		if spec:
			# Validate and convert the value.
			val = self.manager.validator.check(spec, val)
		self._cache[key] = val
		return val

	def __iter__(self):
		keys = set()
		# Start with the cached items.
		for key, val in self._cache.items():
			keys.add(key)
			if val is not KeyError:
				yield key
		# Walk through the profiles and spec looking for items not yet cached.
		for profile in itertools.chain(reversed(self.profiles), (self._spec,)):
			if not profile:
				continue
			for key in profile:
				if key in keys:
					continue
				keys.add(key)
				yield key

	def items(self):
		for key in self:
			try:
				yield (key, self[key])
			except KeyError:
				# This could happen if the item is in the spec but there's no default.
				pass

	def copy(self):
		return dict(self.items())

	def dict(self):
		"""Return a deepcopy of self as a dictionary.
		Adapted from L{configobj.Section.dict}.
		"""
		newdict = {}
		for key, value in self.items():
			if isinstance(value, AggregatedSection):
				value = value.dict()
			elif isinstance(value, list):
				# create a copy rather than a reference
				value = list(value)
			elif isinstance(value, tuple):
				# create a copy rather than a reference
				value = tuple(value)
			newdict[key] = value
		return newdict

	def __setitem__(
		self,
		key: aggregatedSection._cacheKeyT,
		val: aggregatedSection._cacheValueT,
	):
		spec = self._spec.get(key) if self.spec else None
		if self._isSection(spec) and not self._isSection(val):
			raise ValueError("Value must be a section")

		if self._isSection(spec) or self._isSection(val):
			# Update the profile.
			updateSect = self._getUpdateSection()
			updateSect[key] = val
			self.manager._markWriteProfileDirty(self._rootSection.profiles[-1])
			# ConfigObj will have mutated this into a configobj.Section.
			val = updateSect[key]
			cache = self._cache.get(key)
			if cache and cache is not KeyError:
				# An AggregatedSection has already been cached, so update it.
				cache = self._cache[key]
				cache.profiles[-1] = val
				cache._cache.clear()
			elif cache is KeyError:
				# This key now exists, so remove the cached non-existence.
				del self._cache[key]
			# If an AggregatedSection isn't already cached,
			# An appropriate AggregatedSection will be created the next time this section is fetched.
			return

		if spec:
			# Validate and convert the value.
			val = self.manager.validator.check(spec, val)

		try:
			# when setting the value we dont care if the existing value
			# is not valid.
			curVal = self.__getitem__(key, checkValidity=False)
		except KeyError:
			pass
		else:
			if self._isSection(val) or self._isSection(curVal):
				# If value is a section, continue to update
				pass
			elif str(val) == str(curVal):
				# Check str comparison as this is what is written to the config.
				# If the value is unchanged, do not update
				# or mark the profile as dirty.
				return

		# Set this value in the most recently activated profile.
		self._getUpdateSection()[key] = val
		self.manager._markWriteProfileDirty(self._rootSection.profiles[-1])
		self._cache[key] = val

		# Alias old config items to their new counterparts for backwards compatibility.
		# Uncomment when there are new links that need to be made.
		if BACK_COMPAT_TO < (2027, 1, 0) and NVDAState._allowDeprecatedAPI():
			self._linkDeprecatedValues(key, val)

	def _linkDeprecatedValues(self, key: aggregatedSection._cacheKeyT, val: aggregatedSection._cacheValueT):
		"""Link deprecated config keys and values to their replacements.

		:param key: The configuration key to link to its new or old counterpart.
		:param val: The value associated with the configuration key.

		Example of how to link values:

		>>> match self.path:
		>>> 	...
		>>> 	case ("path", "segments"):
		>>> 		...
		>>> 		match key:
		>>> 			case "newKey":
		>>> 				# Do something to alias the new path/key to the old path/key for backwards compatibility.
		>>> 			case "oldKey":
		>>> 				# Do something to alias the old path/key to the new path/key for forwards compatibility.
		>>> 			case _:
		>>> 				# We don't care about other keys in this section.
		>>> 				return
		>>> 	case _:
		>>> 		# We don't care about other sections.
		>>> 		return
		>>> ...
		"""
		# cacheVal defaults to val; overridden when profile and cache need different types.
		cacheVal = val
		match self.path:
			case "braille":
				match key:
					case "wordWrap":
						# The "wordWrap" setting was renamed to "textWrap" and became a feature flag.
						log.warning(
							"braille.wordWrap is deprecated. Use braille.textWrap instead.",
							stack_info=True,
						)
						key = "textWrap"
						flagEnum = BrailleTextWrapFlag.AT_WORD_BOUNDARIES if val else BrailleTextWrapFlag.NONE
						# Profile stores strings; cache must hold a validated FeatureFlag object
						# (matching what __setitem__ normally stores) so .calculated() works on next read.
						# Validate through the spec to avoid hardcoding behaviorOfDefault here.
						val = flagEnum.name
						cacheVal = self.manager.validator.check(self._spec[key], val)
					case "textWrap":
						# The "textWrap" setting was added in place of "wordWrap" and became a feature flag.
						key = "wordWrap"
						calculated: BrailleTextWrapFlag = val.calculated()
						val = calculated == BrailleTextWrapFlag.AT_WORD_BOUNDARIES
						cacheVal = val

					case _:
						# We don't care about other keys in this section.
						return

			case _:
				# We don't care about other sections.
				return

		# Update the value in the most recently activated profile.
		# If we have reached this point, we must have a new key and value to set.
		self._getUpdateSection()[key] = val
		self._cache[key] = cacheVal

	def _getUpdateSection(self):
		profile = self.profiles[-1]
		if profile is not None:
			# This section already exists in the profile.
			return profile

		section = self._rootSection
		profile = section.profiles[-1]
		for part in self.path:
			parentProfile = profile
			section = section[part]
			profile = section.profiles[-1]
			if profile is None:
				# This section doesn't exist in the profile yet.
				# Create it and update the AggregatedSection.
				parentProfile[part] = {}
				# ConfigObj might have mutated this into a configobj.Section.
				profile = section.profiles[-1] = parentProfile[part]
		return profile

	@property
	def spec(self):
		return self._spec

	@spec.setter
	def spec(self, val):
		# This section is being replaced.
		# Clear it and replace the content so it remains linked to the main spec.
		self._spec.clear()
		self._spec.update(val)


class ProfileTrigger:
	"""A trigger for automatic activation/deactivation of a configuration profile.
	The user can associate a profile with a trigger.
	When the trigger applies, the associated profile is activated.
	When the trigger no longer applies, the profile is deactivated.
	L{spec} is a string used to search for this trigger and must be implemented.
	To signal that this trigger applies, call L{enter}.
	To signal that it no longer applies, call L{exit}.
	Alternatively, you can use this object as a context manager via the with statement;
	i.e. this trigger will apply only inside the with block.
	"""

	#: Whether to notify handlers when activating a triggered profile.
	#: This should usually be C{True}, but might be set to C{False} when
	#: only specific settings should be applied.
	#: For example, when switching profiles during a speech sequence,
	#: we only want to apply speech settings, not switch braille displays.
	_shouldNotifyProfileSwitch = True

	@baseObject.Getter
	def spec(self):
		"""The trigger specification.
		This is a string used to search for this trigger in the user's configuration.
		@rtype: str
		"""
		raise NotImplementedError

	@property
	def hasProfile(self):
		"""Whether this trigger has an associated profile.
		@rtype: bool
		"""
		return self.spec in conf.triggersToProfiles

	def enter(self):
		"""Signal that this trigger applies.
		The associated profile (if any) will be activated.
		"""
		try:
			self.profileName = conf.triggersToProfiles[self.spec]
		except KeyError:
			self.profileName = None
			return
		try:
			conf._triggerProfileEnter(self)
		except:  # noqa: E722
			log.error(  # noqa: G201
				"Error entering trigger %s, profile %s" % (self.spec, self.profileName),  # noqa: UP031
				exc_info=True,
			)

	__enter__ = enter

	def exit(self):
		"""Signal that this trigger no longer applies.
		The associated profile (if any) will be deactivated.
		"""
		if not self.profileName:
			return
		try:
			conf._triggerProfileExit(self)
		except:  # noqa: E722
			log.error(  # noqa: G201
				"Error exiting trigger %s, profile %s" % (self.spec, self.profileName),  # noqa: UP031
				exc_info=True,
			)

	def __exit__(self, excType, excVal, traceback):
		self.exit()


class AllowUiaInChromium(Enum):
	_DEFAULT = 0  # maps to 'when necessary'
	WHEN_NECESSARY = 1  # the current default
	YES = 2
	NO = 3

	@staticmethod
	def getConfig() -> AllowUiaInChromium:
		allow = AllowUiaInChromium(conf["UIA"]["allowInChromium"])
		if allow == AllowUiaInChromium._DEFAULT:
			return AllowUiaInChromium.WHEN_NECESSARY
		return allow


class AllowUiaInMSWord(Enum):
	_DEFAULT = 0  # maps to 'where suitable'
	WHEN_NECESSARY = 1
	WHERE_SUITABLE = 2
	ALWAYS = 3

	@staticmethod
	def getConfig() -> AllowUiaInMSWord:
		allow = AllowUiaInMSWord(conf["UIA"]["allowInMSWord"])
		if allow == AllowUiaInMSWord._DEFAULT:
			return AllowUiaInMSWord.WHERE_SUITABLE
		return allow
