# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2006-2026 NV Access Limited, Peter Vágner, Aleksey Sadovoy, Rui Batista, Joseph Lee,
# Leonard de Ruijter, Derek Riemer, Babbage B.V., Davy Kager, Ethan Holliger, Łukasz Golonka, Accessolutions,
# Julien Cochuyt, Jakub Lukowicz, Bill Dengler, Cyrille Bougot, Rob Meredith, Luke Davis,
# Burman's Computer and Education Ltd, Cary-rowen, Carter Temm.
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

import itertools  # noqa: I001
import enum
from typing import (
	TYPE_CHECKING,
)
from comtypes import COMError  # pyright: ignore[reportPrivateImportUsage]
from annotation import (
	_AnnotationNavigation,
	_AnnotationNavigationNode,
)

import audioDucking
import touchHandler
import keyboardHandler
import mouseHandler
import eventHandler
import review
import _magnifier
import _magnifier.commands
from _magnifier.utils.types import MagnifierTrackingType
import controlTypes
import api
import textInfos
import speech
from speech import (
	sayAll,
	shortcutKeys,
)
from speech.speech import CHUNK_SEPARATOR
from NVDAObjects import NVDAObject, NVDAObjectTextInfo
import globalVars
from logHandler import log, Logger
import gui
import systemUtils
import wx
import config
from config.configFlags import (
	TetherTo,
	ShowMessages,
	BrailleMode,
	OutputMode,
	TypingEcho,
	ReportSpellingErrors,
)
from config.featureFlag import FeatureFlag
from config.featureFlagEnums import BoolFlag
import winUser
import appModuleHandler
import winKernel
import treeInterceptorHandler
import browseMode
import languageHandler
from scriptHandler import script, getLastScriptRepeatCount
import ui
import braille
import braille.constants
import braille.display.gesture
import braille.regions.focus
import braille.input
import inputCore
import characterProcessing
from baseObject import ScriptableObject
import core
from winAPI._powerTracking import reportCurrentBatteryStatus
import winVersion
from base64 import b16encode
from utils.security import objectBelowLockScreenAndWindowsIsLocked
import audio
import synthDriverHandler
from utils.displayString import DisplayStringEnum
import _remoteClient

if TYPE_CHECKING:
	import documentBase

#: Script category for text review commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_TEXTREVIEW = _("Text review")
#: Script category for Object navigation commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_OBJECTNAVIGATION = _("Object navigation")
#: Script category for system caret commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_SYSTEMCARET = _("System caret")
#: Script category for mouse commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_MOUSE = _("Mouse")
#: Script category for speech commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_SPEECH = _("Speech")
#: Script category for configuration dialogs commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_CONFIG = _("Configuration")
#: Script category for configuration profile activation and management commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_CONFIG_PROFILES = _("Configuration profiles")
#: Script category for Braille commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_BRAILLE = _("Braille")
#: Script category for Vision commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_VISION = _("Vision")
#: Script category for Magnifier commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_MAGNIFIER = _("Magnifier")
#: Script category for tools commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_TOOLS = pgettext("script category", "Tools")
#: Script category for touch commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_TOUCH = _("Touch screen")
#: Script category for focus commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_FOCUS = _("System focus")
#: Script category for system status commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_SYSTEM = _("System status")
#: Script category for input commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_INPUT = _("Input")
#: Script category for document formatting commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_DOCUMENTFORMATTING = _("Document formatting")
#: Script category for audio streaming commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_AUDIO = _("Audio")
#: Script category for Remote Access commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_REMOTE = pgettext("remote", "Remote Access")
# Translators: The name of the category of math navigation commands in the Input Gestures dialog.
SCRCAT_MATH_NAV = _("Math navigation")

# Translators: Reported when there are no settings to configure in synth settings ring
# (example: when there is no setting for language).
NO_SETTINGS_MSG = _("No settings")
# Translators: Reported when there is no selection
NO_SELECTION_MESSAGE = _("No selection")


def toggleBooleanValue(
	configSection: str,
	configKey: str,
	enabledMsg: str,
	disabledMsg: str,
) -> None:
	"""
	Toggles a boolean value in the configuration and returns the appropriate message.

	:param configSection: The configuration section containing the boolean key.
	:param configKey: The configuration key associated with the boolean value.
	:param enabledMsg: The message for the enabled state.
	:param disabledMsg: The message for the disabled state.
	:return: None.
	"""
	currentValue = config.conf[configSection][configKey]
	newValue = not currentValue
	config.conf[configSection][configKey] = newValue

	msg = enabledMsg if newValue else disabledMsg
	ui.message(msg)


def toggleIntegerValue(
	configSection: str,
	configKey: str,
	enumClass: DisplayStringEnum,
	messageTemplate: str,
) -> None:
	"""
	Cycles through integer configuration values and displays the corresponding message.

	:param configSection: The configuration section containing the integer key.
	:param configKey: The configuration key associated with the integer value.
	:param enumClass: The enumeration class representing possible states.
	:param messageTemplate: The message template with a placeholder, `{mode}`, for the state.
	:return: None.
	"""
	currentValue = config.conf[configSection][configKey]
	numVals = len(enumClass)
	newValue = (currentValue + 1) % numVals
	config.conf[configSection][configKey] = newValue

	state = enumClass(newValue)
	msg = messageTemplate.format(mode=state.displayString)
	ui.message(msg)


class _LinePart(enum.Enum):
	"""A part of the line with respect to the position of the cursor (system caret or review) on that line."""

	#: The whole line.
	ALL = enum.auto()
	#: From the start of the line to the system caret or review cursor.
	START = enum.auto()
	#: From the system caret or review cursor to the end of the line.
	END = enum.auto()


class GlobalCommands(ScriptableObject):
	"""Commands that are available at all times, regardless of the current focus."""

	def __init__(self) -> None:
		super().__init__()
		self._reviewCopyStartMarker: textInfos.TextInfo | None = None
		self._reviewCopyStartMarkerObj: documentBase.TextContainerObject | None = None
		self._reviewSelectThenCopyRange: textInfos.TextInfo | None = None
		self._pendingBrailleAutoScroll: wx.CallLater | None = None
		#: Tracks whether touch selection mode is active.
		#: See :func:`touchHandler.touchSelection` and the scripts below.
		self._selectionMode: bool = False

	def _clearReviewCopyStartMarker(self) -> None:
		self._reviewCopyStartMarker = None
		self._reviewCopyStartMarkerObj = None
		self._reviewSelectThenCopyRange = None

	def _getReviewCopyStartMarker(self, pos: textInfos.TextInfo) -> textInfos.TextInfo | None:
		"""Return the review copy start marker if it is valid for ``pos``.

		The marker is only valid when ``pos`` uses the same TextInfo implementation
		and an equivalent text container. A comparison dry-run rejects stale native
		ranges that cannot be used together.
		"""
		startMarker = self._reviewCopyStartMarker
		if startMarker is None:
			return None
		startMarkerObj = self._reviewCopyStartMarkerObj
		if startMarkerObj is None:
			self._clearReviewCopyStartMarker()
			return None
		posObj = pos.obj
		if pos.__class__ is not startMarker.__class__ or posObj != startMarkerObj:
			return None
		try:
			pos.compareEndPoints(startMarker, "startToStart")
		except (COMError, LookupError, NotImplementedError, RuntimeError) as e:
			log.debug(f"Error comparing review position with marked text: {e}")
			return None
		return startMarker

	@script(
		description=_(
			# Translators: Describes the Cycle audio ducking mode command.
			"Cycles through audio ducking modes which determine when NVDA lowers the volume of other sounds",
		),
		category=SCRCAT_AUDIO,
		gesture="kb:NVDA+shift+d",
	)
	def script_cycleAudioDuckingMode(self, gesture):
		if not audioDucking.isAudioDuckingSupported() or audioDucking._isAudioDuckingSuspended():
			# Translators: a message when audio ducking is not supported on this machine
			ui.message(_("Audio ducking not supported"))
			return
		curMode = config.conf["audio"]["audioDuckingMode"]
		numModes = len(audioDucking.AudioDuckingMode)
		nextMode = (curMode + 1) % numModes
		audioDucking.setAudioDuckingMode(nextMode)
		config.conf["audio"]["audioDuckingMode"] = nextMode
		nextLabel = audioDucking.AudioDuckingMode(nextMode).displayString
		ui.message(nextLabel)

	@script(
		description=_(
			# Translators: Input help mode message for toggle input help command.
			"Turns input help on or off. "
			"When on, any input such as pressing a key on the keyboard "
			"will tell you what script is associated with that input, if any.",
		),
		category=SCRCAT_INPUT,
		gesture="kb:NVDA+1",
		speakOnDemand=True,
	)
	def script_toggleInputHelp(self, gesture):
		inputCore.manager.isInputHelpActive = not inputCore.manager.isInputHelpActive
		# Translators: This will be presented when the input help is toggled.
		stateOn = _("input help on. Press {gestureKeys} again to turn it off.").format(
			gestureKeys=gesture.displayName,
		)
		# Translators: This will be presented when the input help is toggled.
		stateOff = _("input help off")
		state = stateOn if inputCore.manager.isInputHelpActive else stateOff
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle sleep mode command.
		description=_("Toggles sleep mode on and off for the active application."),
		gestures=("kb(desktop):NVDA+shift+s", "kb(laptop):NVDA+shift+z"),
		allowInSleepMode=True,
	)
	def script_toggleCurrentAppSleepMode(self, gesture):
		curFocus = api.getFocusObject()
		curApp = curFocus.appModule
		if curApp.sleepMode:
			curApp.sleepMode = False
			# Translators: This is presented when sleep mode is deactivated, NVDA will continue working as expected.
			ui.message(_("Sleep mode off"))
			eventHandler.executeEvent("gainFocus", curFocus)
		else:
			eventHandler.executeEvent("loseFocus", curFocus)
			curApp.sleepMode = True
			# Translators: This is presented when sleep mode is activated, the focused application is self voicing, such as klango or openbook.
			ui.message(_("Sleep mode on"))

	@script(
		description=_(
			# Translators: Input help mode message for report current line command.
			"Reports the current line under the application cursor. "
			"Pressing this key twice will spell the current line. "
			"Pressing three times will spell the line using character descriptions.",
		),
		category=SCRCAT_SYSTEMCARET,
		gestures=("kb(desktop):NVDA+upArrow", "kb(laptop):NVDA+l"),
		speakOnDemand=True,
	)
	def script_reportCurrentLine(self, gesture: inputCore.InputGesture):
		self._readLineHelper(_LinePart.ALL)

	def _readLineHelper(self, part: _LinePart) -> None:
		if not isinstance(part, _LinePart):
			raise TypeError(f"'part' should be an instance of _LinePart; got {type(part).__name__}.")
		info = self._getTIAtCaret(fallbackToPOSITION_FIRST=(part is _LinePart.ALL), reportFailure=True)
		if info is None:
			return
		info.collapse()
		caretInfo = info.copy()
		info.expand(textInfos.UNIT_LINE)
		if part is _LinePart.END:
			info.start = caretInfo.start
		elif part is _LinePart.START:
			info.end = caretInfo.end
		scriptCount = getLastScriptRepeatCount()
		if scriptCount == 0:
			speech.speakTextInfo(info, unit=textInfos.UNIT_LINE, reason=controlTypes.OutputReason.CARET)
		else:
			speech.spellTextInfo(info, useCharacterDescriptions=scriptCount > 1)

	@script(
		description=_(
			# Translators: Input help mode message for read from the beginning of the line up to caret command.
			"Reads text from the beginning of the line up to the caret position. "
			"Pressing this key twice spells this text. "
			"Pressing three times spells this text using character descriptions.",
		),
		category=SCRCAT_SYSTEMCARET,
		speakOnDemand=True,
	)
	def script_readLineStartToCaret(self, gesture: inputCore.InputGesture):
		self._readLineHelper(_LinePart.START)

	@script(
		description=_(
			# Translators: Input help mode message for read from the caret to the end of the line command.
			"Reads text from the caret position to the end of the line. "
			"Pressing this key twice spells this text. "
			"Pressing three times spells this text using character descriptions.",
		),
		category=SCRCAT_SYSTEMCARET,
		speakOnDemand=True,
	)
	def script_readCaretToLineEnd(self, gesture: inputCore.InputGesture):
		self._readLineHelper(_LinePart.END)

	@script(
		# Translators: Input help mode message for left mouse click command.
		description=_("Clicks the left mouse button once at the current mouse position"),
		category=SCRCAT_MOUSE,
		gestures=("kb:numpadDivide", "kb(laptop):NVDA+["),
	)
	def script_leftMouseClick(self, gesture):
		# Translators: Reported when left mouse button is clicked.
		ui.message(_("Left click"))
		mouseHandler.executeMouseEvent(winUser.MOUSEEVENTF_LEFTDOWN, 0, 0)
		mouseHandler.executeMouseEvent(winUser.MOUSEEVENTF_LEFTUP, 0, 0)

	@script(
		# Translators: Input help mode message for right mouse click command.
		description=_("Clicks the right mouse button once at the current mouse position"),
		category=SCRCAT_MOUSE,
		gestures=("kb:numpadMultiply", "kb(laptop):NVDA+]"),
	)
	def script_rightMouseClick(self, gesture):
		# Translators: Reported when right mouse button is clicked.
		ui.message(_("Right click"))
		mouseHandler.executeMouseEvent(winUser.MOUSEEVENTF_RIGHTDOWN, 0, 0)
		mouseHandler.executeMouseEvent(winUser.MOUSEEVENTF_RIGHTUP, 0, 0)

	@script(
		# Translators: Input help mode message for left mouse lock/unlock toggle command.
		description=_("Locks or unlocks the left mouse button"),
		category=SCRCAT_MOUSE,
		gestures=("kb:shift+numpadDivide", "kb(laptop):NVDA+control+["),
	)
	def script_toggleLeftMouseButton(self, gesture):
		if mouseHandler.isLeftMouseButtonLocked():
			mouseHandler.unlockLeftMouseButton()
		else:
			mouseHandler.lockLeftMouseButton()

	@script(
		# Translators: Input help mode message for right mouse lock/unlock command.
		description=_("Locks or unlocks the right mouse button"),
		category=SCRCAT_MOUSE,
		gestures=("kb:shift+numpadMultiply", "kb(laptop):NVDA+control+]"),
	)
	def script_toggleRightMouseButton(self, gesture):
		if mouseHandler.isRightMouseButtonLocked():
			mouseHandler.unlockRightMouseButton()
		else:
			mouseHandler.lockRightMouseButton()

	@script(
		description=_(
			# Translators: Input help mode message for scroll up at the mouse position command.
			"Scroll up at the mouse position",
		),
		category=SCRCAT_MOUSE,
	)
	def script_mouseScrollUp(self, gesture: inputCore.InputGesture) -> None:
		mouseHandler.scrollMouseWheel(winUser.WHEEL_DELTA, isVertical=True)

	@script(
		description=_(
			# Translators: Input help mode message for scroll down at the mouse position command.
			"Scroll down at the mouse position",
		),
		category=SCRCAT_MOUSE,
	)
	def script_mouseScrollDown(self, gesture: inputCore.InputGesture) -> None:
		mouseHandler.scrollMouseWheel(-winUser.WHEEL_DELTA, isVertical=True)

	@script(
		description=_(
			# Translators: Input help mode message for scroll left at the mouse position command.
			"Scroll left at the mouse position",
		),
		category=SCRCAT_MOUSE,
	)
	def script_mouseScrollLeft(self, gesture: inputCore.InputGesture) -> None:
		mouseHandler.scrollMouseWheel(-winUser.WHEEL_DELTA, isVertical=False)

	@script(
		description=_(
			# Translators: Input help mode message for scroll right at the mouse position command.
			"Scroll right at the mouse position",
		),
		category=SCRCAT_MOUSE,
	)
	def script_mouseScrollRight(self, gesture: inputCore.InputGesture) -> None:
		mouseHandler.scrollMouseWheel(winUser.WHEEL_DELTA, isVertical=False)

	@script(
		description=_(
			# Translators: Input help mode message for report current selection command.
			"Announces the current selection in edit controls and documents. "
			"Pressing twice spells this information. "
			"Pressing three times spells it using character descriptions. "
			"Pressing four times shows it in a browsable message. ",
		),
		category=SCRCAT_SYSTEMCARET,
		gestures=("kb(desktop):NVDA+shift+upArrow", "kb(laptop):NVDA+shift+s"),
		speakOnDemand=True,
	)
	def script_reportCurrentSelection(self, gesture):
		obj = api.getFocusObject()
		treeInterceptor = obj.treeInterceptor
		if (
			isinstance(treeInterceptor, treeInterceptorHandler.DocumentTreeInterceptor)
			and not treeInterceptor.passThrough
		):
			obj = treeInterceptor
		try:
			info = obj.makeTextInfo(textInfos.POSITION_SELECTION)
		except RuntimeError, NotImplementedError:
			info = None
		if not info or info.isCollapsed:
			# Translators: The message reported when there is no selection
			ui.message(_("No selection"))
		else:
			scriptCount = getLastScriptRepeatCount()
			# Translators: The message reported after selected text
			selectMessage = speech.speech._getSelectionMessageSpeech(_("%s selected"), info.text)[0]
			if scriptCount == 0:
				speech.speakTextSelected(info.text)
				braille.handler.message(selectMessage)
			elif scriptCount == 3:
				ui.browseableMessage(info.text, copyButton=True, closeButton=True)
				return

			elif speech.speech._isSelectionShortEnoughToSpeak(info.text):
				speech.speakSpelling(info.text, useCharacterDescriptions=scriptCount > 1)
			else:
				speech.speakTextSelected(info.text)
				braille.handler.message(selectMessage)

	@staticmethod
	def _getSelection() -> textInfos.TextInfo | None:
		"""Gets the current selection, if any.
		:return: The TextInfo corresponding to the current selection, or None if no selection is available.
		"""
		obj = api.getFocusObject()
		treeInterceptor = obj.treeInterceptor
		if (
			isinstance(treeInterceptor, treeInterceptorHandler.DocumentTreeInterceptor)
			and not treeInterceptor.passThrough
		):
			obj = treeInterceptor
		try:
			info = obj.makeTextInfo(textInfos.POSITION_SELECTION)
			return info.copy()
		except RuntimeError, NotImplementedError:
			return None

	@script(
		description=_(
			# Translators: Input help mode message for report date and time command.
			"If pressed once, reports the current time. If pressed twice, reports the current date",
		),
		category=SCRCAT_SYSTEM,
		gesture="kb:NVDA+f12",
		speakOnDemand=True,
	)
	def script_dateTime(self, gesture):
		if getLastScriptRepeatCount() == 0:
			if systemUtils._isSystemClockSecondsVisible():
				text = winKernel.GetTimeFormatEx(winKernel.LOCALE_NAME_USER_DEFAULT, None, None, None)
			else:
				text = winKernel.GetTimeFormatEx(
					winKernel.LOCALE_NAME_USER_DEFAULT,
					winKernel.TIME_NOSECONDS,
					None,
					None,
				)
		else:
			text = winKernel.GetDateFormatEx(
				winKernel.LOCALE_NAME_USER_DEFAULT,
				winKernel.DATE_LONGDATE,
				None,
				None,
			)
		ui.message(text)

	@script(
		# Translators: Input help mode message for set the first value in the synth ring setting.
		description=_("Set the first value of the current setting in the synth settings ring"),
		category=SCRCAT_SPEECH,
	)
	def script_firstValueSynthRing(self, gesture: inputCore.InputGesture):
		settingName = globalVars.settingsRing.currentSettingName
		if not settingName:
			ui.message(NO_SETTINGS_MSG)
			return
		settingValue = globalVars.settingsRing.first()
		ui.message("%s %s" % (settingName, settingValue))  # noqa: UP031

	@script(
		# Translators: Input help mode message for set the last value in the synth ring settings.
		description=_("Set the last value of the current setting in the synth settings ring"),
		category=SCRCAT_SPEECH,
	)
	def script_lastValueSynthRing(self, gesture: inputCore.InputGesture):
		settingName = globalVars.settingsRing.currentSettingName
		if not settingName:
			ui.message(NO_SETTINGS_MSG)
			return
		settingValue = globalVars.settingsRing.last()
		ui.message("%s %s" % (settingName, settingValue))  # noqa: UP031

	@script(
		# Translators: Input help mode message for increase synth setting value command.
		description=_("Increases the currently active setting in the synth settings ring"),
		category=SCRCAT_SPEECH,
		gestures=("kb(desktop):NVDA+control+upArrow", "kb(laptop):NVDA+shift+control+upArrow"),
	)
	def script_increaseSynthSetting(self, gesture):
		settingName = globalVars.settingsRing.currentSettingName
		if not settingName:
			ui.message(NO_SETTINGS_MSG)
			return
		settingValue = globalVars.settingsRing.increase()
		ui.message("%s %s" % (settingName, settingValue))  # noqa: UP031

	@script(
		# Translators: Input help mode message for increasing synth setting value command in larger steps.
		description=_("Increases the currently active setting in the synth settings ring in a larger step"),
		category=SCRCAT_SPEECH,
		gestures=("kb(desktop):NVDA+control+pageUp", "kb(laptop):NVDA+shift+control+pageUp"),
	)
	def script_increaseLargeSynthSetting(self, gesture: inputCore.InputGesture):
		settingName = globalVars.settingsRing.currentSettingName
		if not settingName:
			ui.message(NO_SETTINGS_MSG)
			return
		settingValue = globalVars.settingsRing.increaseLarge()
		ui.message("%s %s" % (settingName, settingValue))  # noqa: UP031

	@script(
		# Translators: Input help mode message for decrease synth setting value command.
		description=_("Decreases the currently active setting in the synth settings ring"),
		category=SCRCAT_SPEECH,
		gestures=("kb(desktop):NVDA+control+downArrow", "kb(laptop):NVDA+control+shift+downArrow"),
	)
	def script_decreaseSynthSetting(self, gesture):
		settingName = globalVars.settingsRing.currentSettingName
		if not settingName:
			ui.message(NO_SETTINGS_MSG)
			return
		settingValue = globalVars.settingsRing.decrease()
		ui.message("%s %s" % (settingName, settingValue))  # noqa: UP031

	@script(
		# Translators: Input help mode message for decreasing synth setting value command in larger steps.
		description=_("Decreases the currently active setting in the synth settings ring in a larger step"),
		category=SCRCAT_SPEECH,
		gestures=("kb(desktop):NVDA+control+pageDown", "kb(laptop):NVDA+control+shift+pageDown"),
	)
	def script_decreaseLargeSynthSetting(self, gesture: inputCore.InputGesture):
		settingName = globalVars.settingsRing.currentSettingName
		if not settingName:
			ui.message(NO_SETTINGS_MSG)
			return
		settingValue = globalVars.settingsRing.decreaseLarge()
		ui.message("%s %s" % (settingName, settingValue))  # noqa: UP031

	@script(
		# Translators: Input help mode message for next synth setting command.
		description=_("Moves to the next available setting in the synth settings ring"),
		category=SCRCAT_SPEECH,
		gestures=("kb(desktop):NVDA+control+rightArrow", "kb(laptop):NVDA+shift+control+rightArrow"),
	)
	def script_nextSynthSetting(self, gesture):
		nextSettingName = globalVars.settingsRing.next()
		if not nextSettingName:
			ui.message(NO_SETTINGS_MSG)
			return
		nextSettingValue = globalVars.settingsRing.currentSettingValue
		ui.message("%s %s" % (nextSettingName, nextSettingValue))  # noqa: UP031

	@script(
		# Translators: Input help mode message for previous synth setting command.
		description=_("Moves to the previous available setting in the synth settings ring"),
		category=SCRCAT_SPEECH,
		gestures=("kb(desktop):NVDA+control+leftArrow", "kb(laptop):NVDA+shift+control+leftArrow"),
	)
	def script_previousSynthSetting(self, gesture):
		previousSettingName = globalVars.settingsRing.previous()
		if not previousSettingName:
			ui.message(NO_SETTINGS_MSG)
			return
		previousSettingValue = globalVars.settingsRing.currentSettingValue
		ui.message("%s %s" % (previousSettingName, previousSettingValue))  # noqa: UP031

	@script(
		# Translators: Input help mode message for toggling keyboard layout.
		description=_("Toggles between desktop and laptop keyboard layout"),
		category=SCRCAT_INPUT,
	)
	def script_toggleKeyboardLayout(self, gesture: inputCore.InputGesture) -> None:
		val = config.conf["keyboard"]["keyboardLayout"]
		if val == "desktop":
			newVal = "laptop"
		else:
			newVal = "desktop"
		config.conf["keyboard"]["keyboardLayout"] = newVal
		ui.message(
			# Translators: Reported when the user toggles keyboard layout.
			# {layout} will be replaced with the new keyboard layout, i.e. desktop or laptop
			_("{layout} layout").format(layout=keyboardHandler.KeyboardInputGesture.LAYOUTS[newVal]),
		)

	@script(
		# Translators: Input help mode message for cycling the reporting of typed characters.
		description=_("Cycles through options for when to speak typed characters."),
		category=SCRCAT_SPEECH,
		gesture="kb:NVDA+2",
	)
	def script_toggleSpeakTypedCharacters(self, gesture: inputCore.InputGesture) -> None:
		toggleIntegerValue(
			configSection="keyboard",
			configKey="speakTypedCharacters",
			enumClass=TypingEcho,
			# Translators: Reported when the user cycles through speak typed characters modes.
			# {mode} will be replaced with the mode; e.g. Off, On, Only in edit controls.
			messageTemplate=_("Speak typed characters {mode}"),
		)

	@script(
		# Translators: Input help mode message for cycling the reporting of typed words.
		description=_("Cycles through options for when to speak typed words."),
		category=SCRCAT_SPEECH,
		gesture="kb:NVDA+3",
	)
	def script_toggleSpeakTypedWords(self, gesture: inputCore.InputGesture) -> None:
		toggleIntegerValue(
			configSection="keyboard",
			configKey="speakTypedWords",
			enumClass=TypingEcho,
			# Translators: Reported when the user cycles through speak typed words modes.
			# {mode} will be replaced with the mode; e.g. Off, On, Only in edit controls.
			messageTemplate=_("Speak typed words {mode}"),
		)

	@script(
		# Translators: Input help mode message for toggle speak command keys command.
		description=_("Toggles on and off the speaking of command keys"),
		category=SCRCAT_SPEECH,
		gesture="kb:NVDA+4",
	)
	def script_toggleSpeakCommandKeys(self, gesture):
		if config.conf["keyboard"]["speakCommandKeys"]:
			# Translators: The message announced when toggling the speak typed command keyboard setting.
			state = _("speak command keys off")
			config.conf["keyboard"]["speakCommandKeys"] = False
		else:
			# Translators: The message announced when toggling the speak typed command keyboard setting.
			state = _("speak command keys on")
			config.conf["keyboard"]["speakCommandKeys"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report font name command.
		description=_("Toggles on and off the reporting of font changes"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportFontName(self, gesture):
		if config.conf["documentFormatting"]["reportFontName"]:
			# Translators: The message announced when toggling the report font name document formatting setting.
			state = _("report font name off")
			config.conf["documentFormatting"]["reportFontName"] = False
		else:
			# Translators: The message announced when toggling the report font name document formatting setting.
			state = _("report font name on")
			config.conf["documentFormatting"]["reportFontName"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report font size command.
		description=_("Toggles on and off the reporting of font size changes"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportFontSize(self, gesture):
		if config.conf["documentFormatting"]["reportFontSize"]:
			# Translators: The message announced when toggling the report font size document formatting setting.
			state = _("report font size off")
			config.conf["documentFormatting"]["reportFontSize"] = False
		else:
			# Translators: The message announced when toggling the report font size document formatting setting.
			state = _("report font size on")
			config.conf["documentFormatting"]["reportFontSize"] = True
		ui.message(state)

	@script(
		description=_(
			# Translators: Input help mode message for toggle report font attributes command.
			"Cycles font attribute reporting between speech, braille, speech and braille, and off.",
		),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportFontAttributes(self, gesture: inputCore.InputGesture):
		currentValue = config.conf["documentFormatting"]["fontAttributeReporting"]
		nextValue = OutputMode((currentValue + 1) % len(OutputMode.__members__))
		match nextValue:
			case OutputMode.OFF:
				# Translators: A state in which font attributes are not reported.
				status = _("Do not report font attributes")
			case OutputMode.SPEECH:
				# Translators: A state in which font attributes are only spoken.
				status = _("Speak font attributes")
			case OutputMode.BRAILLE:
				# Translators: A state in which font attributes are only brailled.
				status = _("Braille font attributes")
			case OutputMode.SPEECH_AND_BRAILLE:
				# Translators: A state in which font attributes are both spoken and brailled.
				status = _("Speak and braille font attributes")
			case _:
				pass
		config.conf["documentFormatting"]["fontAttributeReporting"] = nextValue
		ui.message(status)

	@script(
		# Translators: Input help mode message for toggle superscripts and subscripts command.
		description=_("Toggles on and off the reporting of superscripts and subscripts"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportSuperscriptsAndSubscripts(self, gesture):
		shouldReport: bool = not config.conf["documentFormatting"]["reportSuperscriptsAndSubscripts"]
		config.conf["documentFormatting"]["reportSuperscriptsAndSubscripts"] = shouldReport
		if shouldReport:
			# Translators: The message announced when toggling the report superscripts and subscripts
			# document formatting setting.
			state = _("report superscripts and subscripts on")
		else:
			# Translators: The message announced when toggling the report superscripts and subscripts
			# document formatting setting.
			state = _("report superscripts and subscripts off")
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report revisions command.
		description=_("Toggles on and off the reporting of revisions"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportRevisions(self, gesture):
		if config.conf["documentFormatting"]["reportRevisions"]:
			# Translators: The message announced when toggling the report revisions document formatting setting.
			state = _("report revisions off")
			config.conf["documentFormatting"]["reportRevisions"] = False
		else:
			# Translators: The message announced when toggling the report revisions document formatting setting.
			state = _("report revisions on")
			config.conf["documentFormatting"]["reportRevisions"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report emphasis command.
		description=_("Toggles on and off the reporting of emphasis"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportEmphasis(self, gesture):
		if config.conf["documentFormatting"]["reportEmphasis"]:
			# Translators: The message announced when toggling the report emphasis document formatting setting.
			state = _("report emphasis off")
			config.conf["documentFormatting"]["reportEmphasis"] = False
		else:
			# Translators: The message announced when toggling the report emphasis document formatting setting.
			state = _("report emphasis on")
			config.conf["documentFormatting"]["reportEmphasis"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report marked (highlighted) content command.
		description=_("Toggles on and off the reporting of highlighted text"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportHighlightedText(self, gesture):
		shouldReport: bool = not config.conf["documentFormatting"]["reportHighlight"]
		config.conf["documentFormatting"]["reportHighlight"] = shouldReport
		if shouldReport:
			# Translators: The message announced when toggling the report marked document formatting setting.
			state = _("report highlighted on")
		else:
			# Translators: The message announced when toggling the report marked document formatting setting.
			state = _("report highlighted off")
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report colors command.
		description=_("Toggles on and off the reporting of colors"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportColor(self, gesture):
		if config.conf["documentFormatting"]["reportColor"]:
			# Translators: The message announced when toggling the report colors document formatting setting.
			state = _("report colors off")
			config.conf["documentFormatting"]["reportColor"] = False
		else:
			# Translators: The message announced when toggling the report colors document formatting setting.
			state = _("report colors on")
			config.conf["documentFormatting"]["reportColor"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report alignment command.
		description=_("Toggles on and off the reporting of text alignment"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportAlignment(self, gesture):
		if config.conf["documentFormatting"]["reportAlignment"]:
			# Translators: The message announced when toggling the report alignment document formatting setting.
			state = _("report alignment off")
			config.conf["documentFormatting"]["reportAlignment"] = False
		else:
			# Translators: The message announced when toggling the report alignment document formatting setting.
			state = _("report alignment on")
			config.conf["documentFormatting"]["reportAlignment"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report style command.
		description=_("Toggles on and off the reporting of style changes"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportStyle(self, gesture):
		if config.conf["documentFormatting"]["reportStyle"]:
			# Translators: The message announced when toggling the report style document formatting setting.
			state = _("report style off")
			config.conf["documentFormatting"]["reportStyle"] = False
		else:
			# Translators: The message announced when toggling the report style document formatting setting.
			state = _("report style on")
			config.conf["documentFormatting"]["reportStyle"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report spelling errors command.
		description=_("Cycles through options for how to report spelling or grammar errors"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportSpellingErrors(self, gesture: inputCore.InputGesture):
		currentValue = config.conf["documentFormatting"]["reportSpellingErrors2"]
		newValue = ((currentValue + 1) % ReportSpellingErrors.BRAILLE) | (
			currentValue & ReportSpellingErrors.BRAILLE
		)
		config.conf["documentFormatting"]["reportSpellingErrors2"] = newValue
		ui.message(
			# Translators: Reported when the user cycles through the choices to report spelling or grammar errors.
			# {mode} will be replaced with the mode; e.g. Off, Speech, Sound, Speech and sound.
			_("Report errors {mode}").format(
				mode=ReportSpellingErrors(newValue & ~ReportSpellingErrors.BRAILLE).displayString,
			),
		)

	@script(
		# Translators: Input help mode message for command to toggle report spelling or grammar errors in braille.
		description=_("Toggles reporting spelling or grammar errors in braille"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportSpellingErrorsInBraille(self, gesture: inputCore.InputGesture):
		formatConfig = config.conf["documentFormatting"]["reportSpellingErrors2"]
		config.conf["documentFormatting"]["reportSpellingErrors2"] = (
			formatConfig ^ ReportSpellingErrors.BRAILLE
		)
		if config.conf["documentFormatting"]["reportSpellingErrors2"] & ReportSpellingErrors.BRAILLE:
			# Translators: Message presented when turning on reporting spelling or grammar errors in braille.
			ui.message(_("Report errors in braille on"))
		else:
			# Translators: Message presented when turning off reporting spelling errors or grammar in braille.
			ui.message(_("Report errors in braille off"))

	@script(
		# Translators: Input help mode message for command to toggle braille automatic scroll.
		description=_("Toggles braille automatic scroll"),
		category=SCRCAT_BRAILLE,
		gesture="kb:NVDA+alt+k",
	)
	def script_toggleBrailleAutoScroll(self, gesture: inputCore.InputGesture):
		shouldEnableAutoScroll = braille.handler._autoScrollCallLater is None and (
			self._pendingBrailleAutoScroll is None or not self._pendingBrailleAutoScroll.IsRunning()
		)
		timeout = 0
		if shouldEnableAutoScroll:
			# Translators: Message reported when automatic scrolling has been enabled in braille.
			ui.message(_("Automatic scrolling enabled"))
			if not (
				config.conf["braille"]["showMessages"] == ShowMessages.DISABLED
				or config.conf["braille"]["mode"] == BrailleMode.SPEECH_OUTPUT.value
			):
				timeout = config.conf["braille"]["messageTimeout"] * 1000
		else:
			# Translators: Message reported when automatic scrolling has been disabled in braille.
			ui.message(_("Automatic scrolling disabled"))
			self._pendingBrailleAutoScroll.Stop()
		self._pendingBrailleAutoScroll = core.callLater(
			timeout,
			braille.handler.autoScroll,
			shouldEnableAutoScroll,
		)

	@script(
		# Translators: Input help mode message for command to increase the rate for braille automatic scroll.
		description=_("Increases the rate for braille automatic scroll"),
		category=SCRCAT_BRAILLE,
		gesture="kb:NVDA+alt+l",
	)
	def script_increaseBrailleAutoScrollRate(self, gesture: inputCore.InputGesture):
		config.conf.clampedIncrementAndUpdateConfig("braille", "autoScrollRate", step=0.5)
		percentage = config.conf.valueToPercentage("braille", "autoScrollRate")
		# Translators: Message shown when increasing the braille auto scroll rate.
		# {rate} will be replaced with the rate as a whole number from 0 to 100.
		ui.message(_("Scroll rate {rate}").format(rate=percentage))

	@script(
		# Translators: Input help mode message for command to decrease the rate for braille automatic scroll.
		description=_("Decreases the rate for braille automatic scroll"),
		category=SCRCAT_BRAILLE,
		gesture="kb:NVDA+alt+j",
	)
	def script_decreaseBrailleAutoScrollRate(self, gesture: inputCore.InputGesture):
		config.conf.clampedIncrementAndUpdateConfig("braille", "autoScrollRate", step=-0.5)
		percentage = config.conf.valueToPercentage("braille", "autoScrollRate")
		# Translators: Message shown when decreasing the braille auto scroll rate.
		# {rate} will be replaced with the rate as a whole number from 0 to 100.
		ui.message(_("Scroll rate {rate}").format(rate=percentage))

	@script(
		# Translators: Input help mode message for toggle report pages command.
		description=_("Toggles on and off the reporting of pages"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportPage(self, gesture):
		if config.conf["documentFormatting"]["reportPage"]:
			# Translators: The message announced when toggling the report pages document formatting setting.
			state = _("report pages off")
			config.conf["documentFormatting"]["reportPage"] = False
		else:
			# Translators: The message announced when toggling the report pages document formatting setting.
			state = _("report pages on")
			config.conf["documentFormatting"]["reportPage"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report line numbers command.
		description=_("Toggles on and off the reporting of line numbers"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportLineNumber(self, gesture):
		if config.conf["documentFormatting"]["reportLineNumber"]:
			# Translators: The message announced when toggling the report line numbers document formatting setting.
			state = _("report line numbers off")
			config.conf["documentFormatting"]["reportLineNumber"] = False
		else:
			# Translators: The message announced when toggling the report line numbers document formatting setting.
			state = _("report line numbers on")
			config.conf["documentFormatting"]["reportLineNumber"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report line indentation command.
		description=_("Cycles through line indentation settings"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportLineIndentation(self, gesture: inputCore.InputGesture):
		ReportLineIndentation = config.configFlags.ReportLineIndentation
		numVals = len(ReportLineIndentation)
		state = ReportLineIndentation(
			(config.conf["documentFormatting"]["reportLineIndentation"] + 1) % numVals,
		)
		config.conf["documentFormatting"]["reportLineIndentation"] = state.value
		# Translators: A message reported when cycling through line indentation settings.
		# {mode} will be replaced with the mode; i.e. Off, Speech, Tones or Both Speech and Tones.
		ui.message(_("Report line indentation {mode}").format(mode=state.displayString))

	@script(
		# Translators: Input help mode message for toggle ignore blank lines for line indentation reporting command.
		description=_("Toggles on and off the ignoring of blank lines for line indentation reporting"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleignoreBlankLinesForReportLineIndentation(self, gesture: inputCore.InputGesture) -> None:
		ignore = config.conf["documentFormatting"]["ignoreBlankLinesForRLI"]
		config.conf["documentFormatting"]["ignoreBlankLinesForRLI"] = not ignore
		if ignore:
			# Translators: The message announced when toggling off the ignore blank lines for line indentation
			# reporting document formatting setting.
			ui.message(_("Ignore blank lines for line indentation reporting off"))
		else:
			# Translators: The message announced when toggling on the ignore blank lines for line indentation
			# reporting document formatting setting.
			ui.message(_("Ignore blank lines for line indentation reporting on"))

	@script(
		# Translators: Input help mode message for toggle report paragraph indentation command.
		description=_("Toggles on and off the reporting of paragraph indentation"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportParagraphIndentation(self, gesture):
		if config.conf["documentFormatting"]["reportParagraphIndentation"]:
			# Translators: The message announced when toggling the report paragraph indentation document formatting setting.
			state = _("report paragraph indentation off")
			config.conf["documentFormatting"]["reportParagraphIndentation"] = False
		else:
			# Translators: The message announced when toggling the report paragraph indentation document formatting setting.
			state = _("report paragraph indentation on")
			config.conf["documentFormatting"]["reportParagraphIndentation"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report line spacing command.
		description=_("Toggles on and off the reporting of line spacing"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportLineSpacing(self, gesture):
		if config.conf["documentFormatting"]["reportLineSpacing"]:
			# Translators: The message announced when toggling the report line spacing document formatting setting.
			state = _("report line spacing off")
			config.conf["documentFormatting"]["reportLineSpacing"] = False
		else:
			# Translators: The message announced when toggling the report line spacing document formatting setting.
			state = _("report line spacing on")
			config.conf["documentFormatting"]["reportLineSpacing"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report tables command.
		description=_("Toggles on and off the reporting of tables"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportTables(self, gesture):
		if config.conf["documentFormatting"]["reportTables"]:
			# Translators: The message announced when toggling the report tables document formatting setting.
			state = _("report tables off")
			config.conf["documentFormatting"]["reportTables"] = False
		else:
			# Translators: The message announced when toggling the report tables document formatting setting.
			state = _("report tables on")
			config.conf["documentFormatting"]["reportTables"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report table row/column headers command.
		description=_("Cycle through the possible modes to report table row and column headers"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportTableHeaders(self, gesture):
		ReportTableHeaders = config.configFlags.ReportTableHeaders
		numVals = len(ReportTableHeaders)
		state = ReportTableHeaders((config.conf["documentFormatting"]["reportTableHeaders"] + 1) % numVals)
		config.conf["documentFormatting"]["reportTableHeaders"] = state.value
		# Translators: Reported when the user cycles through report table header modes.
		# {mode} will be replaced with the mode; e.g. None, Rows and columns, Rows or Columns.
		ui.message(_("Report table headers {mode}").format(mode=state.displayString))

	@script(
		# Translators: Input help mode message for toggle report table cell coordinates command.
		description=_("Toggles on and off the reporting of table cell coordinates"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportTableCellCoords(self, gesture):
		if config.conf["documentFormatting"]["reportTableCellCoords"]:
			# Translators: The message announced when toggling the report table cell coordinates document formatting setting.
			state = _("report table cell coordinates off")
			config.conf["documentFormatting"]["reportTableCellCoords"] = False
		else:
			# Translators: The message announced when toggling the report table cell coordinates document formatting setting.
			state = _("report table cell coordinates on")
			config.conf["documentFormatting"]["reportTableCellCoords"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report cell borders command.
		description=_("Cycles through the cell border reporting settings"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportCellBorders(self, gesture: inputCore.InputGesture):
		ReportCellBorders = config.configFlags.ReportCellBorders
		numVals = len(ReportCellBorders)
		state = ReportCellBorders((config.conf["documentFormatting"]["reportCellBorders"] + 1) % numVals)
		config.conf["documentFormatting"]["reportCellBorders"] = state.value
		# Translators: Reported when the user cycles through report cell border modes.
		# {mode} will be replaced with the mode; e.g. Off, Styles and Colors and styles.
		ui.message(_("Report cell borders {mode}").format(mode=state.displayString))

	@script(
		# Translators: Input help mode message for toggle report links command.
		description=_("Toggles on and off the reporting of links"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportLinks(self, gesture):
		if config.conf["documentFormatting"]["reportLinks"]:
			# Translators: The message announced when toggling the report links document formatting setting.
			state = _("report links off")
			config.conf["documentFormatting"]["reportLinks"] = False
		else:
			# Translators: The message announced when toggling the report links document formatting setting.
			state = _("report links on")
			config.conf["documentFormatting"]["reportLinks"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report link type command.
		description=_("Toggles on and off the reporting of link type"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportLinkType(self, gesture: inputCore.InputGesture):
		if config.conf["documentFormatting"]["reportLinks"]:
			toggleBooleanValue(
				configSection="documentFormatting",
				configKey="reportLinkType",
				# Translators: The message announced when toggling the report link type document formatting setting.
				enabledMsg=_("Report link type on"),
				# Translators: The message announced when toggling the report link type document formatting setting.
				disabledMsg=_("Report link type off"),
			)
		else:
			# Translators: The message announced when reporting links is disabled,
			# and the user tries to toggle the report link type document formatting setting.
			ui.message(_("The report links setting must be enabled to toggle report link type"))

	@script(
		# Translators: Input help mode message for toggle report graphics command.
		description=_("Toggles on and off the reporting of graphics"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportGraphics(self, gesture):
		if config.conf["documentFormatting"]["reportGraphics"]:
			# Translators: The message announced when toggling the report graphics document formatting setting.
			state = _("report graphics off")
			config.conf["documentFormatting"]["reportGraphics"] = False
		else:
			# Translators: The message announced when toggling the report graphics document formatting setting.
			state = _("report graphics on")
			config.conf["documentFormatting"]["reportGraphics"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report comments command.
		description=_("Toggles on and off the reporting of comments"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportComments(self, gesture):
		if config.conf["documentFormatting"]["reportComments"]:
			# Translators: The message announced when toggling the report comments document formatting setting.
			state = _("report comments off")
			config.conf["documentFormatting"]["reportComments"] = False
		else:
			# Translators: The message announced when toggling the report comments document formatting setting.
			state = _("report comments on")
			config.conf["documentFormatting"]["reportComments"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report lists command.
		description=_("Toggles on and off the reporting of lists"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportLists(self, gesture):
		if config.conf["documentFormatting"]["reportLists"]:
			# Translators: The message announced when toggling the report lists document formatting setting.
			state = _("report lists off")
			config.conf["documentFormatting"]["reportLists"] = False
		else:
			# Translators: The message announced when toggling the report lists document formatting setting.
			state = _("report lists on")
			config.conf["documentFormatting"]["reportLists"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report headings command.
		description=_("Toggles on and off the reporting of headings"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportHeadings(self, gesture):
		if config.conf["documentFormatting"]["reportHeadings"]:
			# Translators: The message announced when toggling the report headings document formatting setting.
			state = _("report headings off")
			config.conf["documentFormatting"]["reportHeadings"] = False
		else:
			# Translators: The message announced when toggling the report headings document formatting setting.
			state = _("report headings on")
			config.conf["documentFormatting"]["reportHeadings"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report groupings command.
		description=_("Toggles on and off the reporting of groupings"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportGroupings(self, gesture):
		if config.conf["documentFormatting"]["reportGroupings"]:
			# Translators: The message announced when toggling the report block quotes document formatting setting.
			state = _("report groupings off")
			config.conf["documentFormatting"]["reportGroupings"] = False
		else:
			# Translators: The message announced when toggling the report block quotes document formatting setting.
			state = _("report groupings on")
			config.conf["documentFormatting"]["reportGroupings"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report block quotes command.
		description=_("Toggles on and off the reporting of block quotes"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportBlockQuotes(self, gesture):
		if config.conf["documentFormatting"]["reportBlockQuotes"]:
			# Translators: The message announced when toggling the report block quotes document formatting setting.
			state = _("report block quotes off")
			config.conf["documentFormatting"]["reportBlockQuotes"] = False
		else:
			# Translators: The message announced when toggling the report block quotes document formatting setting.
			state = _("report block quotes on")
			config.conf["documentFormatting"]["reportBlockQuotes"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report landmarks command.
		description=_("Toggles on and off the reporting of landmarks"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportLandmarks(self, gesture):
		if config.conf["documentFormatting"]["reportLandmarks"]:
			# Translators: The message announced when toggling the report landmarks document formatting setting.
			state = _("report landmarks and regions off")
			config.conf["documentFormatting"]["reportLandmarks"] = False
		else:
			# Translators: The message announced when toggling the report landmarks document formatting setting.
			state = _("report landmarks and regions on")
			config.conf["documentFormatting"]["reportLandmarks"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report articles command.
		description=_("Toggles on and off the reporting of articles"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportArticles(self, gesture):
		if config.conf["documentFormatting"]["reportArticles"]:
			# Translators: The message announced when toggling the report articles document formatting setting.
			state = _("report articles off")
			config.conf["documentFormatting"]["reportArticles"] = False
		else:
			# Translators: The message announced when toggling the report articles document formatting setting.
			state = _("report articles on")
			config.conf["documentFormatting"]["reportArticles"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report frames command.
		description=_("Toggles on and off the reporting of frames"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportFrames(self, gesture):
		if config.conf["documentFormatting"]["reportFrames"]:
			# Translators: The message announced when toggling the report frames document formatting setting.
			state = _("report frames off")
			config.conf["documentFormatting"]["reportFrames"] = False
		else:
			# Translators: The message announced when toggling the report frames document formatting setting.
			state = _("report frames on")
			config.conf["documentFormatting"]["reportFrames"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report if clickable command.
		description=_("Toggles on and off reporting if clickable"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportClickable(self, gesture):
		if config.conf["documentFormatting"]["reportClickable"]:
			# Translators: The message announced when toggling the report if clickable document formatting setting.
			state = _("report if clickable off")
			config.conf["documentFormatting"]["reportClickable"] = False
		else:
			# Translators: The message announced when toggling the report if clickable document formatting setting.
			state = _("report if clickable on")
			config.conf["documentFormatting"]["reportClickable"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle report figures and captions command.
		description=_("Toggles on and off the reporting of figures and captions"),
		category=SCRCAT_DOCUMENTFORMATTING,
	)
	def script_toggleReportFigures(self, gesture: inputCore.InputGesture):
		if config.conf["documentFormatting"]["reportFigures"]:
			# Translators: The message announced when toggling the report figures and captions document formatting
			# setting.
			state = _("report figures and captions off")
			config.conf["documentFormatting"]["reportFigures"] = False
		else:
			# Translators: The message announced when toggling the report figures and captions document formatting
			# setting.
			state = _("report figures and captions on")
			config.conf["documentFormatting"]["reportFigures"] = True
		ui.message(state)

	@script(
		description=_(
			# Translators: Input help mode message for cycle through automatic language switching mode command.
			"Cycles through the possible choices for automatic language switching: "
			"off, language only and language and dialect.",
		),
		category=SCRCAT_SPEECH,
	)
	def script_cycleSpeechAutomaticLanguageSwitching(self, gesture):
		if config.conf["speech"]["autoLanguageSwitching"]:
			if config.conf["speech"]["autoDialectSwitching"]:
				# Translators: A message reported when executing the cycle automatic language switching mode command.
				state = _("Automatic language switching off")
				config.conf["speech"]["autoLanguageSwitching"] = False
				config.conf["speech"]["autoDialectSwitching"] = False
			else:
				# Translators: A message reported when executing the cycle automatic language switching mode command.
				state = _("Automatic language and dialect switching on")
				config.conf["speech"]["autoDialectSwitching"] = True
		else:
			# Translators: A message reported when executing the cycle automatic language switching mode command.
			state = _("Automatic language switching on")
			config.conf["speech"]["autoLanguageSwitching"] = True
			config.conf["speech"]["autoDialectSwitching"] = False
		ui.message(state)

	@script(
		# Translators: Input help mode message for cycle speech symbol level command.
		description=_("Cycles through speech symbol levels which determine what symbols are spoken"),
		category=SCRCAT_SPEECH,
		gesture="kb:NVDA+p",
	)
	def script_cycleSpeechSymbolLevel(self, gesture):
		curLevel = config.conf["speech"]["symbolLevel"]
		for level in characterProcessing.CONFIGURABLE_SPEECH_SYMBOL_LEVELS:
			if level > curLevel:
				break
		else:
			level = characterProcessing.SymbolLevel.NONE
		name = characterProcessing.SPEECH_SYMBOL_LEVEL_LABELS[level]
		config.conf["speech"]["symbolLevel"] = level.value
		# Translators: Reported when the user cycles through speech symbol levels
		# which determine what symbols are spoken.
		# %s will be replaced with the symbol level; e.g. none, some, most and all.
		ui.message(_("Symbol level %s") % name)

	@script(
		# Translators: Input help mode message for toggle delayed character description command.
		description=_("Toggles on and off delayed descriptions for characters on cursor movement"),
		category=SCRCAT_SPEECH,
	)
	def script_toggleDelayedCharacterDescriptions(self, gesture: inputCore.InputGesture) -> None:
		enabled: bool = not config.conf["speech"]["delayedCharacterDescriptions"]
		config.conf["speech"]["delayedCharacterDescriptions"] = enabled
		if enabled:
			# Translators: The message announced when toggling the delayed character description setting.
			state = _("delayed character descriptions on")
		else:
			# Translators: The message announced when toggling the delayed character description setting.
			state = _("delayed character descriptions off")
		ui.message(state)

	@script(
		# Translators: Input help mode message for move mouse to navigator object command.
		description=_("Moves the mouse pointer to the current navigator object"),
		category=SCRCAT_MOUSE,
		gestures=("kb:NVDA+numpadDivide", "kb(laptop):NVDA+shift+m"),
	)
	def script_moveMouseToNavigatorObject(self, gesture: inputCore.InputGesture):
		reviewPosition = api.getReviewPosition()
		try:
			reviewPositionStartPoint = reviewPosition.pointAtStart
		except NotImplementedError, LookupError:
			reviewPositionStartPoint = None

		if (
			reviewPositionStartPoint
			# This script is available on the lock screen via getSafeScripts, as such
			# ensure the review position does not contain secure information
			# before navigating to this object
			and not objectBelowLockScreenAndWindowsIsLocked(reviewPosition.obj)
		):
			x = reviewPositionStartPoint.x
			y = reviewPositionStartPoint.y

		else:
			navigatorObject = api.getNavigatorObject()
			# This script is available on the lock screen via getSafeScripts, as such
			# ensure the navigatorObject does not contain secure information
			# before navigating to this object
			if objectBelowLockScreenAndWindowsIsLocked(navigatorObject):
				ui.message(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
				return

			try:
				(left, top, width, height) = navigatorObject.location
			except:  # noqa: E722
				# Translators: Reported when the object has no location for the mouse to move to it.
				ui.message(_("Object has no location"))
				return

			x = left + (width // 2)
			y = top + (height // 2)

		winUser.setCursorPos(x, y)
		mouseHandler.executeMouseMoveEvent(x, y)

	@script(
		description=_(
			# Translators: Input help mode message for move navigator object to mouse command.
			"Sets the navigator object to the current object under the mouse pointer and speaks it",
		),
		category=SCRCAT_MOUSE,
		gestures=("kb:NVDA+numpadMultiply", "kb(laptop):NVDA+shift+n"),
	)
	def script_moveNavigatorObjectToMouse(self, gesture: inputCore.InputGesture):
		# Translators: Reported when attempting to move the navigator object to the object under mouse pointer.
		ui.message(_("Move navigator object to mouse"))
		obj = api.getMouseObject()
		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setNavigatorObject result to ensure
		# the navigatorObject does not contain secure information
		# before announcing this object
		if api.setNavigatorObject(obj):
			speech.speakObject(obj)
		else:
			ui.message(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		description=_(
			# Translators: Script help message for next review mode command.
			"Switches to the next review mode (e.g. object, document or screen) "
			"and positions the review position at the point of the navigator object",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:NVDA+numpad7", "kb(laptop):NVDA+pageUp", "ts(object):2finger_flickUp"),
	)
	def script_reviewMode_next(self, gesture):
		label = review.nextMode()
		if label:
			ui.reviewMessage(label)
			pos = api.getReviewPosition().copy()
			pos.expand(textInfos.UNIT_LINE)
			braille.handler.setTether(TetherTo.REVIEW.value, auto=True)
			speech.speakTextInfo(pos)
		else:
			# Translators: reported when there are no other available review modes for this object
			ui.reviewMessage(_("No next review mode"))

	@script(
		description=_(
			# Translators: Script help message for previous review mode command.
			"Switches to the previous review mode (e.g. object, document or screen) "
			"and positions the review position at the point of the navigator object",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:NVDA+numpad1", "kb(laptop):NVDA+pageDown", "ts(object):2finger_flickDown"),
	)
	def script_reviewMode_previous(self, gesture):
		label = review.nextMode(prev=True)
		if label:
			ui.reviewMessage(label)
			pos = api.getReviewPosition().copy()
			pos.expand(textInfos.UNIT_LINE)
			braille.handler.setTether(TetherTo.REVIEW.value, auto=True)
			speech.speakTextInfo(pos)
		else:
			# Translators: reported when there are no other available review modes for this object
			ui.reviewMessage(_("No previous review mode"))

	@script(
		# Translators: Input help mode message for toggle simple review mode command.
		description=_("Toggles simple review mode on and off"),
		category=SCRCAT_OBJECTNAVIGATION,
	)
	def script_toggleSimpleReviewMode(self, gesture):
		if config.conf["reviewCursor"]["simpleReviewMode"]:
			# Translators: The message announced when toggling simple review mode.
			state = _("Simple review mode off")
			config.conf["reviewCursor"]["simpleReviewMode"] = False
		else:
			# Translators: The message announced when toggling simple review mode.
			state = _("Simple review mode on")
			config.conf["reviewCursor"]["simpleReviewMode"] = True
		ui.message(state)

	@script(
		description=_(
			# Translators: Input help mode message for report current navigator object command.
			"Reports the current navigator object. "
			"Pressing twice spells this information, "
			"and pressing three times Copies name and value of this object to the clipboard",
		),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+numpad5", "kb(laptop):NVDA+shift+o"),
		speakOnDemand=True,
	)
	def script_navigatorObject_current(self, gesture: inputCore.InputGesture):
		curObject = api.getNavigatorObject()
		if not isinstance(curObject, NVDAObject):
			# Translators: Reported when the user tries to perform a command related to the navigator object
			# but there is no current navigator object.
			ui.reviewMessage(_("No navigator object"))
			return

		if objectBelowLockScreenAndWindowsIsLocked(curObject):
			# This script is available on the lock screen via getSafeScripts, as such
			# ensure the navigatorObject does not contain secure information
			# before announcing this object
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

		if getLastScriptRepeatCount() >= 1:
			if curObject.TextInfo != NVDAObjectTextInfo:
				textList = []
				name = curObject.name
				if name and isinstance(name, str) and not name.isspace():
					textList.append(name)
				try:
					info = curObject.makeTextInfo(textInfos.POSITION_SELECTION)
					if not info.isCollapsed:
						textList.append(info.text)
					else:
						info.expand(textInfos.UNIT_LINE)
						if not info.isCollapsed:
							textList.append(info.text)
				except RuntimeError, NotImplementedError:
					# No caret or selection on this object.
					pass
			else:
				textList = []
				for prop in (curObject.name, curObject.value):
					if prop and isinstance(prop, str) and not prop.isspace():
						textList.append(prop)
			text = " ".join(textList)
			if len(text) > 0 and not text.isspace():
				if getLastScriptRepeatCount() == 1:
					speech.speakSpelling(text)
				else:
					api.copyToClip(text, notify=True)
		else:
			speechList = speech.getObjectSpeech(curObject, reason=controlTypes.OutputReason.QUERY)
			speech.speech.speak(speechList)
			text = " ".join(s for s in speechList if isinstance(s, str))

			braille.handler.message(text)

	@staticmethod
	def _reportLocationText(objs: tuple[None | NVDAObject | textInfos.TextInfo, ...]) -> None:
		for obj in objs:
			if obj is not None and obj.locationText:
				ui.message(obj.locationText)
				return
		# Translators: message when there is no location information
		ui.message(_("No location information"))

	@script(
		description=_(
			# Translators: Description for a keyboard command which reports location of the
			# review cursor, falling back to the location of navigator object if needed.
			"Reports information about the location of the text at the review cursor, "
			"or location of the navigator object if there is no text under review cursor.",
		),
		category=SCRCAT_OBJECTNAVIGATION,
		speakOnDemand=True,
	)
	def script_reportReviewCursorLocation(self, gesture):
		self._reportLocationText((api.getReviewPosition(), api.getNavigatorObject()))

	@script(
		description=_(
			# Translators: Description for a keyboard command which reports location of the navigator object.
			"Reports information about the location of the current navigator object.",
		),
		category=SCRCAT_OBJECTNAVIGATION,
		speakOnDemand=True,
	)
	def script_reportCurrentNavigatorObjectLocation(self, gesture):
		self._reportLocationText((api.getNavigatorObject(),))

	@script(
		description=_(
			# Translators: Description for a keyboard command which reports location of the
			# current caret position falling back to the location of focused object if needed.
			"Reports information about the location of the text at the caret, "
			"or location of the currently focused object if there is no caret.",
		),
		category=SCRCAT_SYSTEMCARET,
		speakOnDemand=True,
	)
	def script_reportCaretLocation(self, gesture):
		self._reportLocationText(
			(self._getTIAtCaret(fallbackToPOSITION_FIRST=True, reportFailure=False), api.getFocusObject()),
		)

	@script(
		description=_(
			# Translators: Description for a keyboard command which reports location of the
			# currently focused object.
			"Reports information about the location of the currently focused object.",
		),
		category=SCRCAT_FOCUS,
		speakOnDemand=True,
	)
	def script_reportFocusObjectLocation(self, gesture):
		self._reportLocationText((api.getFocusObject(),))

	@script(
		description=_(
			# Translators: Description for report review cursor location command.
			"Reports information about the location of the text or object at the review cursor. "
			"Pressing twice may provide further detail.",
		),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+shift+numpadDelete", "kb(laptop):NVDA+shift+delete"),
		speakOnDemand=True,
	)
	def script_navigatorObject_currentDimensions(self, gesture):
		if getLastScriptRepeatCount() == 0:
			self.script_reportReviewCursorLocation(gesture)
		else:
			self.script_reportCurrentNavigatorObjectLocation(gesture)

	@script(
		description=_(
			# Translators: Description for a keyboard command
			# which reports location of the text at the caret position
			# or object with focus if there is no caret.
			"Reports information about the location of the text or object at the position of system caret. "
			"Pressing twice may provide further detail.",
		),
		category=SCRCAT_SYSTEMCARET,
		gestures=("kb:NVDA+numpadDelete", "kb(laptop):NVDA+delete"),
		speakOnDemand=True,
	)
	def script_caretPos_currentDimensions(self, gesture):
		if getLastScriptRepeatCount() == 0:
			self.script_reportCaretLocation(gesture)
		else:
			self.script_reportFocusObjectLocation(gesture)

	@script(
		description=_(
			# Translators: Input help mode message for move navigator object to current focus command.
			"Sets the navigator object to the current focus, "
			"and the review cursor to the position of the caret inside it, if possible.",
		),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+numpadMinus", "kb(laptop):NVDA+backspace"),
	)
	def script_navigatorObject_toFocus(self, gesture: inputCore.InputGesture):
		tIAtCaret = self._getTIAtCaret(True)
		focusedObj = api.getFocusObject()
		if (
			# This script is available on the lock screen via getSafeScripts,
			# as such observe the setNavigatorObject and setReviewPosition
			# result to ensure the navigator object does not contain secure information
			# before announcing this object
			not api.setNavigatorObject(focusedObj) or not api.setReviewPosition(tIAtCaret)
		):
			ui.message(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

		# Translators: Reported when attempting to move the navigator object to focus.
		speech.speakMessage(_("Move to focus"))
		speech.speakObject(api.getNavigatorObject(), reason=controlTypes.OutputReason.FOCUS)

	@script(
		description=_(
			# Translators: Input help mode message for move focus to current navigator object command.
			"Pressed once sets the keyboard focus to the navigator object, "
			"pressed twice sets the system caret to the position of the review cursor",
		),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+shift+numpadMinus", "kb(laptop):NVDA+shift+backspace"),
	)
	def script_navigatorObject_moveFocus(self, gesture: inputCore.InputGesture):
		obj = api.getNavigatorObject()
		if not isinstance(obj, NVDAObject):
			# Translators: Reported when:
			# 1. There is no focusable object e.g. cannot use tab and shift tab to move to controls.
			# 2. Trying to move focus to navigator object but there is no focus.
			ui.message(_("No focus"))

		if getLastScriptRepeatCount() == 0:
			# Translators: Reported when attempting to move focus to navigator object.
			ui.message(_("Move focus"))
			# This script is available on the lock screen via getSafeScripts, as such
			# ensure the navigatorObject does not contain secure information
			# before setting focus to this object
			if objectBelowLockScreenAndWindowsIsLocked(obj):
				ui.message(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
				return
			else:
				obj.setFocus()

		else:
			review = api.getReviewPosition()
			# This script is available on the lock screen via getSafeScripts, as such
			# ensure the review object does not contain secure information
			# before speaking this object
			if objectBelowLockScreenAndWindowsIsLocked(review.obj):
				ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
				return
			try:
				review.updateCaret()
			except NotImplementedError:
				# Translators: Reported when trying to move caret to the position of the review cursor but there is no caret.
				ui.message(_("No caret"))
				return
			info = review.copy()
			info.expand(textInfos.UNIT_LINE)
			speech.speakTextInfo(info, reason=controlTypes.OutputReason.CARET)

	@script(
		# Translators: Input help mode message for move to parent object command.
		description=_("Moves the navigator object to the object containing it"),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+numpad8", "kb(laptop):NVDA+shift+upArrow", "ts(object):flickup"),
	)
	def script_navigatorObject_parent(self, gesture: inputCore.InputGesture):
		curObject = api.getNavigatorObject()
		if not isinstance(curObject, NVDAObject):
			# Translators: Reported when the user tries to perform a command related to the navigator object
			# but there is no current navigator object.
			ui.reviewMessage(_("No navigator object"))
			return
		simpleReviewMode = config.conf["reviewCursor"]["simpleReviewMode"]
		curObject = curObject.simpleParent if simpleReviewMode else curObject.parent

		if curObject is None:
			# Translators: Reported when there is no containing (parent) object such as when focused on desktop.
			ui.reviewMessage(_("No containing object"))
			return

		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setNavigatorObject result to ensure
		# the navigatorObject does not contain secure information
		# before announcing this object
		if api.setNavigatorObject(curObject):
			speech.speakObject(curObject, reason=controlTypes.OutputReason.FOCUS)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		# Translators: Input help mode message for move to next object command.
		description=_("Moves the navigator object to the next object"),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+numpad6", "kb(laptop):NVDA+shift+rightArrow", "ts(object):2finger_flickright"),
	)
	def script_navigatorObject_next(self, gesture: inputCore.InputGesture):
		curObject = api.getNavigatorObject()
		if not isinstance(curObject, NVDAObject):
			# Translators: Reported when the user tries to perform a command related to the navigator object
			# but there is no current navigator object.
			ui.reviewMessage(_("No navigator object"))
			return
		simpleReviewMode = config.conf["reviewCursor"]["simpleReviewMode"]
		curObject = curObject.simpleNext if simpleReviewMode else curObject.next
		if curObject is None:
			# Translators: Reported when there is no next object (current object is the last object).
			ui.reviewMessage(_("No next"))
			return

		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setNavigatorObject result to ensure
		# the navigatorObject does not contain secure information
		# before announcing this object
		if api.setNavigatorObject(curObject):
			speech.speakObject(curObject, reason=controlTypes.OutputReason.FOCUS)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		# Translators: Input help mode message for move to previous object command.
		description=_("Moves the navigator object to the previous object"),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+numpad4", "kb(laptop):NVDA+shift+leftArrow", "ts(object):2finger_flickleft"),
	)
	def script_navigatorObject_previous(self, gesture: inputCore.InputGesture):
		curObject = api.getNavigatorObject()
		if not isinstance(curObject, NVDAObject):
			# but there is no current navigator object.
			ui.reviewMessage(_("No navigator object"))
			return
		simpleReviewMode = config.conf["reviewCursor"]["simpleReviewMode"]
		curObject = curObject.simplePrevious if simpleReviewMode else curObject.previous
		if curObject is None:
			# Translators: Reported when there is no previous object (current object is the first object).
			ui.reviewMessage(_("No previous"))
			return

		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setNavigatorObject result to ensure
		# the navigatorObject does not contain secure information
		# before announcing this object
		if api.setNavigatorObject(curObject):
			speech.speakObject(curObject, reason=controlTypes.OutputReason.FOCUS)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		# Translators: Input help mode message for move to first child object command.
		description=_("Moves the navigator object to the first object inside it"),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+numpad2", "kb(laptop):NVDA+shift+downArrow", "ts(object):flickdown"),
	)
	def script_navigatorObject_firstChild(self, gesture: inputCore.InputGesture):
		curObject = api.getNavigatorObject()
		if not isinstance(curObject, NVDAObject):
			# Translators: Reported when the user tries to perform a command related to the navigator object
			# but there is no current navigator object.
			ui.reviewMessage(_("No navigator object"))
			return
		simpleReviewMode = config.conf["reviewCursor"]["simpleReviewMode"]
		curObject = curObject.simpleFirstChild if simpleReviewMode else curObject.firstChild

		if curObject is None:
			# Translators: Reported when there is no contained (first child) object such as inside a document.
			ui.reviewMessage(_("No objects inside"))
			return

		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setNavigatorObject result to ensure
		# the navigatorObject does not contain secure information
		# before announcing this object
		if api.setNavigatorObject(curObject):
			speech.speakObject(curObject, reason=controlTypes.OutputReason.FOCUS)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		description=_(
			# Translators: Input help mode message for activate current object command.
			"Performs the default action on the current navigator object "
			"(example: presses it if it is a button).",
		),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=("kb:NVDA+numpadEnter", "kb(laptop):NVDA+enter", "ts:double_tap"),
	)
	def script_review_activate(self, gesture: inputCore.InputGesture):
		# Translators: a message reported when the action at the position of the review cursor or navigator object is performed.
		actionName = _("Activate")
		pos = api.getReviewPosition()
		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before activating this object
		if objectBelowLockScreenAndWindowsIsLocked(pos.obj):
			ui.message(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		try:
			pos.activate()
			if isinstance(gesture, touchHandler.TouchInputGesture):
				touchHandler.handler.notifyInteraction(pos.NVDAObjectAtStart)
			ui.message(actionName)
			return
		except NotImplementedError:
			pass
		obj = api.getNavigatorObject()
		while (
			obj
			# This script is available on the lock screen via getSafeScripts, as such
			# ensure the review position does not contain secure information
			# before activating this object
			and not objectBelowLockScreenAndWindowsIsLocked(obj)
		):
			realActionName = actionName
			try:
				realActionName = obj.getActionName()
			except:  # noqa: E722, S110
				pass
			try:
				obj.doAction()
				if isinstance(gesture, touchHandler.TouchInputGesture):
					touchHandler.handler.notifyInteraction(obj)
				ui.message(realActionName)
				return
			except NotImplementedError:
				pass
			obj = obj.parent
		# Translators: the message reported when there is no action to perform on the review position or navigator object.
		ui.message(_("No action"))

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to top line command.
			"Moves the review cursor to the top line of the current navigator object and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:shift+numpad7", "kb(laptop):NVDA+control+home"),
	)
	def script_review_top(self, gesture: inputCore.InputGesture):
		info = api.getReviewPosition().obj.makeTextInfo(textInfos.POSITION_FIRST)
		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setReviewPosition result to ensure
		# the review position does not contain secure information
		# before announcing this object
		if api.setReviewPosition(info):
			info.expand(textInfos.UNIT_LINE)
			speech.speakTextInfo(
				info,
				unit=textInfos.UNIT_LINE,
				reason=controlTypes.OutputReason.CARET,
			)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to previous line command.
			"Moves the review cursor to the previous line of the current navigator object and speaks it",
		),
		resumeSayAllMode=sayAll.CURSOR.REVIEW,
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad7", "kb(laptop):NVDA+upArrow", "ts(text):flickUp"),
	)
	@touchHandler.touchSelection("shift+upArrow")
	def script_review_previousLine(self, gesture: inputCore.InputGesture):
		info = api.getReviewPosition().copy()
		info.expand(textInfos.UNIT_LINE)
		info.collapse()
		res = info.move(textInfos.UNIT_LINE, -1)
		if res == 0:
			# Translators: a message reported when review cursor is at the top line of the current navigator object.
			ui.reviewMessage(_("Top"))
		else:
			api.setReviewPosition(info)

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(info.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		else:
			info.expand(textInfos.UNIT_LINE)
			speech.speakTextInfo(
				info,
				unit=textInfos.UNIT_LINE,
				reason=controlTypes.OutputReason.CARET,
			)

	@script(
		description=_(
			# Translators: Input help mode message for read current line under review cursor command.
			"Reports the line of the current navigator object where the review cursor is situated. "
			"If this key is pressed twice, the current line will be spelled. "
			"Pressing three times will spell the line using character descriptions.",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad8", "kb(laptop):NVDA+shift+."),
		speakOnDemand=True,
	)
	def script_review_currentLine(self, gesture: inputCore.InputGesture):
		self._reviewLineHelper(_LinePart.ALL)

	def _reviewLineHelper(self, part: _LinePart) -> None:
		if not isinstance(part, _LinePart):
			raise TypeError(f"'part' should be an instance of _LinePart; got {type(part).__name__}.")
		info = api.getReviewPosition().copy()
		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(info.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		info.collapse()
		reviewInfo = info.copy()
		info.expand(textInfos.UNIT_LINE)
		if part is _LinePart.END:
			info.start = reviewInfo.start
		elif part is _LinePart.START:
			info.end = reviewInfo.end
		# Explicitly tether here
		braille.handler.handleReviewMove(shouldAutoTether=True)
		scriptCount = getLastScriptRepeatCount()
		if scriptCount == 0:
			speech.speakTextInfo(info, unit=textInfos.UNIT_LINE, reason=controlTypes.OutputReason.CARET)
		else:
			speech.spellTextInfo(info, useCharacterDescriptions=scriptCount > 1)

	@script(
		description=_(
			# Translators: Input help mode message for read from the beginning of the line up to review cursor command.
			"Reads the text from the beginning of the line up to the review cursor. "
			"Pressing twice spells this text. "
			"Pressing three times spells this text using character descriptions.",
		),
		category=SCRCAT_TEXTREVIEW,
		speakOnDemand=True,
	)
	def script_review_readFromLineStart(self, gesture: inputCore.InputGesture):
		self._reviewLineHelper(_LinePart.START)

	@script(
		description=_(
			# Translators: Input help mode message for read from review cursor to the end of the line command.
			"Reads the text from the review cursor to the end of the line. "
			"Pressing twice spells this text. "
			"Pressing three times spells this text using character descriptions.",
		),
		category=SCRCAT_TEXTREVIEW,
		speakOnDemand=True,
	)
	def script_review_readToLineEnd(self, gesture: inputCore.InputGesture):
		self._reviewLineHelper(_LinePart.END)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to next line command.
			"Moves the review cursor to the next line of the current navigator object and speaks it",
		),
		resumeSayAllMode=sayAll.CURSOR.REVIEW,
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad9", "kb(laptop):NVDA+downArrow", "ts(text):flickDown"),
	)
	@touchHandler.touchSelection("shift+downArrow")
	def script_review_nextLine(self, gesture: inputCore.InputGesture):
		origInfo = api.getReviewPosition().copy()
		origInfo.collapse()
		info = origInfo.copy()
		res = info.move(textInfos.UNIT_LINE, 1)
		newLine = info.copy()
		newLine.expand(textInfos.UNIT_LINE)
		# #12808: Some implementations of move forward by one line may succeed one more time than expected,
		# landing on the exclusive end of the document.
		# Therefore, verify that expanding after the move does result in being on a new line,
		# i.e. the new line starts after the original review cursor position.
		if res == 0 or newLine.start <= origInfo.start:
			# Translators: a message reported when review cursor is at the bottom line of the current navigator object.
			ui.reviewMessage(_("Bottom"))
		else:
			api.setReviewPosition(info)

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(newLine.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		else:
			speech.speakTextInfo(
				newLine,
				unit=textInfos.UNIT_LINE,
				reason=controlTypes.OutputReason.CARET,
			)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to previous page command.
			"Moves the review cursor to the previous page of the current navigator object and speaks it",
		),
		resumeSayAllMode=sayAll.CURSOR.REVIEW,
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:NVDA+pageUp", "kb(laptop):NVDA+shift+pageUp"),
	)
	def script_review_previousPage(self, gesture: inputCore.InputGesture) -> None:
		info = api.getReviewPosition().copy()
		try:
			info.expand(textInfos.UNIT_PAGE)
			info.collapse()
			res = info.move(textInfos.UNIT_PAGE, -1)
		except ValueError, NotImplementedError:
			# Translators: a message reported when movement by page is unsupported
			ui.reviewMessage(_("Movement by page not supported"))
			return
		if res == 0:
			# Translators: a message reported when review cursor is at the top line of the current navigator object.
			ui.reviewMessage(_("Top"))
		else:
			api.setReviewPosition(info)

		# Ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(info.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		else:
			info.expand(textInfos.UNIT_PAGE)
			speech.speakTextInfo(info, unit=textInfos.UNIT_PAGE, reason=controlTypes.OutputReason.CARET)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to next page command.
			"Moves the review cursor to the next page of the current navigator object and speaks it",
		),
		resumeSayAllMode=sayAll.CURSOR.REVIEW,
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:NVDA+pageDown", "kb(laptop):NVDA+shift+pageDown"),
	)
	def script_review_nextPage(self, gesture: inputCore.InputGesture) -> None:
		origInfo = api.getReviewPosition().copy()
		origInfo.collapse()
		info = origInfo.copy()
		try:
			res = info.move(textInfos.UNIT_PAGE, 1)
			newPage = info.copy()
			newPage.expand(textInfos.UNIT_PAGE)
		except ValueError, NotImplementedError:
			# Translators: a message reported when movement by page is unsupported
			ui.reviewMessage(_("Movement by page not supported"))
			return
		# #12808: Some implementations of move forward may succeed one more time than expected,
		# landing on the exclusive end of the document.
		# Therefore, verify that expanding after the move does result in being on a new page,
		# i.e. the new page starts after the original review cursor position.
		if res == 0 or newPage.start <= origInfo.start:
			# Translators: a message reported when review cursor is at the bottom line of the current navigator object.
			ui.reviewMessage(_("Bottom"))
		else:
			api.setReviewPosition(info)

		# Ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(info.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		else:
			speech.speakTextInfo(newPage, unit=textInfos.UNIT_PAGE, reason=controlTypes.OutputReason.CARET)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to bottom line command.
			"Moves the review cursor to the bottom line of the current navigator object and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:shift+numpad9", "kb(laptop):NVDA+control+end"),
	)
	def script_review_bottom(self, gesture: inputCore.InputGesture):
		info = api.getReviewPosition().obj.makeTextInfo(textInfos.POSITION_LAST)
		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setReviewPosition result to ensure
		# the review position does not contain secure information
		# before announcing this object
		if api.setReviewPosition(info):
			info.expand(textInfos.UNIT_LINE)
			speech.speakTextInfo(
				info,
				unit=textInfos.UNIT_LINE,
				reason=controlTypes.OutputReason.CARET,
			)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to previous word command.
			"Moves the review cursor to the previous word of the current navigator object and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad4", "kb(laptop):NVDA+control+leftArrow", "ts(text):2finger_flickLeft"),
	)
	@touchHandler.touchSelection("control+shift+leftArrow")
	def script_review_previousWord(self, gesture: inputCore.InputGesture):
		info = api.getReviewPosition().copy()
		info.expand(textInfos.UNIT_WORD)
		info.collapse()
		res = info.move(textInfos.UNIT_WORD, -1)
		if res == 0:
			# Translators: a message reported when review cursor is at the top line of the current navigator object.
			ui.reviewMessage(_("Top"))
		else:
			api.setReviewPosition(info)

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(info.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		else:
			info.expand(textInfos.UNIT_WORD)
			speech.speakTextInfo(
				info,
				reason=controlTypes.OutputReason.CARET,
				unit=textInfos.UNIT_WORD,
			)

	@script(
		description=_(
			# Translators: Input help mode message for report current word under review cursor command.
			"Speaks the word of the current navigator object where the review cursor is situated. "
			"Pressing twice spells the word. "
			"Pressing three times spells the word using character descriptions",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad5", "kb(laptop):NVDA+control+.", "ts(text):hoverUp"),
		speakOnDemand=True,
	)
	def script_review_currentWord(self, gesture: inputCore.InputGesture):
		info = api.getReviewPosition().copy()
		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(info.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

		info.expand(textInfos.UNIT_WORD)
		# Explicitly tether here
		braille.handler.handleReviewMove(shouldAutoTether=True)
		scriptCount = getLastScriptRepeatCount()
		if scriptCount == 0:
			speech.speakTextInfo(info, reason=controlTypes.OutputReason.CARET, unit=textInfos.UNIT_WORD)
		else:
			speech.spellTextInfo(info, useCharacterDescriptions=scriptCount > 1)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to next word command.
			"Moves the review cursor to the next word of the current navigator object and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad6", "kb(laptop):NVDA+control+rightArrow", "ts(text):2finger_flickRight"),
	)
	@touchHandler.touchSelection("control+shift+rightArrow")
	def script_review_nextWord(self, gesture: inputCore.InputGesture):
		origInfo = api.getReviewPosition().copy()
		origInfo.collapse()
		info = origInfo.copy()
		res = info.move(textInfos.UNIT_WORD, 1)
		newWord = info.copy()
		newWord.expand(textInfos.UNIT_WORD)
		# #12808: Some implementations of move forward by one word may succeed one more time than expected,
		# landing on the exclusive end of the document.
		# Therefore, verify that expanding after the move does result in being on a new word,
		# i.e. the new word starts after the original review cursor position.
		if res == 0 or newWord.start <= origInfo.start:
			# Translators: a message reported when review cursor is at the bottom line of the current navigator object.
			ui.reviewMessage(_("Bottom"))
		else:
			api.setReviewPosition(info)

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(newWord.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		else:
			speech.speakTextInfo(
				newWord,
				unit=textInfos.UNIT_WORD,
				reason=controlTypes.OutputReason.CARET,
			)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to start of current line command.
			"Moves the review cursor to the first character of the line "
			"where it is situated in the current navigator object and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:shift+numpad1", "kb(laptop):NVDA+home"),
	)
	def script_review_startOfLine(self, gesture: inputCore.InputGesture):
		info = api.getReviewPosition().copy()
		info.expand(textInfos.UNIT_LINE)
		info.collapse()

		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setReviewPosition result to ensure
		# the review position does not contain secure information
		# before announcing this object
		if api.setReviewPosition(info):
			info.expand(textInfos.UNIT_CHARACTER)
			speech.speakTextInfo(
				info,
				unit=textInfos.UNIT_CHARACTER,
				reason=controlTypes.OutputReason.CARET,
			)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to previous character command.
			"Moves the review cursor to the previous character of the current navigator object and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad1", "kb(laptop):NVDA+leftArrow", "ts(text):flickLeft"),
	)
	@touchHandler.touchSelection("shift+leftArrow")
	def script_review_previousCharacter(self, gesture: inputCore.InputGesture):
		lineInfo = api.getReviewPosition().copy()
		lineInfo.expand(textInfos.UNIT_LINE)
		charInfo = api.getReviewPosition().copy()
		charInfo.expand(textInfos.UNIT_CHARACTER)
		charInfo.collapse()
		res = charInfo.move(textInfos.UNIT_CHARACTER, -1)
		if res == 0 or charInfo.compareEndPoints(lineInfo, "startToStart") < 0:
			# Translators: a message reported when review cursor is at the leftmost character of the current navigator object's text.
			ui.reviewMessage(_("Left"))
			reviewInfo = api.getReviewPosition().copy()
		else:
			reviewInfo = charInfo
			api.setReviewPosition(reviewInfo)

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(reviewInfo.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		else:
			reviewInfo.expand(textInfos.UNIT_CHARACTER)
			speech.speakTextInfo(
				reviewInfo,
				unit=textInfos.UNIT_CHARACTER,
				reason=controlTypes.OutputReason.CARET,
			)

	@script(
		description=_(
			# Translators: Input help mode message for report current character under review cursor command.
			"Reports the character of the current navigator object where the review cursor is situated. "
			"Pressing twice reports a description or example of that character. "
			"Pressing three times reports the numeric value of the character in decimal and hexadecimal",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad2", "kb(laptop):NVDA+."),
		speakOnDemand=True,
	)
	def script_review_currentCharacter(self, gesture: inputCore.InputGesture):
		info = api.getReviewPosition().copy()
		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(info.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

		info.expand(textInfos.UNIT_CHARACTER)
		# Explicitly tether here
		braille.handler.handleReviewMove(shouldAutoTether=True)
		scriptCount = getLastScriptRepeatCount()
		if scriptCount == 0:
			speech.speakTextInfo(info, unit=textInfos.UNIT_CHARACTER, reason=controlTypes.OutputReason.CARET)
		elif scriptCount == 1:
			speech.spellTextInfo(info, useCharacterDescriptions=True)
		else:
			try:
				cList = [ord(c) for c in info.text]
			except TypeError:
				c = None
			if cList:
				for c in cList:
					speech.speakMessage("%d," % c)  # noqa: UP031
					# Report hex along with decimal only when there is one character; else, it's confusing.
					if len(cList) == 1:
						speech.speakSpelling(hex(c))
				braille.handler.message("; ".join(f"{c}, {hex(c)}" for c in cList))
			else:
				log.debugWarning("Couldn't calculate ordinal for character %r" % info.text)  # noqa: UP031
				speech.speakTextInfo(
					info,
					unit=textInfos.UNIT_CHARACTER,
					reason=controlTypes.OutputReason.CARET,
				)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to next character command.
			"Moves the review cursor to the next character of the current navigator object and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpad3", "kb(laptop):NVDA+rightArrow", "ts(text):flickRight"),
	)
	@touchHandler.touchSelection("shift+rightArrow")
	def script_review_nextCharacter(self, gesture: inputCore.InputGesture):
		lineInfo = api.getReviewPosition().copy()
		lineInfo.expand(textInfos.UNIT_LINE)
		charInfo = api.getReviewPosition().copy()
		charInfo.expand(textInfos.UNIT_CHARACTER)
		charInfo.collapse()
		res = charInfo.move(textInfos.UNIT_CHARACTER, 1)
		if res == 0 or charInfo.compareEndPoints(lineInfo, "endToEnd") >= 0:
			# Translators: a message reported when review cursor is at the rightmost character of the current navigator object's text.
			ui.reviewMessage(_("Right"))
			reviewInfo = api.getReviewPosition().copy()
		else:
			reviewInfo = charInfo
			api.setReviewPosition(reviewInfo)

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(reviewInfo.obj):
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		else:
			reviewInfo.expand(textInfos.UNIT_CHARACTER)
			speech.speakTextInfo(
				reviewInfo,
				unit=textInfos.UNIT_CHARACTER,
				reason=controlTypes.OutputReason.CARET,
			)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to end of current line command.
			"Moves the review cursor to the last character of the line "
			"where it is situated in the current navigator object and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:shift+numpad3", "kb(laptop):NVDA+end"),
	)
	def script_review_endOfLine(self, gesture: inputCore.InputGesture):
		info = api.getReviewPosition().copy()
		info.expand(textInfos.UNIT_LINE)
		info.collapse(end=True)
		info.move(textInfos.UNIT_CHARACTER, -1)

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if api.setReviewPosition(info):
			info.expand(textInfos.UNIT_CHARACTER)
			speech.speakTextInfo(
				info,
				unit=textInfos.UNIT_CHARACTER,
				reason=controlTypes.OutputReason.CARET,
			)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to start of selection command.
			"Moves the review cursor to the first character of the selection, and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gesture="kb:NVDA+alt+home",
	)
	def script_review_startOfSelection(self, gesture: inputCore.InputGesture):
		info = self._getSelection()
		if info is None or info.isCollapsed:
			ui.message(NO_SELECTION_MESSAGE)
			return
		info.collapse()

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if api.setReviewPosition(info):
			info.expand(textInfos.UNIT_CHARACTER)
			speech.speakTextInfo(
				info,
				unit=textInfos.UNIT_CHARACTER,
				reason=controlTypes.OutputReason.CARET,
			)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to end of selection command.
			"Moves the review cursor to the last character of the selection, and speaks it",
		),
		category=SCRCAT_TEXTREVIEW,
		gesture="kb:NVDA+alt+end",
	)
	def script_review_endOfSelection(self, gesture: inputCore.InputGesture):
		info = self._getSelection()
		if info is None or info.isCollapsed:
			ui.message(NO_SELECTION_MESSAGE)
			return
		info.move(textInfos.UNIT_CHARACTER, -1, "end")
		info.collapse(end=True)

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the review position does not contain secure information
		# before announcing this object
		if api.setReviewPosition(info):
			info.expand(textInfos.UNIT_CHARACTER)
			speech.speakTextInfo(
				info,
				unit=textInfos.UNIT_CHARACTER,
				reason=controlTypes.OutputReason.CARET,
			)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)

	def _getCurrentLanguageForTextInfo(self, info: textInfos.TextInfo):
		curLanguage = None
		for field in info.getTextWithFields({}):
			if isinstance(field, textInfos.FieldCommand) and field.command == "formatChange":
				curLanguage = field.field.get("language")
		return curLanguage

	@script(
		description=_(
			# Translators: Input help mode message for Review Current Symbol command.
			"Reports the symbol where the review cursor is positioned. "
			"Pressed twice, shows the symbol and the text used to speak it in browse mode",
		),
		category=SCRCAT_TEXTREVIEW,
		speakOnDemand=True,
	)
	def script_review_currentSymbol(self, gesture):
		info = api.getReviewPosition().copy()
		info.expand(textInfos.UNIT_CHARACTER)
		curLanguage = self._getCurrentLanguageForTextInfo(info)
		if curLanguage is None:
			curLanguage = speech.getCurrentLanguage()
		text = info.text
		expandedSymbol = characterProcessing.processSpeechSymbol(curLanguage, text)
		if expandedSymbol == text:
			# Translators: Reported when there is no replacement for the symbol at the position of the review cursor.
			ui.message(_("No symbol replacement"))
			return
		repeats = getLastScriptRepeatCount()
		if repeats == 0:
			ui.message(expandedSymbol)
		else:
			# Translators: Character and its replacement used from the "Review current Symbol" command. Example: "Character: ? Replacement: question"
			message = _("Character: {character}\nReplacement: {replacement}").format(
				character=text,
				replacement=expandedSymbol,
			)
			languageDescription = languageHandler.getLanguageDescription(curLanguage)
			# Translators: title for expanded symbol dialog. Example: "Expanded symbol (English)"
			# {lang} will be replaced with the current voice's language.
			title = _("Expanded symbol ({lang})").format(lang=languageDescription)
			ui.browseableMessage(message, title)

	@script(
		description=_(
			# Translators: Input help mode message for cycle speech mode command.
			"Cycles between speech modes.",
		),
		category=SCRCAT_SPEECH,
		gesture="kb:NVDA+s",
	)
	def script_speechMode(self, gesture: inputCore.InputGesture) -> None:
		curMode = speech.getState().speechMode
		speech.setSpeechMode(speech.SpeechMode.talk)
		modesList = list(speech.SpeechMode)
		currModeIndex = modesList.index(curMode)
		excludedModesIndexes = config.conf["speech"]["excludedSpeechModes"]
		possibleIndexes = [i for i in range(len(modesList)) if i not in excludedModesIndexes]
		# Sort speech modes to present next modes in the list before the ones at the beginning of the list.
		# Use a key function which places modes whose index is higher than the currently used at the beginning.
		# Note that since Python's sorting is stable
		# relative ordering of elements for which key function returns the same value is preserved.
		# Sorting uses `<=` since when sorting booleans they are handled as integers,
		# so `False` (0) sorts before `True` (1).
		newModeIndex = sorted(possibleIndexes, key=lambda i: i <= currModeIndex)[0]  # noqa: FURB192
		newMode = modesList[newModeIndex]
		speech.cancelSpeech()
		# Translators: Announced when user switches to another speech mode.
		# 'mode' is replaced with the translated name of the new mode.
		ui.message(_("Speech mode {mode}").format(mode=newMode.displayString))
		speech.setSpeechMode(newMode)

	@script(
		description=_(
			# Translators: Input help mode message for move to next document with focus command,
			# mostly used in web browsing to move from embedded object to the webpage document.
			"Moves the focus out of the current embedded object and into the document that contains it",
		),
		category=SCRCAT_FOCUS,
		gesture="kb:NVDA+control+space",
	)
	def script_moveToParentTreeInterceptor(self, gesture):
		obj = api.getFocusObject()
		parent = obj.parent
		# Move up parents until the tree interceptor of the parent is different to the tree interceptor of the object.
		# Note that this could include the situation where the parent has no tree interceptor but the object did.
		while parent and parent.treeInterceptor == obj.treeInterceptor:
			parent = parent.parent
		# If the parent has no tree interceptor, keep moving up the parents until we find a parent that does have one.
		while parent and not parent.treeInterceptor:
			parent = parent.parent
		if parent:
			parent.treeInterceptor.rootNVDAObject.setFocus()
			# We must use core.callLater rather than wx.CallLater to ensure that the callback runs within NVDA's core pump.
			# If it didn't, and it directly or indirectly called wx.Yield, it could start executing NVDA's core pump from within the yield, causing recursion.
			core.callLater(50, eventHandler.executeEvent, "gainFocus", parent.treeInterceptor.rootNVDAObject)

	@script(
		description=_(
			# Translators: Input help mode message for toggle focus and browse mode command
			# in web browsing and other situations.
			"Toggles between browse mode and focus mode. "
			"When in focus mode, keys will pass straight through to the application, "
			"allowing you to interact directly with a control. "
			"When in browse mode, you can navigate the document with the cursor, quick navigation keys, etc.",
		),
		category=inputCore.SCRCAT_BROWSEMODE,
		gesture="kb:NVDA+space",
	)
	def script_toggleVirtualBufferPassThrough(self, gesture):
		focus = api.getFocusObject()
		vbuf = focus.treeInterceptor
		if not vbuf:
			for obj in itertools.chain((api.getFocusObject(),), reversed(api.getFocusAncestors())):
				try:
					obj.treeInterceptorClass  # noqa: B018
				except:  # noqa: E722, S112
					continue
				break
			else:
				return
			# Force the tree interceptor to be created.
			ti = treeInterceptorHandler.update(obj, force=True)
			if not ti:
				return
			if focus in ti:
				# Update the focus, as it will have cached that there is no tree interceptor.
				focus.treeInterceptor = ti
				# If we just happened to create a browse mode TreeInterceptor
				# Then ensure that browse mode is reported here. From the users point of view, browse mode was turned on.
				if isinstance(ti, browseMode.BrowseModeTreeInterceptor) and not ti.passThrough:
					browseMode.reportPassThrough(ti, False)
					# #8716: Only let braille handle the focus when the tree interceptor is ready.
					# If not ready (e.g. a loading virtual buffer),
					# the buffer will take responsibility to update braille as soon as it completed loading.
					if ti.isReady:
						braille.handler.handleGainFocus(ti)
			return

		if not isinstance(vbuf, browseMode.BrowseModeTreeInterceptor):
			return
		# Toggle browse mode pass-through.
		vbuf.passThrough = not vbuf.passThrough
		if isinstance(vbuf, browseMode.BrowseModeTreeInterceptor):
			# If we are enabling pass-through, the user has explicitly chosen to do so, so disable auto-pass-through.
			# If we're disabling pass-through, re-enable auto-pass-through.
			vbuf.disableAutoPassThrough = vbuf.passThrough
		browseMode.reportPassThrough(vbuf)

	@script(
		# Translators: Input help mode message for quit NVDA command.
		description=_("Quits NVDA!"),
		gesture="kb:NVDA+q",
	)
	def script_quit(self, gesture):
		wx.CallAfter(gui.mainFrame.onExitCommand, None)

	@script(
		# Translators: Input help mode message for restart NVDA command.
		description=_("Restarts NVDA!"),
	)
	def script_restart(self, gesture):
		core.restart()

	@script(
		# Translators: Input help mode message for show NVDA menu command.
		description=_("Shows the NVDA menu"),
		gestures=("kb:NVDA+n", "ts:2finger_double_tap"),
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_showGui(self, gesture):
		gui.showGui()

	@script(
		description=_(
			# Translators: Input help mode message for say all in review cursor command.
			"Reads from the review cursor up to the end of the current text,"
			" moving the review cursor as it goes",
		),
		category=SCRCAT_TEXTREVIEW,
		gestures=("kb:numpadPlus", "kb(laptop):NVDA+shift+a", "ts(text):3finger_flickDown"),
		speakOnDemand=True,
	)
	def script_review_sayAll(self, gesture: inputCore.InputGesture):
		# This script is available on the lock screen via getSafeScripts
		# SayAll.nextLine ensures insecure text is not announced.
		sayAll.SayAllHandler.readText(sayAll.CURSOR.REVIEW, startedFromScript=True)

	@script(
		# Translators: Input help mode message for say all with system caret command.
		description=_("Reads from the system caret up to the end of the text, moving the caret as it goes"),
		category=SCRCAT_SYSTEMCARET,
		gestures=("kb(desktop):NVDA+downArrow", "kb(laptop):NVDA+a"),
		speakOnDemand=True,
	)
	def script_sayAll(self, gesture: inputCore.InputGesture):
		sayAll.SayAllHandler.readText(sayAll.CURSOR.CARET, startedFromScript=True)

	def _reportFormattingHelper(self, info, browseable=False):
		# Report all formatting-related changes regardless of user settings
		# when explicitly requested.
		if info is None:
			return
		# These are the options we want reported when reporting formatting manually.
		# for full list of options that may be reported see the "documentFormatting" section of L{config.configSpec}
		reportFormattingOptions = (
			"reportFontName",
			"reportFontSize",
			"fontAttributeReporting",
			"reportSuperscriptsAndSubscripts",
			"reportSmallCaps",
			"reportHighlight",
			"reportColor",
			"reportStyle",
			"reportAlignment",
			"reportSpellingErrors2",
			"reportLineIndentation",
			"reportParagraphIndentation",
			"reportLineSpacing",
			"reportCellBorders",
		)

		# Create a dictionary to replace the config section that would normally be
		# passed to getFormatFieldsSpeech / getFormatFieldsBraille
		formatConfig = dict()  # noqa: C408
		from config import conf

		for i in conf["documentFormatting"]:
			formatConfig[i] = i in reportFormattingOptions

		textList = []
		# First, fetch indentation.
		line = info.copy()
		line.expand(textInfos.UNIT_LINE)
		indentation, content = speech.splitTextIndentation(line.text)  # noqa: RUF059
		if indentation:
			textList.extend(speech.getIndentationSpeech(indentation, formatConfig))

		info = info.copy()
		info.expand(textInfos.UNIT_CHARACTER)
		formatField = textInfos.FormatField()
		for field in info.getTextWithFields(formatConfig):
			if isinstance(field, textInfos.FieldCommand) and isinstance(field.field, textInfos.FormatField):
				formatField.update(field.field)

		if not browseable:
			if formatField:
				sequence = info.getFormatFieldSpeech(formatField, formatConfig=formatConfig)
				textList.extend(sequence)

			if not textList:
				# Translators: Reported when trying to obtain formatting information (such as font name, indentation and so on) but there is no formatting information for the text under cursor.
				ui.message(_("No formatting information"))
				return

			ui.message(" ".join(textList))
		else:
			if formatField:
				sequence = info.getFormatFieldSpeech(formatField, formatConfig=formatConfig)
				textList.extend(sequence)

			if not textList:
				# Translators: Reported when trying to obtain formatting information (such as font name, indentation and so on) but there is no formatting information for the text under cursor.
				ui.message(_("No formatting information"))
				return

			# browseable message only supports a string, remove commands:
			message = "\n".join(stringItem for stringItem in textList if isinstance(stringItem, str))

			ui.browseableMessage(
				message,
				# Translators: title for formatting information dialog.
				_("Formatting"),
				copyButton=True,
				closeButton=True,
			)

	@staticmethod
	def _getTIAtCaret(
		fallbackToPOSITION_FIRST: bool = False,
		reportFailure: bool = True,
	) -> textInfos.TextInfo | None:
		# Returns text info at the caret position if there is a caret in the current control, None otherwise.
		# Note that if there is no caret this fact is announced in speech and braille
		# unless reportFailure is set to C{False}
		obj = api.getFocusObject()
		treeInterceptor = obj.treeInterceptor
		if (
			isinstance(treeInterceptor, treeInterceptorHandler.DocumentTreeInterceptor)
			and not treeInterceptor.passThrough
		):
			obj = treeInterceptor
		try:
			return obj.makeTextInfo(textInfos.POSITION_CARET)
		except NotImplementedError, RuntimeError:
			if fallbackToPOSITION_FIRST:
				return obj.makeTextInfo(textInfos.POSITION_FIRST)
			else:
				if reportFailure:
					# Translators: Reported when there is no caret.
					ui.message(_("No caret"))

	@script(
		# Translators: Input help mode message for report formatting command.
		description=_("Reports formatting info for the current review cursor position."),
		category=SCRCAT_TEXTREVIEW,
		speakOnDemand=True,
	)
	def script_reportFormattingAtReview(self, gesture):
		self._reportFormattingHelper(api.getReviewPosition(), False)

	@script(
		# Translators: Input help mode message for show formatting at review cursor command.
		description=_("Presents, in browse mode, formatting info for the current review cursor position."),
		category=SCRCAT_TEXTREVIEW,
	)
	def script_showFormattingAtReview(self, gesture):
		self._reportFormattingHelper(api.getReviewPosition(), True)

	@script(
		description=_(
			# Translators: Input help mode message for report formatting command.
			"Reports formatting info for the current review cursor position."
			" If pressed twice, presents the information in browse mode",
		),
		category=SCRCAT_TEXTREVIEW,
		gesture="kb:NVDA+shift+f",
		speakOnDemand=True,
	)
	def script_reportFormatting(self, gesture):
		repeats = getLastScriptRepeatCount()
		if repeats == 0:
			self.script_reportFormattingAtReview(gesture)
		elif repeats == 1:
			self.script_showFormattingAtReview(gesture)

	@script(
		# Translators: Input help mode message for report formatting at caret command.
		description=_("Reports formatting info for the text under the caret."),
		category=SCRCAT_SYSTEMCARET,
		speakOnDemand=True,
	)
	def script_reportFormattingAtCaret(self, gesture):
		self._reportFormattingHelper(self._getTIAtCaret(True), False)

	@script(
		# Translators: Input help mode message for show formatting at caret position command.
		description=_("Presents, in browse mode, formatting info for the text under the caret."),
		category=SCRCAT_SYSTEMCARET,
	)
	def script_showFormattingAtCaret(self, gesture):
		self._reportFormattingHelper(self._getTIAtCaret(True), True)

	@script(
		description=_(
			# Translators: Input help mode message for report formatting at caret command.
			"Reports formatting info for the text under the caret."
			" If pressed twice, presents the information in browse mode",
		),
		category=SCRCAT_SYSTEMCARET,
		gesture="kb:NVDA+f",
		speakOnDemand=True,
	)
	def script_reportOrShowFormattingAtCaret(self, gesture):
		repeats = getLastScriptRepeatCount()
		if repeats == 0:
			self.script_reportFormattingAtCaret(gesture)
		elif repeats == 1:
			self.script_showFormattingAtCaret(gesture)

	def _getNvdaObjWithAnnotationUnderCaret(self) -> NVDAObject | None:
		"""If it has an annotation, get the NVDA object for the single character under the caret or the object
		with system focus.
		@note: It is tempting to try to report any annotation details that exists in the range formed by prior
			and current location. This would be a new paradigm in NVDA, and may feel natural when moving by line
			to be able to more quickly have the 'details' reported. However, there may be more than one 'details
			relation' in that range, and we don't yet have a way for the user to select which one to report.
			For now, we minimise this risk by only reporting details at the current location.
		"""
		_isDebugLogCatEnabled = bool(config.conf["debugLog"]["annotations"])
		try:
			# Common cases use Caret Position: vbuf available or object supports text range
			# Eg editable text, or regular web content
			# Firefox and Chromium support this even in a button within a role=application.
			caret: textInfos.TextInfo = api.getCaretPosition()
		except RuntimeError:
			log.debugWarning("Unable to get the caret position.", exc_info=True)
		else:
			caret.expand(textInfos.UNIT_CHARACTER)
			objAtStart: NVDAObject = caret.NVDAObjectAtStart
			if _isDebugLogCatEnabled:
				log.debug(f"Trying with nvdaObject : {objAtStart}")
			if objAtStart.annotations:
				if _isDebugLogCatEnabled:
					log.debug("NVDAObjectAtStart of caret has details")
				return objAtStart

		focus: NVDAObject = api.getFocusObject()
		if focus:
			# If fetching from the caret position fails, try via the focus object
			# This case is to support where there is no virtual buffer or text interface and a caret position can
			# not be fetched.
			# There may still be an object with focus that has details.
			if _isDebugLogCatEnabled:
				log.debug(f"Trying focus object: {focus}")

			if focus.annotations:
				if _isDebugLogCatEnabled:
					log.debug("focus object has details, able to proceed")
				return focus

		if _isDebugLogCatEnabled:
			log.debug("no details annotation found")
		return None

	_annotationNav = _AnnotationNavigation()

	@script(
		gesture="kb:NVDA+d",
		description=_(
			# Translators: the description for the reportDetailsSummary script.
			"Report summary of any annotation details at the system caret.",
		),
		category=SCRCAT_SYSTEMCARET,
		speakOnDemand=True,
	)
	def script_reportDetailsSummary(self, gesture: inputCore.InputGesture):
		"""Report the annotation details summary for the single character under the caret or the object with
		system focus.
		@note: It is tempting to try to report any annotation details that exists in the range formed by prior
			and current location. This would be a new paradigm in NVDA, and may feel natural when moving by line
			to be able to more quickly have the 'details' reported. However, there may be more than one 'details
			relation' in that range, and we don't yet have a way for the user to select which one to report.
			For now, we minimise this risk by only reporting details at the current location.
		"""
		_isDebugLogCatEnabled = config.conf["debugLog"]["annotations"]
		objWithAnnotation = self._getNvdaObjWithAnnotationUnderCaret()
		if not objWithAnnotation or not objWithAnnotation.annotations:
			# Translators: message given when there is no annotation details for the reportDetailsSummary script.
			ui.message(_("No additional details"))
			return

		targets = objWithAnnotation.annotations.targets
		if _isDebugLogCatEnabled:
			log.debug(f"Number of targets: {len(targets)}")

		if 1 > len(targets):
			if _isDebugLogCatEnabled:
				log.debugWarning("Expected some annotation targets, none retrieved.")
			return

		if (
			self._annotationNav.lastReported
			and objWithAnnotation == self._annotationNav.lastReported.origin
			and None is not self._annotationNav.lastReported.indexOfLastReportedSummary
		):
			last = self._annotationNav.lastReported.indexOfLastReportedSummary
			indexOfNextTarget = (last + 1) % len(targets)
		else:
			if _isDebugLogCatEnabled:
				log.debug(
					f"No prior target summary reported: lastReported: {self._annotationNav.lastReported}",
				)
			if self._annotationNav.lastReported and _isDebugLogCatEnabled:
				log.debug(
					f" objWithAnnotation == self._annotationNav.lastReported.origin: "
					f"{objWithAnnotation == self._annotationNav.lastReported.origin}"
					f" self._annotationNav.lastReported.indexOfLastReportedSummary: "
					f"{self._annotationNav.lastReported.indexOfLastReportedSummary}",
				)
			indexOfNextTarget = 0

		targetToReport = targets[indexOfNextTarget]
		ui.message(targetToReport.summary)
		self._annotationNav.lastReported = _AnnotationNavigationNode(
			origin=objWithAnnotation,
			indexOfLastReportedSummary=indexOfNextTarget,
		)
		return

	@script(
		description=_(
			# Translators: Input help mode message for report current focus command.
			"Reports the object with focus. "
			"If pressed twice, spells the information. "
			"Pressing three times spells it using character descriptions.",
		),
		category=SCRCAT_FOCUS,
		gesture="kb:NVDA+tab",
		speakOnDemand=True,
	)
	def script_reportCurrentFocus(self, gesture: inputCore.InputGesture):
		focusObject = api.getFocusObject()
		if not isinstance(focusObject, NVDAObject):
			# Translators: Reported when:
			# 1. There is no focusable object e.g. cannot use tab and shift tab to move to controls.
			# 2. Trying to move focus to navigator object but there is no focus.
			ui.message(_("No focus"))
			return

		if objectBelowLockScreenAndWindowsIsLocked(focusObject):
			# This script is available on the lock screen via getSafeScripts, as such
			# ensure the focus object does not contain secure information
			# before announcing this object
			ui.message(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

		repeatCount = getLastScriptRepeatCount()
		if repeatCount == 0:
			speechList = speech.getObjectSpeech(focusObject, reason=controlTypes.OutputReason.QUERY)
			speech.speech.speak(speechList)
			text = " ".join(s for s in speechList if isinstance(s, str))
			braille.handler.message(text)
		else:
			speech.speakSpelling(focusObject.name, useCharacterDescriptions=repeatCount > 1)

	@staticmethod
	def _getStatusBarText(setReviewCursor: bool = False) -> str | None:
		"""Returns text of the current status bar and optionally sets review cursor to it.
		If no status bar has been found `None` is returned and this fact is announced in speech and braille.
		"""
		obj = api.getStatusBar()
		found = False
		if (
			obj
			# This script is available on the lock screen via getSafeScripts, as such
			# ensure the status bar does not contain secure information
			# before announcing this object
			and not objectBelowLockScreenAndWindowsIsLocked(obj)
		):
			text = api.getStatusBarText(obj)
			if setReviewCursor:  # noqa: SIM102
				if not api.setNavigatorObject(obj):
					return None
			found = True
		else:
			foreground = api.getForegroundObject()
			try:
				info = foreground.appModule.statusBarTextInfo
			except NotImplementedError:
				info = foreground.flatReviewPosition
				if info:
					info.expand(textInfos.UNIT_STORY)
					info.collapse(True)
					info.expand(textInfos.UNIT_LINE)
			if (
				info
				# This script is available on the lock screen via getSafeScripts, as such
				# ensure the status bar does not contain secure information
				# before announcing this object
				and not objectBelowLockScreenAndWindowsIsLocked(info.obj)
			):
				text = info.text
				info.collapse()
				if setReviewCursor:
					api.setReviewPosition(info)
				found = True
		if not found:
			# Translators: Reported when there is no status line for the current program or window.
			ui.message(_("No status line found"))
			return None
		# Ensure any text comes from objects that have been
		# checked with objectBelowLockScreenAndWindowsIsLocked
		return text

	@script(
		description=_(
			# Translators: Input help mode message for command which reads content of the status bar.
			"Reads the current application status bar.",
		),
		category=SCRCAT_FOCUS,
		speakOnDemand=True,
	)
	def script_readStatusLine(self, gesture):
		text = self._getStatusBarText()
		if text is None:
			return
		if not text.strip():
			# Translators: Reported when status line exist, but is empty.
			ui.message(_("no status bar information"))
		else:
			ui.message(text)

	@script(
		description=_(
			# Translators: Input help mode message for command which spells content of the status bar.
			"Spells the current application status bar.",
		),
		category=SCRCAT_FOCUS,
		speakOnDemand=True,
	)
	def script_spellStatusLine(self, gesture):
		text = self._getStatusBarText()
		if text is None:
			return
		if not text.strip():
			# Translators: Reported when status line exist, but is empty.
			ui.message(_("no status bar information"))
		else:
			speech.speakSpelling(text)

	@script(
		description=_(
			# Translators: Input help mode message for command which copies status bar content to the clipboard.
			"Copies content of the status bar  of current application to the clipboard.",
		),
		category=SCRCAT_FOCUS,
	)
	def script_copyStatusLine(self, gesture):
		text = self._getStatusBarText()
		if text is None:
			return
		if not text.strip():
			# Translators: Reported when user attempts to copy content of the empty status line.
			ui.message(_("Unable to copy status bar content to clipboard"))
		else:
			api.copyToClip(text, notify=True)

	@script(
		description=_(
			# Translators: Input help mode message for Command which moves review cursor to the status bar.
			"Reads the current application status bar and moves navigator object into it.",
		),
		category=SCRCAT_OBJECTNAVIGATION,
	)
	def script_reviewCursorToStatusLine(self, gesture):
		text = self._getStatusBarText(setReviewCursor=True)
		if text is None:
			return
		if not text.strip():
			# Translators: Reported when status line exist, but is empty.
			ui.message(_("no status bar information"))
		else:
			ui.message(text)

	@script(
		description=_(
			# Translators: Input help mode message for report status line text command.
			"Reads the current application status bar. "
			"If pressed twice, spells the information. "
			"If pressed three times, copies the status bar to the clipboard",
		),
		category=SCRCAT_FOCUS,
		gestures=("kb(desktop):NVDA+end", "kb(laptop):NVDA+shift+end"),
		speakOnDemand=True,
	)
	def script_reportStatusLine(self, gesture):
		text = self._getStatusBarText()
		if text is None:
			return
		repeats = getLastScriptRepeatCount()
		if repeats == 0:
			self.script_readStatusLine(gesture)
		elif repeats == 1:
			self.script_spellStatusLine(gesture)
		else:
			self.script_copyStatusLine(gesture)

	@script(
		description=_(
			# Translators: Description for a keyboard command which reports the
			# accelerator key of the currently focused object.
			"Reports the shortcut key of the currently focused object",
		),
		category=SCRCAT_FOCUS,
		gestures=("kb:shift+numpad2", "kb(laptop):NVDA+control+shift+."),
		speakOnDemand=True,
	)
	def script_reportFocusObjectAccelerator(self, gesture: inputCore.InputGesture) -> None:
		obj = api.getFocusObject()
		if obj.keyboardShortcut:
			shortcut = obj.keyboardShortcut
			shortcutKeys.speakKeyboardShortcuts(shortcut)
			braille.handler.message(shortcut)
		else:
			# Translators: reported when a user requests the accelerator key
			# of the currently focused object, but there is none set.
			ui.message(_("No shortcut key"))

	@script(
		# Translators: Input help mode message for toggle mouse tracking command.
		description=_("Toggles the reporting of information as the mouse moves"),
		category=SCRCAT_MOUSE,
		gesture="kb:NVDA+m",
	)
	def script_toggleMouseTracking(self, gesture):
		if config.conf["mouse"]["enableMouseTracking"]:
			# Translators: presented when the mouse tracking is toggled.
			state = _("Mouse tracking off")
			config.conf["mouse"]["enableMouseTracking"] = False
		else:
			# Translators: presented when the mouse tracking is toggled.
			state = _("Mouse tracking on")
			config.conf["mouse"]["enableMouseTracking"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle mouse audio coordinates command.
		description=_("Toggles beeps that report mouse coordinates as the mouse moves"),
		category=SCRCAT_MOUSE,
	)
	def script_toggleMouseAudioCoordinates(self, gesture: inputCore.InputGesture):
		# Translators: Reported when mouse audio coordinates are toggled on.
		enabledMsg = _("Mouse audio coordinates on")
		# Translators: Reported when mouse audio coordinates are toggled off.
		disabledMsg = _("Mouse audio coordinates off")
		toggleBooleanValue(
			configSection="mouse",
			configKey="audioCoordinatesOnMouseMove",
			enabledMsg=enabledMsg,
			disabledMsg=disabledMsg,
		)

	@script(
		# Translators: Input help mode message for toggle mouse text unit resolution command.
		description=_("Toggles how much text will be spoken when the mouse moves"),
		category=SCRCAT_MOUSE,
	)
	def script_toggleMouseTextResolution(self, gesture):
		values = textInfos.MOUSE_TEXT_RESOLUTION_UNITS
		labels = [textInfos.unitLabels[x] for x in values]
		try:
			index = values.index(config.conf["mouse"]["mouseTextUnit"])
		except ValueError:
			log.debugWarning("Couldn't get current mouse text resolution setting", exc_info=True)
			default = config.conf.getConfigValidation(("mouse", "mouseTextUnit")).default
			index = values.index(default)
		newIndex = (index + 1) % len(values)
		config.conf["mouse"]["mouseTextUnit"] = values[newIndex]
		# Translators: Reports the new state of the mouse text unit resolution:.
		# %s will be replaced with the new label.
		# For example, the full message might be "Mouse text unit resolution character"
		ui.message(_("Mouse text unit resolution %s") % labels[newIndex])

	@script(
		description=_(
			# Translators: Input help mode message for report title bar command.
			"Reports the title of the current application or foreground window. "
			"If pressed twice, spells the title. "
			"If pressed three times, copies the title to the clipboard",
		),
		category=SCRCAT_FOCUS,
		gesture="kb:NVDA+t",
		speakOnDemand=True,
	)
	def script_title(self, gesture: inputCore.InputGesture):
		obj = api.getForegroundObject()
		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the title does not contain secure information
		# before announcing this object
		if objectBelowLockScreenAndWindowsIsLocked(obj):
			ui.message(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return
		title = obj.name
		if not isinstance(title, str) or not title or title.isspace():
			title = obj.appModule.appName if obj.appModule else None
			if not isinstance(title, str) or not title or title.isspace():
				# Translators: Reported when there is no title text for current program or window.
				title = _("No title")
		repeatCount = getLastScriptRepeatCount()
		if repeatCount == 0:
			ui.message(title)
		elif repeatCount == 1:
			speech.speakSpelling(title)
		else:
			api.copyToClip(title, notify=True)

	@script(
		# Translators: Input help mode message for read foreground object command (usually the foreground window).
		description=_("Reads all controls in the active window"),
		category=SCRCAT_FOCUS,
		gesture="kb:NVDA+b",
		speakOnDemand=True,
	)
	def script_speakForeground(self, gesture):
		obj = api.getForegroundObject()
		if obj:
			sayAll.SayAllHandler.readObjects(obj, startedFromScript=True)

	@script(
		gesture="kb(desktop):NVDA+control+f2",
	)
	def script_test_navigatorDisplayModelText(self, gesture):
		obj = api.getNavigatorObject()
		text = obj.displayText
		speech.speakMessage(text)
		log.info(text)

	@script(
		description=_(
			# Translators: GUI development tool, to get information about the components used in the NVDA GUI
			"Opens the WX GUI inspection tool. Used to get more information about the state of GUI components.",
		),
		category=SCRCAT_TOOLS,
	)
	@gui.blockAction.when(gui.blockAction.Context.SECURE_MODE)
	def script_startWxInspectionTool(self, gesture):
		import wx.lib.inspection

		wx.lib.inspection.InspectionTool().Show()

	@script(
		description=_(
			# Translators: Input help mode message for developer info for current navigator object command,
			# used by developers to examine technical info on navigator object.
			# This command also serves as a shortcut to open NVDA log viewer.
			"Logs information about the current navigator object which is useful to developers "
			"and activates the log viewer so the information can be examined.",
		),
		category=SCRCAT_TOOLS,
		gesture="kb:NVDA+f1",
	)
	@gui.blockAction.when(gui.blockAction.Context.SECURE_MODE)
	def script_navigatorObject_devInfo(self, gesture):
		if log.getEffectiveLevel() == Logger.OFF:
			from gui import logViewer

			logViewer.activate()
			return
		obj = api.getNavigatorObject()
		if hasattr(obj, "devInfo"):
			log.info(
				"Developer info for navigator object:\n%s" % "\n".join(obj.devInfo),  # noqa: UP031
				activateLogViewer=True,
			)
		else:
			log.info("No developer info for navigator object", activateLogViewer=True)

	@script(
		description=_(
			# Translators: Input help mode message for a command to delimit then
			# copy a fragment of the log to clipboard
			"Mark the current end of the log as the start of the fragment to be"
			" copied to clipboard by pressing again.",
		),
		category=SCRCAT_TOOLS,
		gesture="kb:NVDA+control+shift+f1",
	)
	@gui.blockAction.when(gui.blockAction.Context.SECURE_MODE)
	def script_log_markStartThenCopy(self, gesture):
		if log.fragmentStart is None:
			if log.markFragmentStart():
				# Translators: Message when marking the start of a fragment of the log file for later copy
				# to clipboard
				ui.message(_("Log fragment start position marked, press again to copy to clipboard"))
			else:
				# Translators: Message when failed to mark the start of a
				# fragment of the log file for later copy to clipboard
				ui.message(_("Unable to mark log position"))
			return
		text = log.getFragment()
		if not text:
			# Translators: Message when attempting to copy an empty fragment of the log file
			ui.message(_("No new log entry to copy"))
			return
		if api.copyToClip(text):
			# Translators: Message when a fragment of the log file has been
			# copied to clipboard
			ui.message(_("Log fragment copied to clipboard"))
		else:
			# Translators: Presented when unable to copy to the clipboard because of an error.
			ui.message(_("Unable to copy"))

	@script(
		# Translators: Input help mode message for Open user configuration directory command.
		description=_("Opens NVDA configuration directory for the current user."),
		category=SCRCAT_TOOLS,
	)
	@gui.blockAction.when(gui.blockAction.Context.SECURE_MODE)
	def script_openUserConfigurationDirectory(self, gesture):
		systemUtils.openUserConfigurationDirectory()

	@script(
		description=_(
			# Translators: Input help mode message for toggle progress bar output command.
			"Toggles between beeps, speech, beeps and speech, and off, for reporting progress bar updates",
		),
		category=SCRCAT_SPEECH,
		gesture="kb:NVDA+u",
	)
	def script_toggleProgressBarOutput(self, gesture):
		outputMode = config.conf["presentation"]["progressBarUpdates"]["progressBarOutputMode"]
		if outputMode == "both":
			outputMode = "off"
			# Translators: A mode where no progress bar updates are given.
			ui.message(_("No progress bar updates"))
		elif outputMode == "off":
			outputMode = "speak"
			# Translators: A mode where progress bar updates will be spoken.
			ui.message(_("Speak progress bar updates"))
		elif outputMode == "speak":
			outputMode = "beep"
			# Translators: A mode where beeps will indicate progress bar updates (beeps rise in pitch as progress bar updates).
			ui.message(_("Beep for progress bar updates"))
		else:
			outputMode = "both"
			# Translators: A mode where both speech and beeps will indicate progress bar updates.
			ui.message(_("Beep and speak progress bar updates"))
		config.conf["presentation"]["progressBarUpdates"]["progressBarOutputMode"] = outputMode

	@script(
		description=_(
			# Translators: Input help mode message for toggle dynamic content changes command.
			"Toggles on and off the reporting of dynamic content changes, "
			"such as new text in dos console windows",
		),
		category=SCRCAT_SPEECH,
		gesture="kb:NVDA+5",
	)
	def script_toggleReportDynamicContentChanges(self, gesture):
		if config.conf["presentation"]["reportDynamicContentChanges"]:
			# Translators: presented when the present dynamic changes is toggled.
			state = _("report dynamic content changes off")
			config.conf["presentation"]["reportDynamicContentChanges"] = False
		else:
			# Translators: presented when the present dynamic changes is toggled.
			state = _("report dynamic content changes on")
			config.conf["presentation"]["reportDynamicContentChanges"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle caret moves review cursor command.
		description=_("Toggles on and off the movement of the review cursor due to the caret moving."),
		category=SCRCAT_TEXTREVIEW,
		gesture="kb:NVDA+6",
	)
	def script_toggleCaretMovesReviewCursor(self, gesture):
		if config.conf["reviewCursor"]["followCaret"]:
			# Translators: presented when toggled.
			state = _("caret moves review cursor off")
			config.conf["reviewCursor"]["followCaret"] = False
		else:
			# Translators: presented when toggled.
			state = _("caret moves review cursor on")
			config.conf["reviewCursor"]["followCaret"] = True
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle focus moves navigator object command.
		description=_("Toggles on and off the movement of the navigator object due to focus changes"),
		category=SCRCAT_OBJECTNAVIGATION,
		gesture="kb:NVDA+7",
	)
	def script_toggleFocusMovesNavigatorObject(self, gesture):
		if config.conf["reviewCursor"]["followFocus"]:
			# Translators: presented when toggled.
			state = _("focus moves navigator object off")
			config.conf["reviewCursor"]["followFocus"] = False
		else:
			# Translators: presented when toggled.
			state = _("focus moves navigator object on")
			config.conf["reviewCursor"]["followFocus"] = True
		ui.message(state)

	# added by Rui Batista<ruiandrebatista@gmail.com> to implement a battery status script
	@script(
		# Translators: Input help mode message for report battery status command.
		description=_("Reports battery status and time remaining if AC is not plugged in"),
		category=SCRCAT_SYSTEM,
		gesture="kb:NVDA+shift+b",
		speakOnDemand=True,
	)
	def script_say_battery_status(self, gesture: inputCore.InputGesture) -> None:
		reportCurrentBatteryStatus()

	@script(
		description=_(
			# Translators: Input help mode message for pass next key through command.
			"The next key that is pressed will not be handled at all by NVDA, "
			"it will be passed directly through to Windows.",
		),
		category=SCRCAT_INPUT,
		gesture="kb:NVDA+f2",
	)
	def script_passNextKeyThrough(self, gesture):
		keyboardHandler.passNextKeyThrough()
		# Translators: Spoken to indicate that the next key press will be sent straight to the current program as though NVDA is not running.
		ui.message(_("Pass next key through"))

	@script(
		description=_(
			# Translators: Input help mode message for report current program name and app module name command.
			"Speaks the filename of the active application along with the name of the currently loaded appModule",
		),
		category=SCRCAT_TOOLS,
		gesture="kb:NVDA+control+f1",
		speakOnDemand=True,
	)
	def script_reportAppModuleInfo(self, gesture):
		focus = api.getFocusObject()
		message = ""
		mod = focus.appModule
		if isinstance(mod, appModuleHandler.AppModule) and type(mod) is not appModuleHandler.AppModule:
			# Translators: Indicates the name of the appModule for the current program (example output: explorer module is loaded).
			# This message will not be presented if there is no module for the current program.
			message = _(" %s module is loaded. ") % mod.appModuleName.split(".")[0]
		appName = appModuleHandler.getAppNameFromProcessID(focus.processID, True)
		# Translators: Indicates the name of the current program (example output: explorer.exe is currently running).
		# Note that it does not give friendly name such as Windows Explorer; it presents the file name of the current application.
		# For example, the complete message for Windows explorer is: "explorer module is loaded. Explorer.exe is currenty running."
		message += _(" %s is currently running.") % appName
		ui.message(message)

	@script(
		# Translators: Input help mode message for go to general settings command.
		description=_("Shows NVDA's general settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+g",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateGeneralSettingsDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onGeneralSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to select synthesizer command.
		description=_("Shows the NVDA synthesizer selection dialog"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+s",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateSynthesizerDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onSelectSynthesizerCommand, None)

	@script(
		# Translators: Input help mode message for go to speech settings command.
		description=_("Shows NVDA's speech settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+v",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateVoiceDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onSpeechSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to select braille display command.
		description=_("Shows the NVDA braille display selection dialog"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+a",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateBrailleDisplayDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onSelectBrailleDisplayCommand, None)

	@script(
		# Translators: Input help mode message for go to braille settings command.
		description=_("Shows NVDA's braille settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateBrailleSettingsDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onBrailleSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to audio settings command.
		description=_("Shows NVDA's audio settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+u",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateAudioSettingsDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onAudioSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to privacy and security settings command.
		description=_("Shows NVDA's privacy and security settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activatePrivacyAndSecuritySettings(self, gesture: inputCore.InputGesture) -> None:
		wx.CallAfter(gui.mainFrame.onPrivacyAndSecuritySettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to vision settings command.
		description=_("Shows NVDA's vision settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateVisionSettingsDialog(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onVisionSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to keyboard settings command.
		description=_("Shows NVDA's keyboard settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+k",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateKeyboardSettingsDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onKeyboardSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to mouse settings command.
		description=_("Shows NVDA's mouse settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+m",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateMouseSettingsDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onMouseSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to review cursor settings command.
		description=_("Shows NVDA's review cursor settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateReviewCursorDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onReviewCursorCommand, None)

	@script(
		# Translators: Input help mode message for go to input composition settings command.
		description=_("Shows NVDA's input composition settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateInputCompositionDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onInputCompositionCommand, None)

	@script(
		# Translators: Input help mode message for go to object presentation settings command.
		description=_("Shows NVDA's object presentation settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+o",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateObjectPresentationDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onObjectPresentationCommand, None)

	@script(
		# Translators: Input help mode message for go to browse mode settings command.
		description=_("Shows NVDA's browse mode settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+b",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateBrowseModeDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onBrowseModeCommand, None)

	@script(
		# Translators: Input help mode message for go to document formatting settings command.
		description=_("Shows NVDA's document formatting settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+d",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateDocumentFormattingDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onDocumentFormattingCommand, None)

	@script(
		# Translators: Input help mode message for go to document navigation settings command.
		description=_("Shows NVDA's document navigation settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateDocumentNavigationDialog(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onDocumentNavigationSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to Math settings command.
		description=_("Shows NVDA's math settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateMathSettings(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onMathSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to Remote Access settings command.
		description=pgettext("remote", "Shows the Remote Access settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateRemoteAccessSettings(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onRemoteAccessSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to Add-on Store settings command.
		description=_("Shows NVDA's Add-on Store settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateAddonStoreSettings(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onAddonStoreSettingsCommand, None)

	@script(
		# Translators: Input help mode message for go to Windows OCR settings command.
		description=_("Shows NVDA's Windows OCR settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateWindowsOCRSettings(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onUwpOcrCommand, None)

	@script(
		# Translators: Input help mode message for go to Advanced settings command.
		description=_("Shows NVDA's Advanced settings"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateAdvancedSettings(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onAdvancedSettingsCommand, None)

	@script(
		# Translators: Input help mode message for opening default dictionary dialog.
		description=_("Shows the NVDA default dictionary dialog"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateDefaultDictionaryDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onDefaultDictionaryCommand, None)

	@script(
		# Translators: Input help mode message for opening voice-specific dictionary dialog.
		description=_("Shows the NVDA voice-specific dictionary dialog"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateVoiceDictionaryDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onVoiceDictionaryCommand, None)

	@script(
		# Translators: Input help mode message for opening temporary dictionary.
		description=_("Shows the NVDA temporary dictionary dialog"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateTemporaryDictionaryDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onTemporaryDictionaryCommand, None)

	@script(
		# Translators: Input help mode message for go to punctuation/symbol pronunciation dialog.
		description=_("Shows the NVDA symbol pronunciation dialog"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateSpeechSymbolsDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onSpeechSymbolsCommand, None)

	@script(
		# Translators: Input help mode message for go to input gestures dialog command.
		description=_("Shows the NVDA input gestures dialog"),
		category=SCRCAT_CONFIG,
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateInputGesturesDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onInputGesturesCommand, None)

	@script(
		# Translators: Input help mode message for go to magnifier settings command.
		description=_("Shows NVDA's magnifier settings"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+w",
	)
	@gui.blockAction.when(gui.blockAction.Context.MODAL_DIALOG_OPEN)
	def script_activateMagnifierSettingsDialog(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onMagnifierSettingsCommand, None)

	@script(
		# Translators: Input help mode message for the report current configuration profile command.
		description=_("Reports the name of the current NVDA configuration profile"),
		category=SCRCAT_CONFIG,
		speakOnDemand=True,
	)
	def script_reportActiveConfigurationProfile(self, gesture):
		activeProfileName = config.conf.profiles[-1].name

		if not activeProfileName:
			# Translators: Message announced when the command to report the current configuration profile and
			# the default configuration profile is active.
			activeProfileMessage = _("normal configuration profile active")
		else:
			# Translators: Message announced when the command to report the current configuration profile
			# is active. The placeholder '{profilename}' is replaced with the name of the current active profile.
			activeProfileMessage = _("{profileName} configuration profile active").format(
				profileName=activeProfileName,
			)
		ui.message(activeProfileMessage)

	@script(
		# Translators: Input help mode message for save current configuration command.
		description=_("Saves the current NVDA configuration"),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+c",
	)
	def script_saveConfiguration(self, gesture):
		wx.CallAfter(gui.mainFrame.onSaveConfigurationCommand, None)

	@script(
		description=_(
			# Translators: Input help mode message for apply last saved or default settings command.
			"Pressing once reverts the current configuration to the most recently saved state."
			" Pressing three times resets to factory defaults.",
		),
		category=SCRCAT_CONFIG,
		gesture="kb:NVDA+control+r",
	)
	def script_revertConfiguration(self, gesture):
		scriptCount = getLastScriptRepeatCount()
		if scriptCount == 0:
			gui.mainFrame.onRevertToSavedConfigurationCommand(None)
		elif scriptCount == 2:
			gui.mainFrame.onRevertToDefaultConfigurationCommand(None)

	@script(
		# Translators: Input help mode message for activate python console command.
		description=_("Activates the NVDA Python Console, primarily useful for development"),
		category=SCRCAT_TOOLS,
		gesture="kb:NVDA+control+z",
	)
	@gui.blockAction.when(
		gui.blockAction.Context.SECURE_MODE,
	)
	def script_activatePythonConsole(self, gesture):
		import pythonConsole

		if not pythonConsole.consoleUI:
			pythonConsole.initialize()
		# Take a snapshot of the vars before opening the window. Once the python console window is opened calls
		# to the 'api' module will refer to this new focus.
		pythonConsole.consoleUI.console.updateNamespaceSnapshotVars()
		pythonConsole.activate()

	@script(
		# Translators: Input help mode message to activate Add-on Store command.
		description=_("Activates the Add-on Store to browse and manage add-on packages for NVDA"),
		category=SCRCAT_TOOLS,
	)
	def script_activateAddonsManager(self, gesture: inputCore.InputGesture):
		wx.CallAfter(gui.mainFrame.onAddonStoreCommand, None)

	@script(
		description=_(
			# Translators: Input help mode message for toggle speech viewer command.
			"Toggles the NVDA Speech viewer, "
			"a floating window that allows you to view all the text that NVDA is currently speaking",
		),
		category=SCRCAT_TOOLS,
	)
	@gui.blockAction.when(gui.blockAction.Context.SECURE_MODE)
	def script_toggleSpeechViewer(self, gesture: inputCore.InputGesture):
		if gui.speechViewer.isActive:
			# Translators: The message announced when disabling speech viewer.
			state = _("speech viewer disabled")
			gui.speechViewer.deactivate()
			gui.mainFrame.sysTrayIcon.menu_tools_toggleSpeechViewer.Check(False)
		else:
			# Translators: The message announced when enabling speech viewer.
			state = _("speech viewer enabled")
			gui.speechViewer.activate()
			gui.mainFrame.sysTrayIcon.menu_tools_toggleSpeechViewer.Check(True)
		ui.message(state)

	@script(
		description=_(
			# Translators: Input help mode message for toggle Braille viewer command.
			"Toggles the NVDA Braille viewer, a floating window that allows you to view braille output, "
			"and the text equivalent for each braille character",
		),
		category=SCRCAT_TOOLS,
	)
	@gui.blockAction.when(gui.blockAction.Context.SECURE_MODE)
	def script_toggleBrailleViewer(self, gesture: inputCore.InputGesture):
		import brailleViewer

		if brailleViewer.isBrailleViewerActive():
			# Translators: The message announced when disabling braille viewer.
			state = _("Braille viewer disabled")
			brailleViewer.destroyBrailleViewer()
			gui.mainFrame.sysTrayIcon.menu_tools_toggleBrailleViewer.Check(False)
		else:
			# Translators: The message announced when enabling Braille viewer.
			state = _("Braille viewer enabled")
			brailleViewer.createBrailleViewerTool()
			gui.mainFrame.sysTrayIcon.menu_tools_toggleBrailleViewer.Check(True)
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle braille tether to command
		# (tethered means connected to or follows).
		description=_("Toggle tethering of braille between the focus and the review position"),
		category=SCRCAT_BRAILLE,
		gesture="kb:NVDA+control+t",
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_braille_toggleTether(self, gesture):
		values = [x.value for x in TetherTo]
		index = values.index(config.conf["braille"]["tetherTo"])
		newIndex = (index + 1) % len(values)
		newTetherChoice = values[newIndex]
		if newTetherChoice == TetherTo.AUTO.value:
			config.conf["braille"]["tetherTo"] = TetherTo.AUTO.value
		else:
			braille.handler.setTether(newTetherChoice, auto=False)
			if newTetherChoice == TetherTo.REVIEW.value:
				braille.handler.handleReviewMove(shouldAutoTether=False)
			else:
				braille.handler.handleGainFocus(api.getFocusObject(), shouldAutoTether=False)
		# Translators: Reports which position braille is tethered to
		# (braille can be tethered automatically or to either focus or review position).
		ui.message(_("Braille tethered %s") % TetherTo(newTetherChoice).displayString)

	@script(
		# Translators: Input help mode message for toggle braille mode command
		description=_("Toggles braille mode"),
		category=SCRCAT_BRAILLE,
		gesture="kb:NVDA+alt+t",
	)
	def script_toggleBrailleMode(self, gesture: inputCore.InputGesture):
		curMode = BrailleMode(config.conf["braille"]["mode"])
		modeList = list(BrailleMode)
		index = modeList.index(curMode)
		index = index + 1 if not index == len(modeList) - 1 else 0  # noqa: SIM201
		newMode = modeList[index]
		config.conf["braille"]["mode"] = newMode.value
		if braille.handler.buffer == braille.handler.messageBuffer:
			braille.handler._dismissMessage()
		braille.handler.mainBuffer.clear()
		# Translators: The message reported when switching braille modes
		ui.message(_("Braille mode {brailleMode}").format(brailleMode=newMode.displayString))
		if newMode == BrailleMode.SPEECH_OUTPUT:
			return
		if braille.handler.getTether() == TetherTo.REVIEW.value:
			braille.handler.handleReviewMove(shouldAutoTether=braille.handler.shouldAutoTether)
			return
		braille.handler.handleGainFocus(api.getFocusObject())

	@script(
		# Translators: Input help mode message for cycle through
		# braille move system caret when routing review cursor command.
		description=_("Cycle through the braille move system caret when routing review cursor states"),
		category=SCRCAT_BRAILLE,
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_braille_cycleReviewRoutingMovesSystemCaret(self, gesture: inputCore.InputGesture) -> None:
		# If braille is not tethered to focus, set next state of
		# braille Move system caret when routing review cursor.
		if TetherTo.FOCUS.value == config.conf["braille"]["tetherTo"]:
			ui.message(
				# Translators: Reported when action is unavailable because braille tether is to focus.
				_("Action unavailable. Braille is tethered to focus"),
			)
			return
		featureFlag: FeatureFlag = config.conf["braille"]["reviewRoutingMovesSystemCaret"]
		reviewRoutingMovesSystemCaretFlag = featureFlag.enumClassType
		values = [x.value for x in reviewRoutingMovesSystemCaretFlag]
		currentValue = featureFlag.value.value
		nextValueIndex = (currentValue % len(values)) + 1
		nextName: str = reviewRoutingMovesSystemCaretFlag(nextValueIndex).name
		config.conf["braille"]["reviewRoutingMovesSystemCaret"] = nextName
		featureFlag = config.conf["braille"]["reviewRoutingMovesSystemCaret"]
		if featureFlag.isDefault():
			msg = (
				_(
					# Translators: Used when reporting braille move system caret when routing review cursor
					# state (default behavior).
					"Braille move system caret when routing review cursor default (%s)",
				)
				% featureFlag.behaviorOfDefault.displayString
			)
		else:
			msg = (
				_(
					# Translators: Used when reporting braille move system caret when routing review cursor state.
					"Braille move system caret when routing review cursor %s",
				)
				% reviewRoutingMovesSystemCaretFlag[nextName].displayString
			)
		ui.message(msg)

	@script(
		# Translators: Input help mode message for toggle braille focus context presentation command.
		description=_("Toggle the way context information is presented in braille"),
		category=SCRCAT_BRAILLE,
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_braille_toggleFocusContextPresentation(self, gesture):
		values = [x[0] for x in braille.constants.focusContextPresentations]
		labels = [x[1] for x in braille.constants.focusContextPresentations]
		try:
			index = values.index(config.conf["braille"]["focusContextPresentation"])
		except:  # noqa: E722
			index = 0
		newIndex = (index + 1) % len(values)
		config.conf["braille"]["focusContextPresentation"] = values[newIndex]
		braille.regions.focus.invalidateCachedFocusAncestors(0)
		braille.handler.handleGainFocus(api.getFocusObject())
		# Translators: Reports the new state of braille focus context presentation.
		# %s will be replaced with the context presentation setting.
		# For example, the full message might be "Braille focus context presentation: fill display for context changes"
		ui.message(_("Braille focus context presentation: %s") % labels[newIndex].lower())

	@script(
		# Translators: Input help mode message for toggle braille cursor command.
		description=_("Toggle the braille cursor on and off"),
		category=SCRCAT_BRAILLE,
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_braille_toggleShowCursor(self, gesture):
		if config.conf["braille"]["showCursor"]:
			# Translators: The message announced when toggling the braille cursor.
			state = _("Braille cursor off")
			config.conf["braille"]["showCursor"] = False
		else:
			# Translators: The message announced when toggling the braille cursor.
			state = _("Braille cursor on")
			config.conf["braille"]["showCursor"] = True
		# To hide or show cursor immediately on braille line
		braille.handler._updateDisplay()
		ui.message(state)

	@script(
		# Translators: Input help mode message for speak on routing command.
		description=_("Toggles speaking the character under the cursor when routing cursor in text"),
		category=SCRCAT_BRAILLE,
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_braille_toggleSpeakOnRouting(self, gesture):
		state = config.conf["braille"]["speakOnRouting"] = not config.conf["braille"]["speakOnRouting"]
		if state:
			# Translators: The message announced when toggling on speaking character when routing.
			state = _("Enabled speak character when routing cursor in text")
		else:
			# Translators: The message announced when toggling off speaking character when routing.
			state = _("Disabled speak character when routing cursor in text")
		ui.message(state)

	@script(
		# Translators: Input help mode message for toggle speaking when navigating by lines or paragraphs with braille.
		description=_("Toggles on and off speaking when navigating by lines or paragraph with braille"),
		category=SCRCAT_BRAILLE,
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_toggleSpeakingOnNavigatingByUnit(self, gesture: inputCore.InputGesture):
		toggleBooleanValue(
			configSection="braille",
			configKey="speakOnNavigatingByUnit",
			# Translators: The message announced when toggling the speaking on navigating by unit braille setting.
			enabledMsg=_("Speak when navigating by line or paragraph with braille on"),
			# Translators: The message announced when toggling the speaking on navigating by unit braille setting.
			disabledMsg=_("Speak when navigating by line or paragraph with braille off"),
		)

	@script(
		# Translators: Input help mode message for cycle braille cursor shape command.
		description=_("Cycle through the braille cursor shapes"),
		category=SCRCAT_BRAILLE,
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_braille_cycleCursorShape(self, gesture):
		if not config.conf["braille"]["showCursor"]:
			# Translators: A message reported when changing the braille cursor shape when the braille cursor is turned off.
			ui.message(_("Braille cursor is turned off"))
			return
		shapes = [s[0] for s in braille.constants.CURSOR_SHAPES]
		if braille.handler.getTether() == TetherTo.FOCUS.value:
			cursorShape = "cursorShapeFocus"
		else:
			cursorShape = "cursorShapeReview"
		try:
			index = shapes.index(config.conf["braille"][cursorShape]) + 1
		except:  # noqa: E722
			index = 1
		if index >= len(braille.constants.CURSOR_SHAPES):
			index = 0
		config.conf["braille"][cursorShape] = braille.constants.CURSOR_SHAPES[index][0]
		shapeMsg = braille.constants.CURSOR_SHAPES[index][1]
		# Translators: Reports which braille cursor shape is activated.
		ui.message(_("Braille cursor %s") % shapeMsg)

	@script(
		# Translators: Input help mode message for cycle through braille show messages command.
		description=_("Cycle through the braille show messages modes"),
		category=SCRCAT_BRAILLE,
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_braille_cycleShowMessages(self, gesture: inputCore.InputGesture) -> None:
		"""Set next state of braille show messages and reports it with ui.message."""
		values = [x.value for x in ShowMessages]
		index = values.index(config.conf["braille"]["showMessages"])
		newIndex = (index + 1) % len(values)
		newValue = values[newIndex]
		config.conf["braille"]["showMessages"] = newValue
		# Translators: Reports which show braille message mode is used
		# (disabled, timeout or indefinitely).
		msg = _("Braille show messages %s") % ShowMessages(newValue).displayString
		ui.message(msg)

	@script(
		# Translators: Input help mode message for cycle through braille show selection command.
		description=_("Cycle through the braille show selection states"),
		category=SCRCAT_BRAILLE,
	)
	@gui.blockAction.when(gui.blockAction.Context.BRAILLE_MODE_SPEECH_OUTPUT)
	def script_braille_cycleShowSelection(self, gesture: inputCore.InputGesture) -> None:
		"""Set next state of braille show selection and reports it with ui.message."""
		featureFlag: FeatureFlag = config.conf["braille"]["showSelection"]
		boolFlag: BoolFlag = featureFlag.enumClassType
		values = [x.value for x in boolFlag]
		currentValue = featureFlag.value.value
		nextValueIndex = (currentValue % len(values)) + 1
		nextName: str = boolFlag(nextValueIndex).name
		config.conf["braille"]["showSelection"] = nextName
		featureFlag = config.conf["braille"]["showSelection"]
		if featureFlag.isDefault():
			# Translators: Used when reporting braille show selection state
			# (default behavior).
			msg = _("Braille show selection default (%s)") % featureFlag.behaviorOfDefault.displayString
		else:
			# Translators: Reports which show braille selection state is used
			# (disabled or enabled).
			msg = _("Braille show selection %s") % BoolFlag[nextName].displayString
		# To hide or show selection immediately on braille line
		braille.handler.initialDisplay()
		ui.message(msg)

	@script(
		# Translators: Input help mode message for Braille Unicode normalization command.
		description=_("Cycle through the braille Unicode normalization states"),
		category=SCRCAT_BRAILLE,
	)
	def script_braille_cycleUnicodeNormalization(self, gesture: inputCore.InputGesture) -> None:
		featureFlag: FeatureFlag = config.conf["braille"]["unicodeNormalization"]
		boolFlag: BoolFlag = featureFlag.enumClassType
		values = [x.value for x in boolFlag]
		currentValue = featureFlag.value.value
		nextValueIndex = (currentValue % len(values)) + 1
		nextName: str = boolFlag(nextValueIndex).name
		config.conf["braille"]["unicodeNormalization"] = nextName
		featureFlag = config.conf["braille"]["unicodeNormalization"]
		if featureFlag.isDefault():
			# Translators: Used when reporting braille Unicode normalization state
			# (default behavior).
			msg = _("Braille Unicode normalization default ({default})").format(
				default=featureFlag.behaviorOfDefault.displayString,
			)
		else:
			# Translators: Used when reporting braille Unicode normalization state
			# (disabled or enabled).
			msg = _("Braille Unicode normalization {state}").format(
				state=BoolFlag[nextName].displayString,
			)
		ui.message(msg)

	@script(
		description=_(
			# Translators: Input help mode message for report clipboard text command.
			"Reports the text on the Windows clipboard. "
			"Pressing twice spells this information. "
			"Pressing three times spells it using character descriptions.",
		),
		category=SCRCAT_SYSTEM,
		gesture="kb:NVDA+c",
		speakOnDemand=True,
	)
	def script_reportClipboardText(self, gesture):
		try:
			text = api.getClipData()
		except:  # noqa: E722
			text = None
		if not text or not isinstance(text, str) or text.isspace():
			# Translators: Presented when there is no text on the clipboard.
			ui.message(_("There is no text on the clipboard"))
			return
		textLength = len(text)
		if textLength < 1024:
			repeatCount = getLastScriptRepeatCount()
			if repeatCount == 0:
				ui.message(text)
			else:
				speech.speakSpelling(text, useCharacterDescriptions=repeatCount > 1)
		else:
			ui.message(
				ngettext(
					# Translators: If the number of characters on the clipboard is greater than about 1000, it reports this
					# message and gives number of characters on the clipboard.
					# Example output: The clipboard contains a large amount of text. It is 2300 characters long.
					"The clipboard contains a large amount of text. It is %s character long",
					"The clipboard contains a large amount of text. It is %s characters long",
					textLength,
				)
				% textLength,
			)

	@script(
		description=_(
			# Translators: Input help mode message for mark review cursor position for a select or copy command
			# (that is, marks the current review cursor position as the starting point for text to be selected).
			"Marks the current position of the review cursor as the start of text to be selected or copied",
		),
		category=SCRCAT_TEXTREVIEW,
		gesture="kb:NVDA+f9",
	)
	def script_review_markStartForCopy(self, gesture: inputCore.InputGesture) -> None:
		reviewPos = api.getReviewPosition()
		self._reviewCopyStartMarker = reviewPos.copy()
		self._reviewCopyStartMarkerObj = reviewPos.obj
		# We may be part way through a select, reset the copy range.
		self._reviewSelectThenCopyRange = None
		# Translators: Indicates start of review cursor text to be copied to clipboard.
		ui.message(_("Start marked"))

	@script(
		description=_(
			# Translators: Input help mode message for move review cursor to marked start position for a
			# select or copy command
			"Move the review cursor to the position marked as the start of text to be selected or copied",
		),
		category=SCRCAT_TEXTREVIEW,
		gesture="kb:NVDA+shift+F9",
	)
	def script_review_moveToStartMarkedForCopy(self, gesture: inputCore.InputGesture) -> None:
		startMarker = self._getReviewCopyStartMarker(api.getReviewPosition())
		if not startMarker:
			# Translators: Presented when attempting to move to the start marker for copy but none has been set.
			ui.reviewMessage(_("No start marker set"))
			return
		startMarker = startMarker.copy()
		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setReviewPosition result to ensure
		# the review position does not contain secure information
		# before announcing this object
		if api.setReviewPosition(startMarker):
			startMarker.collapse()
			startMarker.expand(textInfos.UNIT_CHARACTER)
			speech.speakTextInfo(
				startMarker,
				unit=textInfos.UNIT_CHARACTER,
				reason=controlTypes.OutputReason.CARET,
			)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		description=_(
			# Translators: Input help mode message for the select then copy command.
			# The select then copy command first selects the review cursor text, then copies it to the clipboard.
			"If pressed once, the text from the previously set start marker up to and including the current "
			"position of the review cursor is selected. If pressed twice, the text is copied to the clipboard",
		),
		category=SCRCAT_TEXTREVIEW,
		gesture="kb:NVDA+f10",
	)
	def script_review_copy(self, gesture: inputCore.InputGesture) -> None:
		pos = api.getReviewPosition().copy()
		startMarker = self._getReviewCopyStartMarker(pos)
		if not startMarker:
			# Translators: Presented when attempting to copy some review cursor text but there is no start marker.
			ui.message(_("No start marker set"))
			return
		# first call, try to set the selection.
		if getLastScriptRepeatCount() == 0:
			if self._reviewSelectThenCopyRange:
				# we have already tried selecting the text, dont try again. For now selections can not be ammended.
				# Translators: Presented when text has already been marked for selection, but not yet copied.
				ui.message(_("Press twice to copy or reset the start marker"))
				return
			copyMarker = startMarker.copy()
			# Check if the end position has moved
			if pos.compareEndPoints(startMarker, "endToEnd") > 0:  # user has moved the cursor 'forward'
				# start becomes the original start
				copyMarker.setEndPoint(startMarker, "startToStart")
				# end needs to be updated to the current cursor position.
				copyMarker.setEndPoint(pos, "endToEnd")
				copyMarker.move(textInfos.UNIT_CHARACTER, 1, endPoint="end")
			else:  # user has moved the cursor 'backwards' or not at all.
				# when the cursor is not moved at all we still want to select the character have under the cursor
				# start becomes the current cursor position position
				copyMarker.setEndPoint(pos, "startToStart")
				# end becomes the original start position plus 1
				copyMarker.setEndPoint(startMarker, "endToEnd")
				copyMarker.move(textInfos.UNIT_CHARACTER, 1, endPoint="end")
			if copyMarker.compareEndPoints(copyMarker, "startToEnd") == 0:
				# Translators: Presented when there is no text selection to copy from review cursor.
				ui.message(_("No text to copy"))
				self._clearReviewCopyStartMarker()
				return
			self._reviewSelectThenCopyRange = copyMarker
			# for applications such as word, where the selected text is not automatically spoken we must monitor it ourself
			try:
				# old selection info must be saved so that its possible to report on the changes to the selection.
				oldInfo = pos.obj.makeTextInfo(textInfos.POSITION_SELECTION)
			except Exception as e:  # noqa: BLE001
				log.debug("Error trying to get initial selection information %s" % e)  # noqa: UP031
			try:
				copyMarker.updateSelection()
				if hasattr(pos.obj, "reportSelectionChange"):
					# wait for applications such as word to update their selection so that we can detect it
					try:
						pos.obj.reportSelectionChange(oldInfo)
					except Exception as e:  # noqa: BLE001
						log.debug("Error trying to report the updated selection: %s" % e)  # noqa: UP031
			except NotImplementedError as e:
				# we are unable to select the text, leave the _copyStartMarker in place in case the user wishes to copy the text.
				# Translators: Presented when unable to select the marked text.
				ui.message(_("Can't select text, press twice to copy"))
				log.debug("Error trying to update selection: %s" % e)  # noqa: UP031
				return
		elif getLastScriptRepeatCount() == 1:  # the second call, try to copy the text
			copyMarker = self._reviewSelectThenCopyRange
			if copyMarker is None:
				# Translators: Presented when attempting to copy some review cursor text but there is no start marker.
				ui.message(_("No start marker set"))
				return
			copyMarker.copyToClipboard(notify=True)
			# on the second call always clean up the start marker
			self._clearReviewCopyStartMarker()
		return

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Scrolls the braille display back"),
		category=SCRCAT_BRAILLE,
		bypassInputHelp=True,
	)
	def script_braille_scrollBack(self, gesture):
		braille.handler.scrollBack()

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Scrolls the braille display forward"),
		category=SCRCAT_BRAILLE,
		bypassInputHelp=True,
	)
	def script_braille_scrollForward(self, gesture):
		braille.handler.scrollForward()

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Routes the cursor to or activates the object under this braille cell"),
		category=SCRCAT_BRAILLE,
	)
	def script_braille_routeTo(self, gesture: braille.display.gesture.BrailleDisplayGesture):
		if not gesture.cellIndexes:
			return
		braille.handler.routeTo(gesture.cellIndexes[0])

	@script(
		# Translators: Input help mode message for Braille report formatting command.
		description=_("Reports formatting info for the text under this braille cell"),
		category=SCRCAT_BRAILLE,
	)
	def script_braille_reportFormatting(self, gesture: braille.display.gesture.BrailleDisplayGesture):
		if not gesture.cellIndexes:
			return
		info = braille.handler.getTextInfoForWindowPos(gesture.cellIndexes[0])
		if info is None:
			# Translators: Reported when trying to obtain formatting information (such as font name, indentation and so on) but there is no formatting information for the text under cursor.
			ui.message(_("No formatting information"))
			return
		self._reportFormattingHelper(info, False)

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Selects the text from the first up to the last braille cell"),
		category=SCRCAT_BRAILLE,
	)
	def script_braille_selectRange(self, gesture: braille.display.gesture.BrailleDisplayGesture):
		if not gesture.cellIndexes or len(gesture.cellIndexes) < 2:
			return
		startPos = min(gesture.cellIndexes)
		endPos = max(gesture.cellIndexes)
		startInfo = braille.handler.getTextInfoForWindowPos(startPos)
		endInfo = braille.handler.getTextInfoForWindowPos(endPos)
		if startInfo is None and endInfo is None:
			# Translators: Reported when none of the routing keys pressed to select text are on selectable text.
			ui.message(_("No selectable text under routing keys"))
			return
		if startInfo is None or endInfo is None:
			# Translators: Reported when only one end of a selection made with routing keys is on selectable text.
			ui.message(_("Selection must start and end in text"))
			return
		startInfo.setEndPoint(endInfo, "endToEnd")
		oldInfo = None
		try:
			if hasattr(startInfo.obj, "reportSelectionChange"):
				oldInfo = startInfo.obj.makeTextInfo(textInfos.POSITION_SELECTION)
			startInfo.updateSelection()
		except NotImplementedError:
			# Translators: Reported when the control does not support selecting text with routing keys.
			ui.message(_("Unable to select text in this control"))
			return
		if oldInfo is not None:
			startInfo.obj.reportSelectionChange(oldInfo)

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Moves the braille display to the previous line"),
		category=SCRCAT_BRAILLE,
	)
	def script_braille_previousLine(self, gesture):
		if braille.handler.buffer.regions:
			braille.handler.buffer.regions[-1].previousLine(start=True)

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Moves the braille display to the next line"),
		category=SCRCAT_BRAILLE,
	)
	def script_braille_nextLine(self, gesture):
		if braille.handler.buffer.regions:
			braille.handler.buffer.regions[-1].nextLine()

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Inputs braille dots via the braille keyboard"),
		category=SCRCAT_BRAILLE,
		gesture="bk:dots",
	)
	def script_braille_dots(self, gesture):
		braille.input.handler.input(gesture.dots)

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Moves the braille display to the current focus"),
		category=SCRCAT_BRAILLE,
	)
	def script_braille_toFocus(self, gesture):
		braille.handler.setTether(TetherTo.FOCUS.value, auto=True)
		if braille.handler.getTether() == TetherTo.REVIEW.value:
			self.script_navigatorObject_toFocus(gesture)
		else:
			obj = api.getFocusObject()
			region = braille.handler.mainBuffer.regions[-1] if braille.handler.mainBuffer.regions else None
			if region and region.obj == obj:
				braille.handler.mainBuffer.focus(region)
				if region.brailleCursorPos is not None:
					braille.handler.mainBuffer.scrollTo(region, region.brailleCursorPos)
				elif region.brailleSelectionStart is not None:
					braille.handler.mainBuffer.scrollTo(region, region.brailleSelectionStart)
				braille.handler.mainBuffer.updateDisplay()
			else:
				braille.handler.handleGainFocus(obj, shouldAutoTether=False)

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Erases the last entered braille cell or character"),
		category=SCRCAT_BRAILLE,
		gesture="bk:dot7",
	)
	def script_braille_eraseLastCell(self, gesture):
		braille.input.handler.eraseLastCell()

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Translates any braille input and presses the enter key"),
		category=SCRCAT_BRAILLE,
		gesture="bk:dot8",
	)
	def script_braille_enter(self, gesture):
		braille.input.handler.enter()

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Translates any braille input"),
		category=SCRCAT_BRAILLE,
		gesture="bk:dot7+dot8",
	)
	def script_braille_translate(self, gesture):
		braille.input.handler.translate()

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Virtually toggles the shift key to emulate a keyboard shortcut with braille input"),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleShift(self, gesture):
		braille.input.handler.toggleModifier("shift")

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Virtually toggles the control key to emulate a keyboard shortcut with braille input"),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleControl(self, gesture):
		braille.input.handler.toggleModifier("control")

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Virtually toggles the alt key to emulate a keyboard shortcut with braille input"),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleAlt(self, gesture):
		braille.input.handler.toggleModifier("alt")

	@script(
		description=_(
			# Translators: Input help mode message for a braille command.
			"Virtually toggles the left windows key to emulate a keyboard shortcut with braille input",
		),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleWindows(self, gesture):
		braille.input.handler.toggleModifier("leftWindows")

	@script(
		# Translators: Input help mode message for a braille command.
		description=_("Virtually toggles the NVDA key to emulate a keyboard shortcut with braille input"),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleNVDAKey(self, gesture):
		braille.input.handler.toggleModifier("NVDA")

	@script(
		description=_(
			# Translators: Input help mode message for a braille command.
			"Virtually toggles the control and shift keys to emulate a keyboard shortcut with braille input",
		),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleControlShift(self, gesture):
		braille.input.handler.toggleModifiers(["control", "shift"])

	@script(
		description=_(
			# Translators: Input help mode message for a braille command.
			"Virtually toggles the alt and shift keys to emulate a keyboard shortcut with braille input",
		),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleAltShift(self, gesture):
		braille.input.handler.toggleModifiers(["alt", "shift"])

	@script(
		description=_(
			# Translators: Input help mode message for a braille command.
			"Virtually toggles the left windows and shift keys to emulate a "
			"keyboard shortcut with braille input",
		),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleWindowsShift(self, gesture):
		braille.input.handler.toggleModifiers(["leftWindows", "shift"])

	@script(
		description=_(
			# Translators: Input help mode message for a braille command.
			"Virtually toggles the NVDA and shift keys to emulate a keyboard shortcut with braille input",
		),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleNVDAKeyShift(self, gesture):
		braille.input.handler.toggleModifiers(["NVDA", "shift"])

	@script(
		description=_(
			# Translators: Input help mode message for a braille command.
			"Virtually toggles the control and alt keys to emulate a keyboard shortcut with braille input",
		),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleControlAlt(self, gesture):
		braille.input.handler.toggleModifiers(["control", "alt"])

	@script(
		description=_(
			# Translators: Input help mode message for a braille command.
			"Virtually toggles the control, alt, and shift keys to emulate a "
			"keyboard shortcut with braille input",
		),
		category=inputCore.SCRCAT_KBEMU,
		bypassInputHelp=True,
	)
	def script_braille_toggleControlAltShift(self, gesture):
		braille.input.handler.toggleModifiers(["control", "alt", "shift"])

	@script(
		description=_(
			# Translators: Input help mode message for reload plugins command.
			"Reloads app modules and global plugins without restarting NVDA, which can be Useful for developers",
		),
		category=SCRCAT_TOOLS,
		gesture="kb:NVDA+control+f3",
	)
	def script_reloadPlugins(self, gesture):
		import globalPluginHandler

		appModuleHandler.reloadAppModules()
		globalPluginHandler.reloadGlobalPlugins()
		NVDAObject.clearDynamicClassCache()
		# Translators: Presented when plugins (app modules and global plugins) are reloaded.
		ui.message(_("Plugins reloaded"))

	@script(
		description=_(
			# Translators: input help mode message for Report destination URL of a link command
			"Report the destination URL of the link at the position of caret or focus. "
			"If pressed twice, shows the URL in a window for easier review.",
		),
		gesture="kb:NVDA+k",
		category=SCRCAT_TOOLS,
		speakOnDemand=True,
	)
	def script_reportLinkDestination(
		self,
		gesture: inputCore.InputGesture,
		forceBrowseable: bool = False,
	) -> None:
		"""Generates a ui.message or ui.browseableMessage of a link's destination, if focus or caret is
		positioned on a link, or an element with an included link such as a graphic.
		:param forceBrowseable: skips the press once check, and displays the browseableMessage version.
		"""
		focus = api.getFocusObject()
		try:
			ti: textInfos.TextInfo = api.getCaretPosition()
		except RuntimeError:
			try:
				link = focus.linkData
			except NotImplementedError:
				link = None
		else:
			link = ti._getLinkDataAtCaretPosition()
		presses = getLastScriptRepeatCount()
		if link:
			if not link.destination:  # May be None or ""
				# Translators: Reported when using the command to report the destination of a link.
				ui.message(_("Link has no apparent destination"))
				return
			if (
				presses == 1  # If pressed twice, or
				or forceBrowseable  # if a browseable message is preferred unconditionally
			):
				text = link.displayText
				if text is None:
					# Translators: Title of the browseable message when requesting the destination of a graphical link.
					text = _("Graphic")
				ui.browseableMessage(
					link.destination,
					# Translators: Informs the user that the window contains the destination of the
					# link with given title
					title=_("Destination of: {name}").format(name=text),
					closeButton=True,
					copyButton=True,
				)
			elif presses == 0:  # One press
				ui.message(link.destination)  # Speak the link
			else:  # Some other number of presses
				return  # Do nothing
		elif focus.role == controlTypes.Role.LINK or controlTypes.State.LINKED in focus.states:
			# Translators: Reported when using the command to report the destination of a link.
			ui.message(_("Unable to get the destination of this link."))
		else:
			# Translators: Reported when using the command to report the destination of a link.
			ui.message(_("Not a link."))

	@script(
		description=_(
			# Translators: input help mode message for Report URL of a link in a window command
			"Displays the destination URL of the link at the position of caret or focus in a window, "
			"instead of just speaking it. May be preferred by braille users.",
		),
		category=SCRCAT_TOOLS,
	)
	def script_reportLinkDestinationInWindow(self, gesture: inputCore.InputGesture) -> None:
		"""Uses the forceBrowseable flag of script_reportLinkDestination, to generate a
		ui.browseableMessage of a link's destination.
		"""
		self.script_reportLinkDestination(gesture, True)

	@script(
		# Translators: Input help mode message for a touchscreen gesture.
		description=_("Moves to the next object in a flattened view of the object navigation hierarchy"),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=(
			"ts(object):flickright",
			"kb:NVDA+numpad3",
			"kb(laptop):shift+NVDA+]",
		),
	)
	def script_navigatorObject_nextInFlow(self, gesture: inputCore.InputGesture):
		curObject = api.getNavigatorObject()
		newObject = None
		if curObject.simpleFirstChild:
			newObject = curObject.simpleFirstChild
		elif curObject.simpleNext:
			newObject = curObject.simpleNext
		elif curObject.simpleParent:
			parent = curObject.simpleParent
			while parent and not parent.simpleNext:
				parent = parent.simpleParent
			if parent:
				newObject = parent.simpleNext
		if not newObject:
			# Translators: a message when there is no next object when navigating
			ui.reviewMessage(_("No next"))
			return

		# This script is available on the lock screen via getSafeScripts,
		# as such observe the setNavigatorObject result to ensure
		# the navigatorObject does not contain secure information
		# before announcing this object
		if api.setNavigatorObject(newObject):
			speech.speakObject(newObject, reason=controlTypes.OutputReason.FOCUS)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		# Translators: Input help mode message for a touchscreen gesture.
		description=_("Moves to the previous object in a flattened view of the object navigation hierarchy"),
		category=SCRCAT_OBJECTNAVIGATION,
		gestures=(
			"ts(object):flickleft",
			"kb:NVDA+numpad9",
			"kb(laptop):shift+NVDA+[",
		),
	)
	def script_navigatorObject_previousInFlow(self, gesture: inputCore.InputGesture):
		curObject = api.getNavigatorObject()
		newObject = curObject.simplePrevious
		if newObject:
			while newObject.simpleLastChild:
				newObject = newObject.simpleLastChild
		else:
			newObject = curObject.simpleParent

		if not newObject:
			# Translators: a message when there is no previous object when navigating
			ui.reviewMessage(_("No previous"))
			return

		# This script is available on the lock screen via getSafeScripts, as such
		# ensure the navigator object does not contain secure information
		# before announcing this object
		if api.setNavigatorObject(newObject):
			speech.speakObject(newObject, reason=controlTypes.OutputReason.FOCUS)
		else:
			ui.reviewMessage(gui.blockAction.Context.WINDOWS_LOCKED.translatedMessage)
			return

	@script(
		# Translators: Describes a command.
		description=_("Toggles the support of touch interaction"),
		category=SCRCAT_TOUCH,
		gesture="kb:NVDA+control+alt+t",
	)
	def script_toggleTouchSupport(self, gesture):
		enabled = not bool(config.conf["touch"]["enabled"])
		try:
			touchHandler.setTouchSupport(enabled)
		except NotImplementedError:
			# Translators: Presented when attempting to toggle touch interaction support
			ui.message(_("Touch interaction not supported"))
			return
		# Set configuration upon success
		config.conf["touch"]["enabled"] = enabled
		if enabled:
			# Translators: Presented when support of touch interaction has been enabled
			ui.message(_("Touch interaction enabled"))
		else:
			# Translators: Presented when support of touch interaction has been disabled
			ui.message(_("Touch interaction disabled"))

	@script(
		# Translators: Input help mode message for a touchscreen gesture.
		description=_("Cycles between available touch modes"),
		category=SCRCAT_TOUCH,
		gesture="ts:3finger_tap",
	)
	def script_touch_changeMode(self, gesture):
		mode = touchHandler.handler._curTouchMode
		index = touchHandler.availableTouchModes.index(mode)
		index = (index + 1) % len(touchHandler.availableTouchModes)
		newMode = touchHandler.availableTouchModes[index]
		touchHandler.handler._curTouchMode = newMode
		modeLabel = newMode.displayString if isinstance(newMode, touchHandler.TouchMode) else newMode
		ui.message(modeLabel)

	@script(
		# Translators: Input help mode message for a touchscreen gesture.
		description=_("Reports the object and content directly under your finger"),
		category=SCRCAT_TOUCH,
		gestures=("ts:tap", "ts:hoverDown"),
	)
	def script_touch_newExplore(self, gesture):
		touchHandler.handler.screenExplorer.moveTo(gesture.x, gesture.y, new=True)

	@script(
		description=_(
			# Translators: Input help mode message for a touchscreen gesture.
			"Reports the new object or content under your finger if different to where your finger was last",
		),
		category=SCRCAT_TOUCH,
		gesture="ts:hover",
	)
	def script_touch_explore(self, gesture):
		touchHandler.handler.screenExplorer.moveTo(gesture.x, gesture.y)

	@script(
		category=SCRCAT_TOUCH,
		gesture="ts:hoverUp",
	)
	def script_touch_hoverUp(self, gesture):
		# Specifically for touch typing with onscreen keyboard keys
		# #7309: by default, one must double-tap the touch key.
		# To restore old behavior, go to Touch Interaction dialog and change touch typing option.
		if config.conf["touch"]["touchTyping"]:
			obj = api.getNavigatorObject()
			import NVDAObjects.UIA

			if isinstance(obj, NVDAObjects.UIA.UIA) and obj.UIAElement.cachedClassName == "CRootKey":
				obj.doAction()

	@script(
		description=_(
			# Translators: Input help mode message for touch right click command.
			"Clicks the right mouse button at the current touch position. "
			"This is generally used to activate a context menu.",
		),
		category=SCRCAT_TOUCH,
		gesture="ts:tapAndHold",
	)
	def script_touch_rightClick(self, gesture):
		obj = api.getNavigatorObject()
		# Ignore invisible or offscreen objects as they cannot even be navigated with touch gestures.
		if controlTypes.State.INVISIBLE in obj.states or controlTypes.State.OFFSCREEN in obj.states:
			return
		try:
			p = api.getReviewPosition().pointAtStart
		except NotImplementedError, LookupError:
			p = None
		if p:
			x = p.x
			y = p.y
		else:
			try:
				(left, top, width, height) = obj.location
			# Flake8/E722: stems from object location script.
			except:  # noqa
				# Translators: Reported when the object has no location for the mouse to move to it.
				ui.message(_("object has no location"))
				return
			# Don't bother clicking when parts or the entire object is offscreen.
			if min(left, top, width, height) < 0:
				return
			x = left + (width // 2)
			y = top + (height // 2)
		winUser.setCursorPos(x, y)
		self.script_rightMouseClick(gesture)

	@script(
		# Translators: Describes the command to open the Configuration Profiles dialog.
		description=_("Shows the NVDA Configuration Profiles dialog"),
		category=SCRCAT_CONFIG_PROFILES,
		gesture="kb:NVDA+control+p",
	)
	def script_activateConfigProfilesDialog(self, gesture):
		wx.CallAfter(gui.mainFrame.onConfigProfilesCommand, None)

	@script(
		description=_(
			# Translators: Input help mode message for toggle configuration profile triggers command.
			"Toggles disabling of all configuration profile triggers. "
			"Disabling remains in effect until NVDA is restarted",
		),
		category=SCRCAT_CONFIG,
	)
	def script_toggleConfigProfileTriggers(self, gesture):
		if config.conf.profileTriggersEnabled:
			config.conf.disableProfileTriggers()
			# Translators: The message announced when temporarily disabling all configuration profile triggers.
			state = _("Configuration profile triggers disabled")
		else:
			config.conf.enableProfileTriggers()
			# Explicitly trigger profiles for the current application.
			mod = api.getForegroundObject().appModule
			trigger = mod._configProfileTrigger = appModuleHandler.AppProfileTrigger(mod.appName)
			trigger.enter()
			# Translators: The message announced when re-enabling all configuration profile triggers.
			state = _("Configuration profile triggers enabled")
		ui.message(state)

	@script(
		# Translators: Describes a command.
		description=_("Begins interaction with math content"),
		category=SCRCAT_MATH_NAV,
		gesture="kb:NVDA+alt+m",
	)
	def script_interactWithMath(self, gesture):
		import mathPres

		reviewPosition = api.getReviewPosition()
		mathMl = mathPres.getMathMlFromTextInfo(reviewPosition)
		sourceObj = None
		if not mathMl:
			obj = api.getNavigatorObject()
			if obj.role == controlTypes.Role.MATH:
				try:
					mathMl = obj.mathMl
					sourceObj = obj
				except NotImplementedError, LookupError:
					mathMl = None
		else:
			try:
				sourceObj = reviewPosition.NVDAObjectAtStart
			except NotImplementedError, LookupError:
				pass
		if not mathMl:
			# Translators: Reported when the user attempts math interaction
			# with something that isn't math.
			ui.message(_("Not math"))
			return
		mathPres.interactWithMathMl(mathMl, sourceObj=sourceObj)

	@script(
		# Translators: Describes a command.
		description=_("Recognizes the content of the current navigator object with Windows OCR"),
		gesture="kb:NVDA+r",
	)
	def script_recognizeWithUwpOcr(self, gesture):
		if not winVersion.isUwpOcrAvailable():
			# Translators: Reported when Windows OCR is not available.
			ui.message(_("Windows OCR not available"))
			return
		from contentRecog import uwpOcr, recogUi  # noqa: I001

		recog = uwpOcr.UwpOcr()
		recogUi.recognizeNavigatorObject(recog)

	@script(
		# Translators: Describes a command.
		description=_("Cycles through the available languages for Windows OCR"),
	)
	def script_cycleOcrLanguage(self, gesture: inputCore.InputGesture) -> None:
		if not winVersion.isUwpOcrAvailable():
			# Translators: Reported when Windows OCR is not available.
			ui.message(_("Windows OCR not available"))
			return
		from contentRecog import uwpOcr

		languageCodes = uwpOcr.getLanguages()
		try:
			index = languageCodes.index(config.conf["uwpOcr"]["language"])
			newIndex = (index + 1) % len(languageCodes)
		except ValueError:
			newIndex = 0
		lang = languageCodes[newIndex]
		config.conf["uwpOcr"]["language"] = lang
		ui.message(languageHandler.getLanguageDescription(languageHandler.normalizeLanguage(lang)))

	@script(
		# Translators: Describes a command.
		description=_("Toggle periodical refresh of a Windows OCR result"),
	)
	def script_toggleAutomaticRefreshOfRecogResult(self, gesture: inputCore.InputGesture) -> None:
		if not winVersion.isUwpOcrAvailable():
			# Translators: Reported when Windows OCR is not available.
			ui.message(_("Windows OCR not available"))
			return
		toggleBooleanValue(
			configSection="uwpOcr",
			configKey="autoRefresh",
			# Translators: The message announced when toggling automatic refresh of recognized content
			enabledMsg=_("Automatic refresh enabled"),
			# Translators: The message announced when toggling automatic refresh of recognized content
			disabledMsg=_("Automatic refresh disabled"),
		)
		from contentRecog.recogUi import RecogResultNVDAObject

		focus = api.getFocusObject()
		if isinstance(focus, RecogResultNVDAObject):
			focus._scheduleRecognize()

	@script(
		# Translators: Input help mode message for toggle report CLDR command.
		description=_("Toggles on and off the reporting of CLDR characters, such as emojis"),
		category=SCRCAT_SPEECH,
	)
	def script_toggleReportCLDR(self, gesture):
		# We need to save a copy of the symbolDictionaries list
		# so we can set it back afterwards so configobj knows it's changed.
		dictionaries: list[str] = config.conf["speech"]["symbolDictionaries"].copy()
		if "cldr" in dictionaries:
			# Translators: presented when the report CLDR is toggled.
			state = _("report CLDR characters off")
			dictionaries.remove("cldr")
		else:
			# Translators: presented when the report CLDR is toggled.
			state = _("report CLDR characters on")
			dictionaries.append("cldr")
		config.conf["speech"]["symbolDictionaries"] = dictionaries
		characterProcessing.clearSpeechSymbols()
		ui.message(state)

	@script(
		# Translators: Input help mode message for speech Unicode normalization command.
		description=_("Cycle through the speech Unicode normalization states"),
		category=SCRCAT_SPEECH,
	)
	def script_speech_cycleUnicodeNormalization(self, gesture: inputCore.InputGesture) -> None:
		featureFlag: FeatureFlag = config.conf["speech"]["unicodeNormalization"]
		boolFlag: BoolFlag = featureFlag.enumClassType
		values = [x.value for x in boolFlag]
		currentValue = featureFlag.value.value
		nextValueIndex = (currentValue % len(values)) + 1
		nextName: str = boolFlag(nextValueIndex).name
		config.conf["speech"]["unicodeNormalization"] = nextName
		featureFlag = config.conf["speech"]["unicodeNormalization"]
		if featureFlag.isDefault():
			# Translators: Used when reporting speech Unicode normalization state
			# (default behavior).
			msg = _("Speech Unicode normalization default ({default})").format(
				default=featureFlag.behaviorOfDefault.displayString,
			)
		else:
			# Translators: Used when reporting speech Unicode normalization state
			# (disabled or enabled).
			msg = _("Speech Unicode normalization {state}").format(
				state=BoolFlag[nextName].displayString,
			)
		ui.message(msg)

	_tempEnableScreenCurtain = True
	_waitingOnScreenCurtainWarningDialog: wx.Dialog | None = None
	_toggleScreenCurtainMessage: str | None = None

	@script(
		description=_(
			# Translators: Describes a command.
			"Toggles the state of the screen curtain, "
			"enable to make the screen black or disable to show the contents of the screen. "
			"Pressed once, screen curtain is enabled until you restart NVDA. "
			"Pressed twice, screen curtain is enabled until you disable it",
		),
		gesture="kb:NVDA+control+escape",
	)
	def script_toggleScreenCurtain(self, gesture: inputCore.InputGesture) -> None:
		import screenCurtain

		if screenCurtain.screenCurtain is None:
			# Screen curtain has not been initialized.
			# Translators: Reported when the screen curtain is not available.
			ui.message(_("Screen curtain not available"), speechPriority=speech.priorities.Spri.NOW)
			return

		scriptCount = getLastScriptRepeatCount()
		if scriptCount == 0:  # first call should reset last message
			self._toggleScreenCurtainMessage = None
		alreadyRunning = screenCurtain.screenCurtain.enabled
		GlobalCommands._tempEnableScreenCurtain = scriptCount == 0
		if self._waitingOnScreenCurtainWarningDialog:
			# Already in the process of enabling the screen curtain, exit early.
			# Ensure that the dialog is in the foreground, and read it again.
			self._waitingOnScreenCurtainWarningDialog.Raise()

			# Key presses interrupt speech, so it maybe that the dialog wasn't
			# announced properly (if the user triggered the gesture more
			# than once). So we speak the objects to imitate the dialog getting
			# focus again. It might be useful to have something like this in a
			# script: see https://github.com/nvaccess/nvda/issues/9147#issuecomment-454278313
			speech.cancelSpeech()
			speech.speakObject(
				api.getForegroundObject(),
				reason=controlTypes.OutputReason.FOCUS,
			)
			speech.speakObject(
				api.getFocusObject(),
				reason=controlTypes.OutputReason.FOCUS,
			)
			return

		if scriptCount >= 2 and self._toggleScreenCurtainMessage:
			# Only the first two presses have actions, all subsequent presses should just repeat the last outcome.
			# This is important when not showing warning dialog, otherwise the script completion message can be
			# suppressed.
			# Must happen after the code to raise / read the warning dialog, since if there is a warning dialog
			# it takes preference, and there shouldn't be a valid completion message in this case anyway.
			ui.message(
				self._toggleScreenCurtainMessage,
				speechPriority=speech.priorities.Spri.NOW,
			)
			return

		# Disable if running
		if (
			alreadyRunning and scriptCount == 0  # a second press might be trying to achieve non temp enable
		):
			# Translators: Reported when the screen curtain is disabled.
			message = _("Screen curtain disabled")
			try:
				screenCurtain.screenCurtain.disable()
			except Exception:
				# If the screen curtain was enabled, we do not expect exceptions.
				log.error("Screen curtain termination error", exc_info=True)  # noqa: G201
				# Translators: Reported when the screen curtain could not be enabled.
				message = _("Could not disable screen curtain")
			finally:
				self._toggleScreenCurtainMessage = message
				ui.message(message, speechPriority=speech.priorities.Spri.NOW)
			return
		elif (  # enable it
			scriptCount in (0, 1)  # 1 press (temp enable) or 2 presses (enable)
		):

			def _enableScreenCurtain(doEnable: bool = True):
				self._waitingOnScreenCurtainWarningDialog = None
				if not doEnable:
					return  # exit early with no ui.message because the user has decided to abort.
				from contentRecog import recogUi

				if recogUi._shouldBlockScreenCurtainEnable(focusObj):
					ui.message(
						screenCurtain._screenCurtain.UNAVAILABLE_WHEN_RECOGNISING_CONTENT_MESSAGE,
						speechPriority=speech.priorities.Spri.NOW,
					)
					return
				tempEnable = GlobalCommands._tempEnableScreenCurtain
				# Translators: Reported when the screen curtain is enabled.
				enableMessage = _("Screen curtain enabled")
				if tempEnable:
					# Translators: Reported when the screen curtain is temporarily enabled.
					enableMessage = _("Temporary Screen curtain, enabled until next restart")

				try:
					if alreadyRunning:
						screenCurtain.screenCurtain.settings["enabled"] = True
					else:
						screenCurtain.screenCurtain.enable(persist=not tempEnable)
				except Exception:
					log.error("Screen curtain initialization error", exc_info=True)  # noqa: G201
					enableMessage = screenCurtain._screenCurtain.ERROR_ENABLING_MESSAGE
				finally:
					self._toggleScreenCurtainMessage = enableMessage
					ui.message(enableMessage, speechPriority=speech.priorities.Spri.NOW)

			#  Show warning if necessary and do enable.
			settingsStorage = screenCurtain.screenCurtain.settings
			focusObj = api.getFocusObject()
			if settingsStorage["warnOnLoad"]:
				dlg = screenCurtain._screenCurtain.WarnOnLoadDialog(
					screenCurtainSettingsStorage=settingsStorage,
					parent=gui.mainFrame,
				)
				self._waitingOnScreenCurtainWarningDialog = dlg
				gui.runScriptModalDialog(
					dlg,
					lambda res: wx.CallLater(
						millis=100,
						callableObj=_enableScreenCurtain,
						doEnable=res == wx.YES,
					),
				)
			else:
				_enableScreenCurtain()

	@script(
		description=_(
			# Translators: Describes a command.
			"Reports the state of the screen curtain.",
		),
		speakOnDemand=True,
	)
	def script_reportScreenCurtainState(self, gesture: inputCore.InputGesture) -> None:
		import screenCurtain

		if screenCurtain.screenCurtain is None:
			# Screen curtain has not been initialized.
			# Translators: Reported when the screen curtain is not available.
			ui.message(_("Screen curtain not available"), speechPriority=speech.priorities.Spri.NOW)
			return

		if screenCurtain.screenCurtain.enabled:
			if not screenCurtain.screenCurtain.settings["enabled"]:
				# Translators: Reported when the screen curtain is temporarily enabled.
				ui.message(
					_("Temporary Screen curtain, enabled until next restart"),
					speechPriority=speech.priorities.Spri.NOW,
				)
			else:
				# Translators: Reported when the screen curtain is enabled.
				ui.message(_("Screen curtain enabled"), speechPriority=speech.priorities.Spri.NOW)
		else:
			# Translators: Reported when the screen curtain is disabled.
			ui.message(_("Screen curtain disabled"), speechPriority=speech.priorities.Spri.NOW)

	@script(
		description=_(
			# Translators: Describes a command.
			"Toggle the magnifier on and off",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:NVDA+shift+w",
	)
	def script_toggleMagnifier(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.toggleMagnifier()

	@script(
		description=_(
			# Translators: Describes a command.
			"Increase the magnification level, or start the magnifier",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:NVDA+shift+=",
	)
	def script_zoomIn(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.zoom(_magnifier.commands.Direction.IN)

	@script(
		description=_(
			# Translators: Describes a command.
			"Decrease the magnification level",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:NVDA+shift+-",
	)
	def script_zoomOut(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.zoom(_magnifier.commands.Direction.OUT)

	@script(
		description=_(
			# Translators: Describes a command.
			"Pan the magnified view left",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:nvda+alt+leftArrow",
	)
	def script_panLeft(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.pan(_magnifier.commands.MagnifierAction.PAN_LEFT)

	@script(
		description=_(
			# Translators: Describes a command.
			"Pan the magnified view right",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:nvda+alt+rightArrow",
	)
	def script_panRight(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.pan(_magnifier.commands.MagnifierAction.PAN_RIGHT)

	@script(
		description=_(
			# Translators: Describes a command.
			"Pan the magnified view up",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:nvda+alt+upArrow",
	)
	def script_panUp(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.pan(_magnifier.commands.MagnifierAction.PAN_UP)

	@script(
		description=_(
			# Translators: Describes a command.
			"Pan the magnified view down",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:nvda+alt+downArrow",
	)
	def script_panDown(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.pan(_magnifier.commands.MagnifierAction.PAN_DOWN)

	@script(
		description=_(
			# Translators: Describes a command.
			"Pan the magnified view to left edge",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:nvda+shift+alt+leftArrow",
	)
	def script_panToLeftEdge(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.pan(_magnifier.commands.MagnifierAction.PAN_LEFT_EDGE)

	@script(
		description=_(
			# Translators: Describes a command.
			"Pan the magnified view to right edge",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:nvda+shift+alt+rightArrow",
	)
	def script_panToRightEdge(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.pan(_magnifier.commands.MagnifierAction.PAN_RIGHT_EDGE)

	@script(
		description=_(
			# Translators: Describes a command.
			"Pan the magnified view to top edge",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:nvda+shift+alt+upArrow",
	)
	def script_panToTopEdge(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.pan(_magnifier.commands.MagnifierAction.PAN_TOP_EDGE)

	@script(
		description=_(
			# Translators: Describes a command.
			"Pan the magnified view to bottom edge",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:nvda+shift+alt+downArrow",
	)
	def script_panToBottomEdge(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.pan(_magnifier.commands.MagnifierAction.PAN_BOTTOM_EDGE)

	@script(
		description=_(
			# Translators: Describes a command.
			"Moves the mouse cursor to the center of the magnified view",
		),
		category=SCRCAT_MAGNIFIER,
	)
	def script_moveMouseToView(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.moveMouseToView()

	@script(
		description=_(
			# Translators: Describes a command.
			"Cycle through the color filters",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:NVDA+shift+i",
	)
	def script_cycleFilters(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.toggleFilter()

	@script(
		description=_(
			# Translators: Describes a command.
			"Toggle magnifier mouse tracking",
		),
		category=SCRCAT_MAGNIFIER,
	)
	def script_toggleFollowMouse(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.toggleFollow(MagnifierTrackingType.MOUSE)

	@script(
		description=_(
			# Translators: Describes a command.
			"Toggle magnifier system focus tracking",
		),
		category=SCRCAT_MAGNIFIER,
	)
	def script_toggleFollowSystemFocus(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.toggleFollow(MagnifierTrackingType.SYSTEM_FOCUS)

	@script(
		description=_(
			# Translators: Describes a command.
			"Toggle magnifier review cursor tracking",
		),
		category=SCRCAT_MAGNIFIER,
	)
	def script_toggleFollowReview(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.toggleFollow(MagnifierTrackingType.REVIEW)

	@script(
		description=_(
			# Translators: Describes a command.
			"Toggle magnifier navigator object tracking",
		),
		category=SCRCAT_MAGNIFIER,
	)
	def script_toggleFollowNavigatorObject(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.toggleFollow(MagnifierTrackingType.NAVIGATOR_OBJECT)

	@script(
		description=_(
			# Translators: Describes a command.
			"Toggle all magnifier tracking settings",
		),
		category=SCRCAT_MAGNIFIER,
	)
	def script_toggleAllFollow(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.toggleAllFollow()

	@script(
		description=_(
			# Translators: Describes a command.
			"Cycle through tracking modes",
		),
		category=SCRCAT_MAGNIFIER,
	)
	def script_cycleTrackingModes(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.toggleFullscreenMode()

	@script(
		description=_(
			# Translators: Describe a command.
			"Temporarily show an overview of the entire screen",
		),
		category=SCRCAT_MAGNIFIER,
		gesture="kb:NVDA+shift+l",
	)
	def script_showEntireScreenOverview(
		self,
		gesture: inputCore.InputGesture,
	) -> None:
		_magnifier.commands.startSpotlight()

	@script(
		description=_(
			# Translators: Describes a command.
			"Cycles through paragraph navigation styles",
		),
		category=SCRCAT_SYSTEMCARET,
	)
	def script_cycleParagraphStyle(self, gesture: inputCore.InputGesture) -> None:
		from documentNavigation.paragraphHelper import nextParagraphStyle

		newFlag: config.featureFlag.FeatureFlag = nextParagraphStyle()
		config.conf["documentNavigation"]["paragraphStyle"] = newFlag.name
		ui.message(newFlag.displayString)

	@script(
		description=_(
			# Translators: Describes a command.
			"Cycles through sound split modes",
		),
		category=SCRCAT_AUDIO,
		gesture="kb:NVDA+alt+s",
	)
	def script_cycleSoundSplit(self, gesture: inputCore.InputGesture) -> None:
		audio._toggleSoundSplitState()

	@script(
		description=pgettext(
			"reportLanguage",
			# Translators: Input help mode message for report language for caret command.
			"Reports the language for the text under the caret. "
			"If pressed twice, presents the information in browse mode",
		),
		category=SCRCAT_SYSTEMCARET,
		speakOnDemand=True,
	)
	def script_reportCaretLanguage(self, gesture: inputCore.InputGesture):
		info = self._getTIAtCaret()
		if info is None:
			log.debugWarning("No caret")
			return
		info.expand(textInfos.UNIT_CHARACTER)
		curLanguage = self._getCurrentLanguageForTextInfo(info)
		if curLanguage is None:
			# Translators: Reported when the language of the text at caret is not defined.
			languageDescription = pgettext("reportLanguage", "Unknown language")
		else:
			languageDescription = languageHandler.getLanguageDescription(curLanguage)
		if languageDescription is None:
			languageDescription = curLanguage
		message = languageDescription
		curSynth = synthDriverHandler.getSynth()
		if not curSynth.languageIsSupported(curLanguage):
			message = pgettext(
				"reportLanguage",
				# Translators: Language of the character at caret position when it's not supported by the current synthesizer.
				"{languageDescription} (not supported)",
			).format(
				languageDescription=languageDescription,
			)
		repeats = getLastScriptRepeatCount()
		if repeats == 0:
			ui.message(message)
		elif repeats == 1:
			# Translators: title for report caret language dialog.
			title = pgettext("reportLanguage", "Language at caret position")
			ui.browseableMessage(message, title, copyButton=True, closeButton=True)

	@script(
		# Translators: Documentation string for the script that toggles whether the output from the remote computer is muted.
		description=pgettext("remote", "Mutes or unmutes the speech coming from the remote computer"),
		category=SCRCAT_REMOTE,
	)
	@gui.blockAction.when(gui.blockAction.Context.REMOTE_ACCESS_DISABLED)
	def script_toggleRemoteMute(self, gesture: inputCore.InputGesture):
		_remoteClient._remoteClient.toggleMute()

	@script(
		category=SCRCAT_REMOTE,
		# Translators: Documentation string for the script that sends the contents of the clipboard to the remote computer.
		description=pgettext("remote", "Sends the contents of the clipboard to the remote computer"),
	)
	@gui.blockAction.when(gui.blockAction.Context.REMOTE_ACCESS_DISABLED)
	def script_pushClipboard(self, gesture: inputCore.InputGesture):
		_remoteClient._remoteClient.pushClipboard()

	@script(
		# Translators: Documentation string for the script that copies a link to the Remote Access session to the clipboard.
		description=pgettext("remote", "Copies a link to the current Remote Access session to the clipboard"),
		category=SCRCAT_REMOTE,
	)
	@gui.blockAction.when(gui.blockAction.Context.REMOTE_ACCESS_DISABLED)
	def script_copyRemoteLink(self, gesture: inputCore.InputGesture):
		_remoteClient._remoteClient.copyLink()

	@script(
		category=SCRCAT_REMOTE,
		# Translators: Documentation string for the script that disconnects a Remote Access session.
		description=pgettext("remote", "Disconnects from the current Remote Access session"),
	)
	@gui.blockAction.when(gui.blockAction.Context.REMOTE_ACCESS_DISABLED)
	def script_disconnectFromRemote(self, gesture: inputCore.InputGesture):
		if not _remoteClient._remoteClient.isConnected:
			# Translators: A message indicating that the remote client is not connected.
			ui.message(pgettext("remote", "Not connected"))
			return
		_remoteClient._remoteClient.doDisconnect()

	@script(
		# Translators: Documentation string for the script that starts a new Remote Access session.
		description=pgettext("remote", "Connects to a remote computer"),
		category=SCRCAT_REMOTE,
	)
	@gui.blockAction.when(
		gui.blockAction.Context.REMOTE_ACCESS_DISABLED,
		gui.blockAction.Context.SECURE_MODE,
		gui.blockAction.Context.MODAL_DIALOG_OPEN,
	)
	def script_connectToRemote(self, gesture: inputCore.InputGesture):
		if _remoteClient._remoteClient.isConnected() or _remoteClient._remoteClient.isConnecting:
			# Translators: A message indicating that the remote client is already connected.
			ui.message(_("Already connected"))
			return
		_remoteClient._remoteClient.doConnect()

	@script(
		# Translators: Describes the script that creates a new Remote Access session, or disconnects it if one already exists.
		description=pgettext("remote", "Toggles whether Remote Access is connected"),
		category=SCRCAT_REMOTE,
		gesture="kb:NVDA+alt+r",
	)
	@gui.blockAction.when(gui.blockAction.Context.REMOTE_ACCESS_DISABLED)
	def script_toggleRemoteConnection(self, gesture: inputCore.InputGesture) -> None:
		if _remoteClient._remoteClient.isConnected() or _remoteClient._remoteClient.isConnecting:
			self.script_disconnectFromRemote(gesture)
		else:
			self.script_connectToRemote(gesture)

	@script(
		description=pgettext(
			"remote",
			# Translators: Documentation string for the script that toggles the control between guest and host computers.
			"Switches whether the keyboard controls the local or remote computer",
		),
		category=SCRCAT_REMOTE,
		gesture="kb:NVDA+alt+tab",
	)
	@gui.blockAction.when(gui.blockAction.Context.REMOTE_ACCESS_DISABLED)
	def script_sendKeys(self, gesture: inputCore.InputGesture):
		_remoteClient._remoteClient.toggleRemoteKeyControl(gesture)

	@script(
		description=pgettext(
			"remote",
			# Translators: Documentation string for the script that sends alt+ctrl+del to the remote computer
			"Sends control+alt+delete to the controlled computer.",
		),
		category=SCRCAT_REMOTE,
	)
	@gui.blockAction.when(gui.blockAction.Context.REMOTE_ACCESS_DISABLED)
	def script_sendSAS(self, gesture: inputCore.InputGesture):
		_remoteClient._remoteClient.sendSAS()

	@script(
		description=_(
			# Translators: Description for the repeat last speech script
			"Repeat the last spoken information. Pressing twice shows it in a browsable message.",
		),
		gesture="kb:NVDA+x",
		category=SCRCAT_SPEECH,
		speakOnDemand=True,
	)
	def script_repeatLastSpokenInformation(self, gesture: inputCore.InputGesture) -> None:
		lastSpeech = speech.speech._lastSpeech
		if lastSpeech is None:
			return
		lastSpeechSeq, symbolLevel = lastSpeech
		repeats = getLastScriptRepeatCount()
		lastSpeechText = CHUNK_SEPARATOR.join(i for i in lastSpeechSeq if isinstance(i, str))
		if repeats == 0:
			speech.speak(lastSpeechSeq, symbolLevel=symbolLevel)
			braille.handler.message(lastSpeechText)
		elif repeats == 1:
			# Translators: title for report last spoken information dialog.
			title = _("Last spoken information")
			ui.browseableMessage(lastSpeechText, title, copyButton=True, closeButton=True)

	@script(
		description=_(
			# Translators: Input help mode message for the command to copy the last spoken information.
			"Copies the last spoken information to the clipboard.",
		),
		gesture="kb:NVDA+control+x",
		category=SCRCAT_SPEECH,
	)
	def script_copyLastSpokenInformation(self, gesture: inputCore.InputGesture) -> None:
		lastSpeech = speech.speech._lastSpeech
		if lastSpeech is None:
			# Translators: Reported when there is no last spoken information to copy.
			ui.message(_("Nothing to copy"))
			return
		lastSpeechText = CHUNK_SEPARATOR.join(item for item in lastSpeech[0] if isinstance(item, str))
		api.copyToClip(lastSpeechText, notify=True)

	@script(
		# Translators: Input help mode message for the touch selection toggle command.
		description=_("Toggle selection mode on or off"),
		category=SCRCAT_TOUCH,
		gesture="ts:triple_tap",
	)
	def script_toggleSelectionMode(self, gesture: inputCore.InputGesture) -> None:
		self._selectionMode = not self._selectionMode
		if self._selectionMode:
			review = api.getReviewPosition()
			try:
				review.updateCaret()
			except NotImplementedError:
				self._selectionMode = False
				# Translators: Announced when selection mode cannot activate because there is no system caret.
				ui.message(_("No caret"))
				return
		if self._selectionMode:
			# Translators: Announced when touch selection mode is turned on.
			ui.message(_("Selection mode on"))
		else:
			# Translators: Announced when touch selection mode is turned off.
			ui.message(_("Selection mode off"))

	@script(
		# Translators: Input help mode message for the touch copy command.
		description=_("Copy the selected text to the clipboard"),
		category=SCRCAT_TOUCH,
		gesture="ts:flickRightThenLeft",
	)
	def script_touch_copy(self, gesture: inputCore.InputGesture) -> None:
		keyboardHandler.KeyboardInputGesture.fromName("control+c").send()

	@script(
		# Translators: Input help mode message for the touch cut command.
		description=_("Cut the selected text to the clipboard"),
		category=SCRCAT_TOUCH,
		gesture="ts:flickLeftThenRight",
	)
	def script_touch_cut(self, gesture: inputCore.InputGesture) -> None:
		keyboardHandler.KeyboardInputGesture.fromName("control+x").send()

	@script(
		# Translators: Input help mode message for the touch paste command.
		description=_("Paste text from the clipboard"),
		category=SCRCAT_TOUCH,
		gesture="ts:flickDownThenUp",
	)
	def script_touch_paste(self, gesture: inputCore.InputGesture) -> None:
		keyboardHandler.KeyboardInputGesture.fromName("control+v").send()

	@script(
		# Translators: Input help mode message for the touch select all command.
		description=_("Select all text"),
		category=SCRCAT_TOUCH,
		gesture="ts:flickUpThenDown",
	)
	def script_touch_selectAll(self, gesture: inputCore.InputGesture) -> None:
		keyboardHandler.KeyboardInputGesture.fromName("control+a").send()


#: The single global commands instance.
#: @type: L{GlobalCommands}
commands = GlobalCommands()


class ConfigProfileActivationCommands(ScriptableObject):
	"""Singleton scriptable object that collects scripts for available configuration profiles."""

	scriptCategory = SCRCAT_CONFIG_PROFILES

	@classmethod
	def __new__(cls, *args, **kwargs):
		# Iterate through the available profiles, creating scripts for them.
		for profile in config.conf.listProfiles():
			cls.addScriptForProfile(profile)
		return super().__new__(cls)

	@classmethod
	def _getScriptNameForProfile(cls, name):
		invalidChars = set()
		for c in name:
			if not c.isalnum() and c != "_":
				invalidChars.add(c)
		for c in invalidChars:
			name = name.replace(c, b16encode(c.encode()).decode("ascii"))
		return "profile_%s" % name  # noqa: UP031

	@classmethod
	def _profileScript(cls, name):
		if gui.shouldConfigProfileTriggersBeSuspended():
			# Translators: a message indicating that configuration profiles can't be activated using gestures,
			# due to profile activation being suspended.
			state = _("Can't change the active profile while an NVDA dialog is open")
		elif config.conf.profiles[-1].name == name:
			config.conf.manualActivateProfile(None)
			# Translators: a message when a configuration profile is manually deactivated.
			# {profile} is replaced with the profile's name.
			state = _("{profile} profile deactivated").format(profile=name)
		else:
			config.conf.manualActivateProfile(name)
			# Translators: a message when a configuration profile is manually activated.
			# {profile} is replaced with the profile's name.
			state = _("{profile} profile activated").format(profile=name)
		ui.message(state)

	@classmethod
	def addScriptForProfile(cls, name):
		"""Adds a script for the given configuration profile.
		This method will not check a profile's existence.
		@param name: The name of the profile to add a script for.
		@type name: str
		"""
		script = lambda self, gesture: cls._profileScript(name)
		funcName = script.__name__ = "script_%s" % cls._getScriptNameForProfile(name)  # noqa: UP031
		# Just set the doc string of the script, using the decorator is overkill here.
		# Translators: The description shown in input help for a script that
		# activates or deactivates a config profile.
		# {profile} is replaced with the profile's name.
		script.__doc__ = _("Activates or deactivates the {profile} configuration profile").format(
			profile=name,
		)
		setattr(cls, funcName, script)

	@classmethod
	def removeScriptForProfile(cls, name):
		"""Removes a script for the given configuration profile.
		@param name: The name of the profile to remove a script for.
		@type name: str
		"""
		scriptName = cls._getScriptNameForProfile(name)
		cls._moveGesturesForProfileActivationScript(scriptName)
		delattr(cls, "script_%s" % scriptName)  # noqa: UP031

	@classmethod
	def _moveGesturesForProfileActivationScript(cls, oldScriptName, newScriptName=None):
		"""Patches the user gesture map to reflect updates to profile scripts.
		@param oldScriptName: The current name of the profile activation script.
		@type oldScriptName: str
		@param newScriptName: The new name for the profile activation script, if any.
			if C{None}, the gestures are only removed for the current profile script.
		@type newScriptName: str
		"""
		gestureMap = inputCore.manager.userGestureMap
		for scriptCls, gesture, scriptName in gestureMap.getScriptsForAllGestures():
			if scriptName != oldScriptName:
				continue
			moduleName = scriptCls.__module__
			className = scriptCls.__name__
			gestureMap.remove(gesture, moduleName, className, scriptName)
			if newScriptName is not None:
				gestureMap.add(gesture, moduleName, className, newScriptName)
		try:
			gestureMap.save()
		except:  # noqa: E722
			log.debugWarning("Couldn't save user gesture map after renaming profile script", exc_info=True)

	@classmethod
	def updateScriptForRenamedProfile(cls, oldName, newName):
		"""Removes a script for the oldName configuration profile,
		and adds a new script for newName.
		Existing gestures in the gesture map are moved from the oldName to the newName profile.
		@param oldName: The current name of the profile.
		@type oldName: str
		@param newName: The new name for the profile.
		@type newName: str
		"""
		oldScriptName = cls._getScriptNameForProfile(oldName)
		newScriptName = cls._getScriptNameForProfile(newName)
		cls._moveGesturesForProfileActivationScript(oldScriptName, newScriptName)
		delattr(cls, "script_%s" % oldScriptName)  # noqa: UP031
		cls.addScriptForProfile(newName)


#: The single instance for the configuration profile activation commands.
#: @type: L{ConfigProfileActivationCommands}
configProfileActivationCommands = ConfigProfileActivationCommands()
