#!/usr/bin/env python3
# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2009-2026 NV Access Limited, Cyrille Bougot, Christopher Toth, Leonard de Ruijter
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""NVDA slave process
Performs miscellaneous tasks which need to be performed in a separate process.
"""

import os
import sys

import globalVars
import logHandler
import monkeyPatches.comtypesMonkeyPatches
import NVDAState
import winBindings.kernel32

# Ensure that slave uses generated comInterfaces by adding our comInterfaces to `comtypes.gen` search path.
monkeyPatches.comtypesMonkeyPatches.appendComInterfacesToGenSearchPath()


if NVDAState.isRunningAsSource():
	globalVars.appDir = os.path.abspath(os.path.dirname(__file__))
else:
	# Error messages (which are only for debugging) should not cause the py2exe log message box to appear.
	sys.stderr = sys.stdout
	globalVars.appDir = sys.prefix


# #2391: some functions may still require the current directory to be set to NVDA's app dir
os.chdir(globalVars.appDir)
globalVars.appPid = os.getpid()


def getNvdaHelperRemote():
	import ctypes

	import winKernel

	h = winBindings.kernel32.LoadLibraryEx(
		NVDAState.ReadPaths.nvdaHelperRemoteDll,
		0,
		# Using an altered search path is necessary here
		# As NVDAHelperRemote needs to locate dependent dlls in the same directory
		# such as IAccessible2proxy.dll.
		winKernel.LOAD_WITH_ALTERED_SEARCH_PATH,
	)
	remoteLib = ctypes.CDLL("nvdaHelperRemote", handle=h)
	return remoteLib


def main():
	import _installer as installer

	try:
		action = sys.argv[1]
	except IndexError:
		sys.exit("No action")
	args = sys.argv[2:]

	try:
		if action == "install":
			installer.install(
				bool(int(args[0])),
				bool(int(args[1])),
				bool(int(args[2])),
				progressCallback=getNvdaHelperRemote().nvdaControllerInternal_progressNotify,
			)
		elif action == "unregisterInstall":
			installer.unregisterInstallation()
		elif action == "checkCanUninstall":
			# Only look for the copy being uninstalled, which is the one this process belongs to.
			# A portable copy may be running to provide speech or braille during uninstallation.
			# Wait, as a copy on the secure desktop may still be exiting after the UAC prompt.
			if installer._waitForRunningNVDAProcesses([globalVars.appDir]):
				import winUser

				winUser.MessageBox(
					0,
					_(
						# Translators: the message that is shown when the user tries to uninstall NVDA
						# while it is running.
						"NVDA cannot be uninstalled while it is running.\n"
						"Please exit NVDA, then run the uninstaller again.\n"
						"NVDA may also be running on another logged-on user account.",
					),
					# Translators: the title of the error dialog that is shown when NVDA cannot be uninstalled.
					_("Cannot Uninstall NVDA"),
					winUser.MB_ICONERROR,
				)
				# The uninstaller only stops for this exit code (see uninstaller/uninst.nsi).
				sys.exit(3)
		elif action == "fixCOMRegistrations":
			import COMRegistrationFixes

			COMRegistrationFixes.fixCOMRegistrations()
		elif action == "launchNVDA":
			import subprocess

			import shellapi
			import winUser

			shellapi.ShellExecute(
				0,
				None,
				r"%s\nvda.exe" % sys.prefix,  # noqa: UP031
				subprocess.list2cmdline(args),
				None,
				winUser.SW_SHOWNORMAL,
			)
		elif action == "setNvdaSystemConfig":
			import config

			config._setSystemConfig(args[0], addonsToCopy=args[1:])
		elif action == "config_setStartOnLogonScreen":
			enable = bool(int(args[0]))
			import config

			config._setStartOnLogonScreen(enable)
		elif action == "explore_userConfigPath":
			ret = getNvdaHelperRemote().nvdaControllerInternal_openConfigDirectory()
			if ret != 0:  # NVDA is not running
				import systemUtils

				systemUtils.openDefaultConfigurationDirectory()
		elif action == "addons_installAddonPackage":
			try:
				addonPath = args[0]
			except IndexError:
				raise ValueError("Addon path was not provided.")
			ret = getNvdaHelperRemote().nvdaControllerInternal_installAddonPackageFromPath(addonPath)
			if ret != 0:
				import winUser

				winUser.MessageBox(
					0,
					_(
						# Translators: the message that is shown when the user tries to install an add-on
						# from windows explorer and NVDA is not running.
						"Cannot install NVDA add-on from {path}.\n"
						"You must be running NVDA to be able to install add-ons.",
					).format(path=addonPath),
					0,
					winUser.MB_ICONERROR,
				)
		elif action == "handleRemoteURL":
			try:
				url = args[0]
				ret = getNvdaHelperRemote().nvdaControllerInternal_handleRemoteURL(url)
				if ret != 0:
					raise RuntimeError(f"URL handling failed with code {ret}")
			except Exception:
				logHandler.log.error("Error handling remote URL", exc_info=True)  # noqa: G201
				sys.exit(1)
		elif action == "comGetActiveObject":
			import comHelper

			# py2exe scraps sys.stdout.
			sys.__stdout__.write("%s\n" % comHelper._lresultFromGetActiveObject(args[0], bool(int(args[1]))))  # noqa: UP031
			sys.__stdout__.flush()
			try:
				input()
			except EOFError:
				pass
		else:
			raise ValueError("No such action")

	except installer.RetriableFailure:
		logHandler.log.error("Task failed, try again", exc_info=True)  # noqa: G201
		sys.exit(2)
	except Exception:
		logHandler.log.error("slave error", exc_info=True)  # noqa: G201
		sys.exit(1)


if __name__ == "__main__":
	# Initialize remote logging back to NVDA
	logHandler.initialize(True)
	# Log at the most detailed level, and NVDA will filter it using its own level setting.
	logHandler.log.setLevel(logHandler.log.DEBUG)
	import languageHandler

	languageHandler.setLanguage("Windows")
	main()
