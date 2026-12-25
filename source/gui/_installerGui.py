# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2011-2026 NV Access Limited, Babbage B.v., Cyrille Bougot, Julien Cochuyt, Accessolutions, Bill Dengler, Joseph Lee, Takuya Nishimoto, Leonard de Ruijter, Shimmy0530, Andrew Johnson
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

import os
import subprocess
import sys
from ctypes import FormatError, GetLastError, byref
from ctypes.wintypes import HANDLE

import _installer as installer
import config
import core
import globalVars
import systemUtils
import ui
import winUser
import wx
from _installer import ComparisonState
from logHandler import log
from NVDAState import WritePaths
from utils.security import isRunningElevated
from winAPI.constants import SystemErrorCodes
from winBindings import shell32
from winBindings.advapi32 import (
	SE_PRIVILEGE,
	TOKEN_PRIVILEGES,
	AdjustTokenPrivileges,
	LookupPrivilegeValue,
	OpenProcessToken,
	PrivilegeName,
	TokenAccessRight,
)
from winBindings.kernel32 import GetCurrentProcess
from winBindings.user32 import EWX, SHTDN_REASON, ExitWindowsEx

import gui
import gui.contextHelp
from gui import guiHelper
from gui.dpiScalingHelper import DpiScalingHelperMixinWithoutInit
from gui.progressDialog import _DeterminateProgressDialog

from .message import DialogType, DisplayableError, MessageDialog, ReturnCode, displayDialogAsModal


def _shouldWarnBeforeUpdate() -> bool:
	"""Whether or not a warning about being unable to complete installation when connected as follower should be shown to the user."""
	from _remoteClient import _remoteClient

	return _remoteClient is not None and _remoteClient.isConnectedAsFollower and not shell32.IsUserAnAdmin()


def _canPortableConfigBeCopied() -> bool:
	# In some cases even though user requested to copy config from the portable copy during installation
	# it should not be done.
	if globalVars.appArgs.launcher:
		# Normally when running from the launcher
		# and configPath is not overridden by the user copying config during installation is rather pointless
		# as we would  copy it into itself.
		# However, if a user wants to run the launcher with a custom configPath,
		# it is likely that he wants to copy that configuration when installing.
		return WritePaths.configDir != config.getUserDefaultConfigPath(useInstalledPathIfExists=True)
	else:
		# For portable copies we want to avoid copying the configuration to itself,
		# so return True only if the configPath
		# does not point to the config of the installed copy in appdata.
		confPath = config.getInstalledUserConfigPath()
		if confPath and confPath == WritePaths.configDir:  # noqa: SIM103
			return False
		return True


def _restartWindows() -> bool:
	"""Issue a Windows restart command. Returns True if the command succeeded."""
	# In order to request  system restart,
	# we must have the SE_SHUTDOWN_NAME privilege.
	# Get a token for this process.
	hToken = HANDLE()
	if not OpenProcessToken(
		GetCurrentProcess(),
		TokenAccessRight.ADJUST_PRIVILEGES | TokenAccessRight.QUERY,
		byref(hToken),
	):
		log.error(
			f"Failed to open the current process token with the ADJUST_PRIVILEGES access right. {GetLastError()}: {FormatError()}",
		)
		return False
	privileges = TOKEN_PRIVILEGES()
	# Get the LUID for the shutdown privilege.
	if LookupPrivilegeValue(None, PrivilegeName.SHUTDOWN, byref(privileges.Privileges[0].Luid)) == 0:
		log.error(
			f"Failed to retrieve the LUID for the shutdown privilege. {GetLastError()}: {FormatError()}",
		)
		return False
	privileges.Privileges[0].Attributes = SE_PRIVILEGE.ENABLED
	privileges.PrivilegeCount = 1
	# Set the shutdown privilege for this process.
	# The return value can indicate success even if not all of the privileges were modified as requested.
	# But the last error code will be set to ERROR_SUCCESS if and only if all of the privileges were modified as requested.
	# So ignore the return value, and just check GetLastError.
	AdjustTokenPrivileges(hToken, False, byref(privileges), 0, None, None)
	if GetLastError() != SystemErrorCodes.SUCCESS:
		log.error(
			f"Failed to add the shutdown privilege to the current process. {GetLastError()}: {FormatError()}",
		)
		return False
	# Shut down the system and force all applications to close.
	if (
		ExitWindowsEx(
			EWX.REBOOT | EWX.RESTARTAPPS,
			SHTDN_REASON.MAJOR_APPLICATION | SHTDN_REASON.MINOR_INSTALLATION | SHTDN_REASON.FLAG_PLANNED,
		)
		== 0
	):
		log.error(f"Failed to trigger system restart. {GetLastError()}: {FormatError()}")
		return False
	# shutdown was successful
	return True


def _showPostInstallDialog(isUpdate: bool, startAfterInstall: bool) -> None:
	"""Show the post-install dialog after NVDA installation completes.

	Presents the user with options to restart Windows, start the installed copy,
	or exit NVDA.
	"""
	if isUpdate:
		message = _(
			# Translators: The message displayed when NVDA has been successfully updated,
			# shown in the post-install dialog.
			"Successfully updated your installation of NVDA."
			" It is recommended to restart Windows after updating."
			" NVDA may malfunction without a restart.",
		)
	else:
		message = _(
			# Translators: The message displayed when NVDA has been successfully installed,
			# shown in the post-install dialog.
			"Successfully installed NVDA."
			" It is recommended to restart Windows after installing."
			" NVDA may malfunction without a restart.",
		)
	dialog = MessageDialog(
		parent=gui.mainFrame,
		message=message,
		# Translators: The title of the post-install dialog.
		title=_("Success"),
		buttons=None,
		helpId="RestartWindowsAfterInstall",
	)
	if startAfterInstall:
		# Translators: Button in the post-install dialog to start the newly installed NVDA.
		dialog.addButton(ReturnCode.CUSTOM_1, label=_("&Start NVDA"), defaultFocus=True, fallbackAction=True)
	dialog.addButton(
		ReturnCode.CUSTOM_2,
		label=_(
			# Translators: Button in the post-install dialog to restart Windows immediately.
			"Restart &Windows",
		),
		defaultFocus=not startAfterInstall,
	)
	# Translators: Button in the post-install dialog to exit NVDA.
	dialog.addButton(ReturnCode.CANCEL, label=_("E&xit NVDA"), fallbackAction=not startAfterInstall)
	match dialog.ShowModal():
		case ReturnCode.CUSTOM_1:
			newNVDA = core.NewNVDAInstance(
				filePath=os.path.join(WritePaths.defaultInstallDir, "nvda.exe"),
				parameters=_generate_executionParameters(),
			)
			if not core.triggerNVDAExit(newNVDA):
				log.error("NVDA already in process of exiting, this indicates a logic error.")
		case ReturnCode.CUSTOM_2:
			# If we successfully request a system restart, we will be terminated by the shutdown sequence.
			# Other apps may require input before they can exit, so we should not exit just yet.
			if not _restartWindows():
				# Restart failed — inform the user.
				# Only exit if a new copy can be started so the user keeps a screen reader.
				gui.messageBox(
					# Translators: Message shown when Windows restart fails after NVDA installation.
					_("Failed to restart Windows. Please restart Windows manually."),
					# Translators: Title of the error dialog shown when Windows restart fails.
					_("Error"),
					wx.OK | wx.ICON_ERROR,
				)
				if startAfterInstall:
					newNVDA = core.NewNVDAInstance(
						filePath=os.path.join(WritePaths.defaultInstallDir, "nvda.exe"),
						parameters=_generate_executionParameters(),
					)
					if not core.triggerNVDAExit(newNVDA):
						log.error("NVDA already in process of exiting, this indicates a logic error.")
				else:
					if not core.triggerNVDAExit(None):
						log.error("NVDA already in process of exiting, this indicates a logic error.")
		case ReturnCode.CANCEL:
			if not core.triggerNVDAExit(None):
				log.error("NVDA already in process of exiting, this indicates a logic error.")
		case _ as returnCode:
			log.error(f"Unexpected return code from post-install dialog: {returnCode}")


def _isOtherNVDARunning() -> bool:
	"""Whether other copies of NVDA keep running from the install folders.
	The wait for them to exit runs in a background thread.
	"""
	return bool(
		systemUtils.ExecAndPump(installer._waitForRunningNVDAProcesses, installer._getInstallDirs()).funcRes,
	)


def _confirmTerminateRunningNVDA() -> bool:
	"""Ask the user whether running copies of NVDA that block the installation may be ended.

	:return: ``True`` if the user agrees to end them.
	"""
	message = _(
		# Translators: a message dialog asking whether to end running copies of NVDA before installing
		"Other copies of NVDA are running on this system. "
		"This can be a copy on the Windows sign-in screen or on another logged-on user account. "
		"They must be ended to continue the installation. "
		"They will not be restarted automatically. "
		"Users of those copies will lose any NVDA settings they have not saved. "
		"Do you want to end them now?",
	)
	# Translators: the title of a yes no dialog asking whether to end running copies of NVDA before installing
	title = _("NVDA Still Running")
	dialog = (
		MessageDialog(gui.mainFrame, message, title, buttons=None)
		.addNoButton(defaultFocus=True, fallbackAction=True)
		.addYesButton()
	)
	return dialog.ShowModal() == ReturnCode.YES


def _showInstallationFailedError() -> None:
	"""Tell the user that the installation of NVDA failed."""
	MessageDialog(
		gui.mainFrame,
		# Translators: The message displayed when an error occurs during installation of NVDA.
		_("The installation of NVDA failed. Please check the Log Viewer for more information."),
		# Translators: The title of a dialog presented when an error occurs.
		_("Error"),
		DialogType.ERROR,
	).ShowModal()


def doInstall(
	createDesktopShortcut: bool = True,
	startOnLogon: bool = False,
	isUpdate: bool = False,
	copyPortableConfig: bool = False,
	silent: bool = False,
	startAfterInstall: bool = True,
):
	"""Show a progress dialog and install NVDA.
	For updates that are not silent, the user is asked whether to end other copies of NVDA that keep running.
	The installation fails if the user chooses not to end them.
	"""
	progressDialog = _DeterminateProgressDialog(
		gui.mainFrame,
		# Translators: The title of the dialog presented while NVDA is being updated.
		_("Updating NVDA")
		if isUpdate
		# Translators: The title of the dialog presented while NVDA is being installed.
		else _("Installing NVDA"),
		# Translators: The message displayed while NVDA is being updated.
		_("Please wait while your previous installation of NVDA is being updated.")
		if isUpdate
		# Translators: The message displayed while NVDA is being installed.
		else _("Please wait while NVDA is being installed"),
	)
	shouldTerminateRunningNVDA = False
	if isUpdate and not silent:
		progressDialog.setStep(installer._InstallStep.WAIT_FOR_RUNNING_COPIES)
		shouldTerminateRunningNVDA = _isOtherNVDARunning()
	if shouldTerminateRunningNVDA and not _confirmTerminateRunningNVDA():
		progressDialog.done()
		log.warning("Installation cancelled, the user chose not to end the running copies of NVDA")
		_showInstallationFailedError()
		return
	if not shell32.IsUserAnAdmin():
		progressDialog.setStep(installer._InstallStep.ELEVATE)
	try:
		with progressDialog.receiveRemoteProgress(installer._InstallStep):
			res = systemUtils.execElevated(
				config.SLAVE_FILENAME,
				[
					"install",
					str(int(createDesktopShortcut)),
					str(int(startOnLogon)),
					str(int(shouldTerminateRunningNVDA)),
				],
				wait=True,
				handleAlreadyElevated=True,
			)
		if res == 2:
			raise installer.RetriableFailure
		if copyPortableConfig:
			installedUserConfigPath = config.getInstalledUserConfigPath()
			if installedUserConfigPath:  # noqa: SIM102
				if _canPortableConfigBeCopied():
					systemUtils.ExecAndPump(installer.copyUserConfig, installedUserConfigPath)
	except Exception as e:
		res = e
		log.error("Failed to execute installer", exc_info=True)  # noqa: G201
	progressDialog.done()
	del progressDialog
	if isinstance(res, installer.RetriableFailure):
		message = _(
			# Translators: a message dialog asking to retry or cancel when NVDA install fails
			"The installation is unable to remove or overwrite a file. "
			"Another copy of NVDA may be running on another logged-on user account. "
			"Please make sure all installed copies of NVDA are shut down and try the installation again.",
		)
		# Translators: the title of a retry cancel dialog when NVDA installation fails
		title = _("File in Use")
		if winUser.MessageBox(None, message, title, winUser.MB_RETRYCANCEL) == winUser.IDRETRY:
			return doInstall(
				createDesktopShortcut=createDesktopShortcut,
				startOnLogon=startOnLogon,
				copyPortableConfig=copyPortableConfig,
				isUpdate=isUpdate,
				silent=silent,
				startAfterInstall=startAfterInstall,
			)
	if res != 0:
		log.error("Installation failed: %s" % res)  # noqa: UP031
		_showInstallationFailedError()
		return

	startAfterInstall = startAfterInstall and not isRunningElevated()
	if not silent:
		_showPostInstallDialog(isUpdate=isUpdate, startAfterInstall=startAfterInstall)
		return

	newNVDA = None
	if startAfterInstall:
		newNVDA = core.NewNVDAInstance(
			filePath=os.path.join(WritePaths.defaultInstallDir, "nvda.exe"),
			parameters=_generate_executionParameters(),
		)
	if not core.triggerNVDAExit(newNVDA):
		log.error("NVDA already in process of exiting, this indicates a logic error.")


def _generate_executionParameters() -> str:
	executeParams: list[str] = []
	if globalVars.appArgs.disableAddons:
		executeParams.append("--disable-addons")
	# pass the config path to the new instance, so that if a custom config path is in use, it will be
	# inherited. We can't rely on WritePaths.configDir or appArgs.configPath here, as they could be set to
	# the default path, which may be a temporary directory, so we must sniff sys.argv.
	# Read sys.argv backwards, since the last instance of a CLI option takes effect.
	# We start from len-2 as the -c option must have a value, so it is guaranteed to take up 2 items in argv.
	for i in range(len(sys.argv) - 2, 0, -1):
		if sys.argv[i] in ("-c", "--config-path"):
			# We don't absolutise -c here because if it was provided by a previous copy of NVDA this will
			# have already been done, and if it was provided by the user absolutising it now will result in
			# it being in a temporary directory, which is almost certainly not what they want.
			executeParams.extend(("--config-path", sys.argv[i + 1]))
			break
	return subprocess.list2cmdline(executeParams)


def doSilentInstall(
	copyPortableConfig: bool = False,
	startAfterInstall: bool = True,
) -> None:
	"""Install NVDA without showing the Install NVDA screen.
	``core.main`` calls this for both the ``--install`` and ``--install-silent`` command line parameters.
	Updates use ``--install``.
	Only ``--install-silent`` makes the installation non-interactive.
	It still shows error messages.
	With ``--install``, the post-installation dialog is shown.
	When an existing installation is replaced, the user is also asked whether to end other running copies of NVDA.

	:param copyPortableConfig: Whether to copy the configuration of the running copy to the installed copy.
	:param startAfterInstall: Whether to start the installed copy after the installation.
	"""
	freshInstall = installer._comparePreviousInstall() is ComparisonState.FRESH_INSTALL
	startOnLogon = globalVars.appArgs.enableStartOnLogon
	if startOnLogon is None:
		startOnLogon = config.getStartOnLogonScreen() if not freshInstall else False
	# Currently, this function is only called by ``core.main`` when ``--install`` or ``--install-silent`` are provided at the command line.
	# The ``silent`` parameter to ``doInstall`` suppresses the question about running copies of NVDA and the post-installation restart dialog.
	# Since those should be shown unless this genuinely is a silent installation, use presence of ``--install-silent`` as the actual value of the ``silent`` argument.
	doInstall(
		createDesktopShortcut=installer.isDesktopShortcutInstalled() if not freshInstall else True,
		startOnLogon=startOnLogon,
		isUpdate=not freshInstall,
		copyPortableConfig=copyPortableConfig,
		silent=globalVars.appArgs.installSilent,
		startAfterInstall=startAfterInstall,
	)


class InstallerDialog(
	DpiScalingHelperMixinWithoutInit,
	gui.contextHelp.ContextHelpMixin,
	wx.Dialog,  # wxPython does not seem to call base class initializer, put last in MRO
):
	helpId = "InstallingNVDA"

	def __init__(self, parent, isUpdate):
		self.isUpdate = isUpdate
		self.textWrapWidth = 600
		# Translators: The title of the Install NVDA dialog.
		super().__init__(parent, title=_("Install NVDA"))

		import addonHandler
		from addonStore.models.version import (
			getAddonCompatibilityConfirmationMessage,
			getAddonCompatibilityMessage,
		)

		shouldAskAboutAddons = any(
			addonHandler.getIncompatibleAddons(
				# the defaults from the installer are ok. We are testing against the running version.
			),
		)

		mainSizer = self.mainSizer = wx.BoxSizer(wx.VERTICAL)
		sHelper = guiHelper.BoxSizerHelper(self, orientation=wx.VERTICAL)

		# Translators: An informational message in the Install NVDA dialog.
		msg = _("To install NVDA to your hard drive, please press the Continue button.")
		if self.isUpdate:
			msg += " " + _(
				# Translators: An informational message in the Install NVDA dialog.
				"A previous copy of NVDA has been found on your system. This copy will be updated.",
			)
			if not os.path.isdir(WritePaths.defaultInstallDir):
				msg += " " + _(
					# Translators: a message in the installer telling the user NVDA is now located in a different place.
					"The installation path for NVDA has changed. it will now  be installed in {path}",
				).format(path=WritePaths.defaultInstallDir)
		if shouldAskAboutAddons:
			msg += "\n\n" + getAddonCompatibilityMessage()

		text = sHelper.addItem(wx.StaticText(self, label=msg))
		text.Wrap(self.scaleSize(self.textWrapWidth))
		if shouldAskAboutAddons:
			self.confirmationCheckbox = sHelper.addItem(
				wx.CheckBox(
					self,
					label=getAddonCompatibilityConfirmationMessage(),
				),
			)
			self.bindHelpEvent("InstallWithIncompatibleAddons", self.confirmationCheckbox)
			self.confirmationCheckbox.SetFocus()

		# Translators: The label for a group box containing the NVDA installation dialog options.
		optionsLabel = _("Options")
		optionsSizer = sHelper.addItem(wx.StaticBoxSizer(wx.VERTICAL, self, label=optionsLabel))
		optionsHelper = guiHelper.BoxSizerHelper(self, sizer=optionsSizer)
		optionsBox = optionsSizer.GetStaticBox()

		# Translators: The label of a checkbox option in the Install NVDA dialog.
		startOnLogonText = _("Use NVDA during sign-in")
		self.startOnLogonCheckbox = optionsHelper.addItem(wx.CheckBox(optionsBox, label=startOnLogonText))
		self.bindHelpEvent("StartAtWindowsLogon", self.startOnLogonCheckbox)
		if globalVars.appArgs.enableStartOnLogon is not None:
			self.startOnLogonCheckbox.Value = globalVars.appArgs.enableStartOnLogon
		else:
			self.startOnLogonCheckbox.Value = config.getStartOnLogonScreen() if self.isUpdate else False

		shortcutIsPrevInstalled = installer.isDesktopShortcutInstalled()
		if self.isUpdate and shortcutIsPrevInstalled:
			# Translators: The label of a checkbox option in the Install NVDA dialog.
			keepShortCutText = _("&Keep existing desktop shortcut")
			keepShortCutBox = wx.CheckBox(optionsBox, label=keepShortCutText)
			self.createDesktopShortcutCheckbox = optionsHelper.addItem(keepShortCutBox)
		else:
			# Translators: The label of the option to create a desktop shortcut in the Install NVDA dialog.
			# If the shortcut key has been changed for this locale,
			# this change must also be reflected here.
			createShortcutText = _("Create &desktop icon and shortcut key (control+alt+n)")
			createShortcutBox = wx.CheckBox(optionsBox, label=createShortcutText)
			self.createDesktopShortcutCheckbox = optionsHelper.addItem(createShortcutBox)
		self.bindHelpEvent("CreateDesktopShortcut", self.createDesktopShortcutCheckbox)
		self.createDesktopShortcutCheckbox.Value = shortcutIsPrevInstalled if self.isUpdate else True

		# Translators: The label of a checkbox option in the Install NVDA dialog.
		createPortableText = _("Copy &portable configuration to current user account")
		createPortableBox = wx.CheckBox(optionsBox, label=createPortableText)
		self.copyPortableConfigCheckbox = optionsHelper.addItem(createPortableBox)
		self.bindHelpEvent("CopyPortableConfigurationToCurrentUserAccount", self.copyPortableConfigCheckbox)
		self.copyPortableConfigCheckbox.Value = (
			bool(globalVars.appArgs.copyPortableConfig) and _canPortableConfigBeCopied()
		)
		self.copyPortableConfigCheckbox.Enable(_canPortableConfigBeCopied())

		bHelper = sHelper.addDialogDismissButtons(guiHelper.ButtonHelper(wx.HORIZONTAL))
		if shouldAskAboutAddons:
			# Translators: The label of a button to launch the add-on compatibility review dialog.
			reviewAddonButton = bHelper.addButton(self, label=_("&Review add-ons..."))
			self.bindHelpEvent("InstallWithIncompatibleAddons", reviewAddonButton)
			reviewAddonButton.Bind(wx.EVT_BUTTON, self.onReviewAddons)

		# Translators: The label of a button to continue with the operation.
		continueButton = bHelper.addButton(self, label=_("&Continue"), id=wx.ID_OK)
		continueButton.SetDefault()
		continueButton.Bind(wx.EVT_BUTTON, self.onInstall)
		if shouldAskAboutAddons:
			self.confirmationCheckbox.Bind(
				wx.EVT_CHECKBOX,
				lambda evt: continueButton.Enable(not continueButton.Enabled),
			)
			continueButton.Enable(False)

		bHelper.addButton(self, id=wx.ID_CANCEL)
		# If we bind this using button.Bind, it fails to trigger when the dialog is closed.
		self.Bind(wx.EVT_BUTTON, self.onCancel, id=wx.ID_CANCEL)

		mainSizer.Add(sHelper.sizer, border=guiHelper.BORDER_FOR_DIALOGS, flag=wx.ALL)
		self.Sizer = mainSizer
		mainSizer.Fit(self)
		self.CentreOnScreen()

	def onInstall(self, evt):
		if not _warnAndConfirmIfInstallingRemotely(self.isUpdate):
			return
		self.Hide()
		doInstall(
			createDesktopShortcut=self.createDesktopShortcutCheckbox.Value,
			startOnLogon=self.startOnLogonCheckbox.Value,
			copyPortableConfig=self.copyPortableConfigCheckbox.Value,
			isUpdate=self.isUpdate,
		)
		wx.GetApp().ScheduleForDestruction(self)

	def onCancel(self, evt):
		self.Destroy()

	def onReviewAddons(self, evt):
		from gui import addonGui

		incompatibleAddons = addonGui.IncompatibleAddonsDialog(
			parent=self,
			# the defaults from the installer are fine. We are testing against the running version.
		)
		displayDialogAsModal(incompatibleAddons)


class InstallingOverNewerVersionDialog(
	DpiScalingHelperMixinWithoutInit,
	gui.contextHelp.ContextHelpMixin,
	wx.Dialog,  # wxPython does not seem to call base class initializer, put last in MRO
):
	helpId = "InstallingNVDA"

	_DOWNGRADE_WARNING = _(
		# Translators: A warning presented when the user attempts to downgrade NVDA
		# to an older version.
		"You are attempting to install an earlier version of NVDA "
		"than the version currently installed. "
		"If you really wish to revert to an earlier version, "
		"you should first cancel this installation "
		"and completely uninstall NVDA before installing the earlier version.",
	)

	_UNKNOWN_WARNING = _(
		# Translators: A warning presented when the installer is unable to determine
		# the state of the current NVDA installation.
		"An existing NVDA installation has been detected, "
		"but its version cannot be determined. "
		"If you are attempting to install an earlier version of NVDA, "
		"you should first cancel this installation "
		"and completely uninstall NVDA before installing the earlier version.",
	)

	_CONFIG_RESET_WARNING: str | None = _(
		# Translators: Added to the warning presented when the user attempts to install an earlier version of NVDA,
		# when this version of NVDA could not load the configuration of the installed copy.
		"This version of NVDA could not load your current configuration. "
		"If you install it, your configuration will be reset to factory defaults.",
	)

	def __init__(self, installState: ComparisonState = ComparisonState.DOWNGRADE):
		# Translators: The title of a warning dialog.
		super().__init__(gui.mainFrame, title=_("Warning"))
		self.installState = installState

		mainSizer = wx.BoxSizer(wx.VERTICAL)
		contentSizer = guiHelper.BoxSizerHelper(self, orientation=wx.VERTICAL)
		text = wx.StaticText(
			self,
			label=self._warningText,
		)
		text.Wrap(self.scaleSize(600))
		contentSizer.addItem(text)

		buttonHelper = guiHelper.ButtonHelper(orientation=wx.HORIZONTAL)
		buttonHelper.addButton(
			parent=self,
			id=wx.ID_OK,
			# Translators: The label of a button to proceed with installation,
			# even though this is not recommended.
			label=_("&Proceed with installation (not recommended)"),
		)
		cancelButton = buttonHelper.addButton(
			parent=self,
			id=wx.ID_CANCEL,
		)
		contentSizer.addDialogDismissButtons(buttonHelper)

		cancelButton.SetFocus()
		mainSizer.Add(contentSizer.sizer, border=guiHelper.BORDER_FOR_DIALOGS, flag=wx.ALL)
		self.Sizer = mainSizer
		self.SetSizer(mainSizer)
		mainSizer.Fit(self)
		self.CentreOnScreen()

	@property
	def _warningText(self) -> str:
		match self.installState:
			case ComparisonState.DOWNGRADE:
				warning = self._DOWNGRADE_WARNING
			case ComparisonState.UNKNOWN:
				warning = self._UNKNOWN_WARNING
			case _:
				raise ValueError(f"Invalid install state for warning dialog {self.installState}")
		# Only the launcher loads the installed copy's configuration.
		# If it could not load it, the earlier version being installed will not be able to either.
		# A portable copy can also install NVDA, but its configuration error is about its own configuration.
		if self._CONFIG_RESET_WARNING and globalVars.appArgs.launcher and config.conf.baseConfigError:
			warning = f"{warning}\n\n{self._CONFIG_RESET_WARNING}"
		return warning


class PortableCopyOverNewerVersionDialog(InstallingOverNewerVersionDialog):
	helpId = "CreatingAPortableCopy"

	# A portable copy has its own configuration, separate from the installed copy's.
	_CONFIG_RESET_WARNING = None

	_DOWNGRADE_WARNING = _(
		# Translators: A warning presented when the user attempts to downgrade NVDA
		# to an older version.
		"You are attempting to replace an existing portable copy of NVDA with an earlier version. "
		"Downgrading NVDA is not recommended. "
		"You should cancel this operation and create a new portable copy instead. ",
	)

	_UNKNOWN_WARNING = _(
		# Translators: A warning presented when the installer is unable to determine
		# the state of the current NVDA installation.
		"An existing copy of NVDA has been detected in the chosen directory, "
		"but its version cannot be determined. "
		"If you are attempting to downgrade to an earlier version of NVDA, "
		"you should cancel this operation and create a new portable copy. ",
	)


def showInstallGui():
	gui.mainFrame.prePopup()
	installState = installer._comparePreviousInstall()
	if installState in (ComparisonState.DOWNGRADE, ComparisonState.UNKNOWN):
		d = InstallingOverNewerVersionDialog(installState)
		with d:
			if d.ShowModal() == wx.ID_CANCEL:
				gui.mainFrame.postPopup()
				return
	InstallerDialog(gui.mainFrame, installState is not ComparisonState.FRESH_INSTALL).Show()
	gui.mainFrame.postPopup()


def _nvdaExistsInDir(directory: str) -> bool:
	return os.path.exists(os.path.join(directory, "nvda.exe"))


def _warnAndConfirmForNonEmptyDirectory(portableDirectory: str) -> bool:
	"""
	Display a warning message if the specified directory is not empty.
	:param portableDirectory: The directory to check.
	:return: True if the user wants to continue, False if the user wants to cancel.
	"""
	if not os.path.exists(portableDirectory):
		# The directory does not exist, so we can proceed.
		return True
	if not any(os.scandir(portableDirectory)):
		# The directory is empty, so we can proceed.
		return True
	if _nvdaExistsInDir(portableDirectory):
		if wx.NO == gui.messageBox(
			_(
				# Translators: The message displayed when the user has specified a destination directory
				# that already has a portable copy in the Create Portable NVDA dialog.
				"A portable copy already exists in the directory '{portableDirectory}'. "
				"Do you want to update it?",
			).format(portableDirectory=portableDirectory),
			# Translators: The title of a dialog presented when the user has specified a destination directory
			# that already has a portable copy in the Create Portable NVDA dialog.
			_("Portable Copy Exists"),
			wx.YES_NO | wx.ICON_QUESTION,
		):
			# The user does not want to update the existing portable copy, so we cancel.
			return False
		installState = installer._comparePreviousCopy(portableDirectory)
		if installState in (ComparisonState.DOWNGRADE, ComparisonState.UNKNOWN):
			d = PortableCopyOverNewerVersionDialog(installState)
			with d:
				if d.ShowModal() == wx.ID_CANCEL:
					gui.mainFrame.postPopup()
					return False
		return True
	return wx.YES == gui.messageBox(
		_(
			# Translators: The message displayed when the user has specified a destination directory
			# that already exists in the Create Portable NVDA dialog.
			"The specified directory '{portableDirectory}' is not empty. "
			"Proceeding will delete and replace existing files in the directory. "
			"Do you want to overwrite the contents of this folder? ",
		).format(portableDirectory=portableDirectory),
		# Translators: The title of a dialog presented when the user has specified a destination directory
		# that already exists in the Create Portable NVDA dialog.
		_("Directory Exists"),
		wx.YES_NO | wx.ICON_QUESTION,
	)


def _warnAndConfirmIfInstallingRemotely(isUpdate: bool) -> bool:
	if _shouldWarnBeforeUpdate():
		confirmationDialog = (
			MessageDialog(
				gui.mainFrame,
				(
					_(
						# Translators: Message shown to users when attempting to update NVDA
						# on a computer which is being remotely controlled via NVDA Remote Access
						"Updating NVDA when connected to NVDA Remote Access as the controlled computer is not recommended. ",
					)
					if isUpdate
					else _(
						# Translators: Message shown to users when attempting to install NVDA
						# on a computer which is being remotely controlled via NVDA Remote Access
						"Installing NVDA when connected to NVDA Remote Access as the controlled computer is not recommended. ",
					)
				)
				+ _(
					# Translators: Message shown to users when attempting to install or update NVDA from the launcher
					# on a computer which is being remotely controlled via NVDA Remote Access
					"You will be unable to respond to User Account Control (UAC) prompts from the controlling computer. "
					"You should only proceed if you have physical access to the controlled computer.\n\n"
					"Are you sure you want to continue?",
				),
				# Translators: The title of a dialog.
				_("Warning"),
				DialogType.WARNING,
				buttons=None,
			)
			.addNoButton(defaultFocus=True, fallbackAction=True)
			.addYesButton()
		)
		return confirmationDialog.ShowModal() == ReturnCode.YES
	return True


def _getUniqueNewPortableDirectory(basePath: str) -> str:
	"""
	Generate a new directory name for a portable copy of NVDA.
	:param basePath: The base path to use.
	:return: A new directory name.
	"""
	newPortableDirectory = os.path.join(basePath, "NVDA")
	i = 1
	while os.path.exists(newPortableDirectory):
		newPortableDirectory = os.path.join(basePath, f"NVDA_{i}")
		i += 1
	return newPortableDirectory


def _validatePortableDirectory(portableDirectory: str) -> str:
	"""Expand and validate the destination directory entered in the Create Portable NVDA dialog.

	:param portableDirectory: The directory as entered by the user.
		It may include system variables, such as %temp%.
	:return: The expanded directory, as an absolute path.
	:raises DisplayableError: If the directory is empty or is not an absolute path.
	"""
	if not portableDirectory:
		raise DisplayableError(
			# Translators: The message displayed when the user has not specified a destination directory
			# in the Create Portable NVDA dialog.
			_("Please specify a directory in which to create the portable copy."),
		)
	expandedPortableDirectory = os.path.expandvars(portableDirectory)
	if not os.path.isabs(expandedPortableDirectory):
		drive, root, _tail = os.path.splitroot(expandedPortableDirectory)
		if drive and not root:
			# A drive letter with no backslash after it, such as "D:" or "D:folder",
			# refers to the current directory on that drive, not to its root.
			message = _(
				# Translators: The message displayed when the user has specified a destination directory
				# in the Create Portable NVDA dialog that has a drive letter with no backslash after it,
				# such as "D:" or "D:folder".
				# {drive} is the drive letter and colon the user typed, such as "D:".
				# {path} is the destination directory the user specified.
				"Please specify the absolute path where the portable copy should be created. "
				"The drive letter must be followed by a backslash: "
				"use {drive}\\ for the root of the drive, or {drive}\\folder for a folder on it.\n"
				"Current path: {path}. ",
			).format(drive=drive, path=expandedPortableDirectory)
		else:
			message = _(
				# Translators: The message displayed when the user has not specified an absolute destination directory
				# in the Create Portable NVDA dialog.
				"Please specify the absolute path where the portable copy should be created. "
				"It must start with a drive letter (e.g. C:\\). "
				"It may include system variables (e.g. %temp%, %homepath%) as placeholders for parts of the path.\n"
				"Current path: {path}. ",
			).format(path=expandedPortableDirectory)
		raise DisplayableError(message)
	# isabs determines if the path is absolute, with or without a drive letter. abspath adds any missing initial
	# components to that path to make it absolute from other contexts, by adding a drive letter/share path if
	# needed. The OS's idea of the current drive is used, as in os.getcwd(). (#14681)
	return os.path.abspath(expandedPortableDirectory)


class PortableCreaterDialog(
	gui.contextHelp.ContextHelpMixin,
	wx.Dialog,  # wxPython does not seem to call base class initializer, put last in MRO
):
	helpId = "CreatePortableCopy"

	def __init__(self, parent):
		# Translators: The title of the Create Portable NVDA dialog.
		super().__init__(parent, title=_("Create Portable NVDA"))
		mainSizer = self.mainSizer = wx.BoxSizer(wx.VERTICAL)
		sHelper = guiHelper.BoxSizerHelper(self, orientation=wx.VERTICAL)

		dialogCaption = _(
			# Translators: An informational message displayed in the Create Portable NVDA dialog.
			"To create a portable copy of NVDA, please select the path and other options and then press Continue",
		)
		sHelper.addItem(wx.StaticText(self, label=dialogCaption))

		# Translators: The label of a grouping containing controls to select the destination directory
		# in the Create Portable NVDA dialog.
		directoryGroupText = _("Portable directory:")
		groupSizer = wx.StaticBoxSizer(wx.VERTICAL, self, label=directoryGroupText)
		groupHelper = sHelper.addItem(guiHelper.BoxSizerHelper(self, sizer=groupSizer))
		groupBox = groupSizer.GetStaticBox()
		# Translators: The label of a button to browse for a directory.
		browseText = _("Browse...")
		# Translators: The title of the dialog presented when browsing for the
		# destination directory when creating a portable copy of NVDA.
		dirDialogTitle = _("Select portable directory")
		directoryPathHelper = guiHelper.PathSelectionHelper(groupBox, browseText, dirDialogTitle)
		directoryEntryControl = groupHelper.addItem(directoryPathHelper)
		self.portableDirectoryEdit = directoryEntryControl.pathControl
		if globalVars.appArgs.portablePath:
			self.portableDirectoryEdit.Value = globalVars.appArgs.portablePath

		# Translators: The label of a checkbox option in the Create Portable NVDA dialog.
		newFolderText = _("Create a &new folder for the portable copy")
		self.newFolderCheckBox = sHelper.addItem(wx.CheckBox(self, label=newFolderText))
		self.newFolderCheckBox.Value = True

		# Translators: The label of a checkbox option in the Create Portable NVDA dialog.
		copyConfText = _("Copy current &user configuration")
		self.copyUserConfigCheckbox = sHelper.addItem(wx.CheckBox(self, label=copyConfText))
		self.copyUserConfigCheckbox.Value = False
		if globalVars.appArgs.launcher:
			self.copyUserConfigCheckbox.Disable()
		# Translators: The label of a checkbox option in the Create Portable NVDA dialog.
		startAfterCreateText = _("&Start the new portable copy after creation")
		self.startAfterCreateCheckbox = sHelper.addItem(wx.CheckBox(self, label=startAfterCreateText))
		self.startAfterCreateCheckbox.Value = False
		self.startAfterCreateCheckbox.Enable(not isRunningElevated())

		bHelper = sHelper.addDialogDismissButtons(guiHelper.ButtonHelper(wx.HORIZONTAL), separated=True)

		continueButton = bHelper.addButton(self, label=_("&Continue"), id=wx.ID_OK)
		continueButton.SetDefault()
		continueButton.Bind(wx.EVT_BUTTON, self.onCreatePortable)

		bHelper.addButton(self, id=wx.ID_CANCEL)
		# If we bind this using button.Bind, it fails to trigger when the dialog is closed.
		self.Bind(wx.EVT_BUTTON, self.onCancel, id=wx.ID_CANCEL)

		mainSizer.Add(sHelper.sizer, border=guiHelper.BORDER_FOR_DIALOGS, flag=wx.ALL)
		self.Sizer = mainSizer
		mainSizer.Fit(self)
		self.CentreOnScreen()

	def onCreatePortable(self, evt):
		try:
			expandedPortableDirectory = _validatePortableDirectory(self.portableDirectoryEdit.Value)
		except DisplayableError as e:
			e.displayError(self)
			return
		if self.newFolderCheckBox.Value:
			expandedPortableDirectory = _getUniqueNewPortableDirectory(expandedPortableDirectory)

		# Warn here so that users can update the directory
		if not _warnAndConfirmForNonEmptyDirectory(expandedPortableDirectory):
			return

		self.Hide()
		doCreatePortable(
			expandedPortableDirectory,
			copyUserConfig=self.copyUserConfigCheckbox.Value,
			silent=False,
			startAfterCreate=self.startAfterCreateCheckbox.Value,
			warnForNonEmptyDirectory=False,
		)
		self.Destroy()

	def onCancel(self, evt):
		self.Destroy()


def doCreatePortable(
	portableDirectory: str,
	copyUserConfig: bool = False,
	silent: bool = False,
	startAfterCreate: bool = False,
	warnForNonEmptyDirectory: bool = True,
) -> None:
	"""
	Create a portable copy of NVDA.
	:param portableDirectory: The directory in which to create the portable copy.
	:param copyUserConfig: Whether to copy the current user configuration.
	:param silent: Whether to suppress messages.
	:param startAfterCreate: Whether to start the new portable copy after creation. Ignored if running elevated.
	:param warnForNonEmptyDirectory: Whether to warn if the destination directory is not empty.
	"""
	if warnForNonEmptyDirectory and not _warnAndConfirmForNonEmptyDirectory(portableDirectory):
		# Translators: The message displayed when the user cancels the creation of a portable copy of NVDA.
		ui.message(_("Portable copy creation cancelled."))
		return
	d = gui.IndeterminateProgressDialog(
		gui.mainFrame,
		# Translators: The title of the dialog presented while a portable copy of NVDA is being created.
		_("Creating Portable Copy"),
		# Translators: The message displayed while a portable copy of NVDA is being created.
		_("Please wait while a portable copy of NVDA is created."),
	)
	try:
		systemUtils.ExecAndPump(installer.createPortableCopy, portableDirectory, copyUserConfig)
	except Exception as e:
		log.error("Failed to create portable copy", exc_info=True)  # noqa: G201
		d.done()
		if isinstance(e, installer.RetriableFailure):
			# Translators: a message dialog asking to retry or cancel when NVDA portable copy creation fails
			message = _("NVDA is unable to remove or overwrite a file.")
			# Translators: the title of a retry cancel dialog when NVDA portable copy creation  fails
			title = _("File in Use")
			if winUser.MessageBox(None, message, title, winUser.MB_RETRYCANCEL) == winUser.IDRETRY:
				return doCreatePortable(portableDirectory, copyUserConfig, silent, startAfterCreate)
		gui.messageBox(
			# Translators: The message displayed when an error occurs while creating a portable copy of NVDA.
			# {error} will be replaced with the specific error message.
			_("Failed to create portable copy: {error}.").format(error=e),
			# Translators: Title of an error dialog shown when an error occurs while creating a portable copy of NVDA.
			_("Error"),
			wx.OK | wx.ICON_ERROR,
		)
		return
	d.done()
	if not silent:
		gui.messageBox(
			# Translators: The message displayed when a portable copy of NVDA has been successfully created.
			# {dir} will be replaced with the destination directory.
			_("Successfully created a portable copy of NVDA at {dir}").format(dir=portableDirectory),
			# Translators: Title of a dialog shown when a portable copy of NVDA is created.
			_("Success"),
		)
	startAfterCreate = startAfterCreate and not isRunningElevated()
	if silent or startAfterCreate:
		newNVDA = None
		if startAfterCreate:
			newNVDA = core.NewNVDAInstance(
				filePath=os.path.join(portableDirectory, "nvda.exe"),
				parameters=None,
			)
		if not core.triggerNVDAExit(newNVDA):
			log.error("NVDA already in process of exiting, this indicates a logic error.")
