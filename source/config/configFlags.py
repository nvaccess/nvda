# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2022-2026 NV Access Limited, Cyrille Bougot, Cary-rowen
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Flags used to define the possible values for an option in the configuration.
Use Flag.MEMBER.value to set a new value or compare with an option in the config;
use Flag.MEMBER.displayString in the UI for a translatable description of this member.

When creating new parameter options, consider using F{FeatureFlag} which explicitely defines
the default value.
"""

from typing import TYPE_CHECKING  # noqa: I001
from enum import unique, verify, CONTINUOUS
from logHandler import Logger
from utils.displayString import (
	DisplayStringFlag,
	DisplayStringIntEnum,
	DisplayStringStrEnum,
	DisplayStringIntFlag,
)

if TYPE_CHECKING:
	import _remoteClient


@unique
class NVDAKey(DisplayStringIntFlag):
	"""IntFlag enumeration containing the possible config values for "Select NVDA Modifier Keys" option in
	keyboard settings.

	Use NVDAKey.MEMBER.value to compare with the config;
	the config stores a bitwise combination of one or more of these values.
	use NVDAKey.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	CAPS_LOCK = 1
	NUMPAD_INSERT = 2
	EXTENDED_INSERT = 4

	@property
	def _displayStringLabels(self):
		# Imported lazily since this module is imported before gettext translation is installed.
		from keyLabels import localizedKeyLabels

		return {
			NVDAKey.CAPS_LOCK: localizedKeyLabels["capslock"],
			NVDAKey.NUMPAD_INSERT: localizedKeyLabels["numpadinsert"],
			NVDAKey.EXTENDED_INSERT: localizedKeyLabels["insert"],
		}


@unique
class PowerStatusNotification(DisplayStringIntFlag):
	"""How to notify the user when external power is connected or disconnected."""

	OFF = 0b0
	MESSAGE = 0b01
	SOUND = 0b10
	MESSAGE_AND_SOUND = MESSAGE | SOUND

	@property
	def _displayStringLabels(self) -> dict[PowerStatusNotification, str]:
		return {
			# Translators: A choice for power status notifications in General settings.
			PowerStatusNotification.OFF: _("Off"),
			# Translators: A choice for power status notifications in General settings, using speech and braille.
			PowerStatusNotification.MESSAGE: _("Message"),
			# Translators: A choice for power status notifications in General settings.
			PowerStatusNotification.SOUND: _("Sound"),
			# Translators: A choice for power status notifications in General settings, using speech, braille and sound.
			PowerStatusNotification.MESSAGE_AND_SOUND: _("Message and sound"),
		}


@unique
class TypingEcho(DisplayStringIntEnum):
	"""Enumeration containing the possible config values for typing echo (characters and words).

	Use TypingEcho.MEMBER.value to compare with the config;
	use TypingEcho.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	OFF = 0
	EDIT_CONTROLS = 1
	ALWAYS = 2

	@property
	def _displayStringLabels(self):
		return {
			# Translators: One of the choices for typing echo in keyboard settings
			TypingEcho.OFF: _("Off"),
			# Translators: One of the choices for typing echo in keyboard settings
			TypingEcho.EDIT_CONTROLS: _("Only in edit controls"),
			# Translators: One of the choices for typing echo in keyboard settings
			TypingEcho.ALWAYS: _("Always"),
		}


@unique
class ShowMessages(DisplayStringIntEnum):
	"""Enumeration containing the possible config values for "Show messages" option in braille settings.

	Use ShowMessages.MEMBER.value to compare with the config;
	use ShowMessages.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	DISABLED = 0
	USE_TIMEOUT = 1
	SHOW_INDEFINITELY = 2

	@property
	def _displayStringLabels(self):
		return {
			# Translators: One of the show states of braille messages
			# (the disabled mode turns off showing of braille messages completely).
			ShowMessages.DISABLED: _("Disabled"),
			# Translators: One of the show states of braille messages
			# (the timeout mode shows messages for the specific time).
			ShowMessages.USE_TIMEOUT: _("Use timeout"),
			# Translators: One of the show states of braille messages
			# (the indefinitely mode prevents braille messages from disappearing automatically).
			ShowMessages.SHOW_INDEFINITELY: _("Show indefinitely"),
		}


@unique
class TetherTo(DisplayStringStrEnum):
	"""Enumeration containing the possible config values for "Tether to" option in braille settings.

	Use TetherTo.MEMBER.value to compare with the config;
	use TetherTo.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	AUTO = "auto"
	FOCUS = "focus"
	REVIEW = "review"

	@property
	def _displayStringLabels(self):
		return {
			# Translators: The label for a braille setting indicating that braille should be
			# tethered to focus or review cursor automatically.
			TetherTo.AUTO: _("automatically"),
			# Translators: The label for a braille setting indicating that braille should be tethered to focus.
			TetherTo.FOCUS: _("to focus"),
			# Translators: The label for a braille setting indicating that braille should be tethered
			# to the review cursor.
			TetherTo.REVIEW: _("to review"),
		}


@unique
class BrailleMode(DisplayStringStrEnum):
	"""Enumeration containing the possible config values for "Braille mode" option in braille settings.
	Use BrailleMode.MEMBER.value to compare with the config;
	use BrailleMode.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	FOLLOW_CURSORS = "followCursors"
	SPEECH_OUTPUT = "speechOutput"

	@property
	def _displayStringLabels(self) -> dict[BrailleMode, str]:
		return {
			# Translators: The label for a braille mode
			BrailleMode.FOLLOW_CURSORS: _("follow cursors"),
			# Translators: The label for a braille mode
			BrailleMode.SPEECH_OUTPUT: _("display speech output"),
		}


@unique
class ReportLineIndentation(DisplayStringIntEnum):
	"""Enumeration containing the possible config values to report line indent.

	Use ReportLineIndentation.MEMBER.value to compare with the config;
	use ReportLineIndentation.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	OFF = 0
	SPEECH = 1
	TONES = 2
	SPEECH_AND_TONES = 3

	@property
	def _displayStringLabels(self):
		return {
			# Translators: A choice in a combo box in the document formatting dialog to report No line Indentation.
			ReportLineIndentation.OFF: pgettext("line indentation setting", "Off"),
			# Translators: A choice in a combo box in the document formatting dialog to report indentation
			# with Speech.
			ReportLineIndentation.SPEECH: pgettext("line indentation setting", "Speech"),
			# Translators: A choice in a combo box in the document formatting dialog to report indentation
			# with tones.
			ReportLineIndentation.TONES: pgettext("line indentation setting", "Tones"),
			ReportLineIndentation.SPEECH_AND_TONES: pgettext(
				"line indentation setting",
				# Translators: A choice in a combo box in the document formatting dialog to report indentation with both
				# Speech and tones.
				"Both Speech and Tones",
			),
		}


@unique
class ReportSpellingErrors(DisplayStringIntFlag):
	"""IntFlag enumeration containing the possible config values to report spelling errors while reading.

	Use ReportSpellingErrors.MEMBER.value to compare with the config;
	the config stores a bitwise combination of zero, one or more of these values.
	Use ReportSpellingErrors.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	OFF = 0b0
	SPEECH = 0b1
	SOUND = 0b10
	SPEECH_AND_SOUND = SPEECH | SOUND
	BRAILLE = 0b100

	@property
	def _displayStringLabels(self) -> dict[ReportSpellingErrors, str]:
		return {
			# Translators: A value reported by the cycle script defining how spelling errors are reported.
			ReportSpellingErrors.OFF: pgettext("reportSpellingErrorsSetting", "Off"),
			# Translators: A value reported by the cycle script defining how spelling errors are reported, also used
			# as choice in a checklist box in the document formatting dialog to report spelling errors with speech.
			ReportSpellingErrors.SPEECH: pgettext("reportSpellingErrorsSetting", "Speech"),
			# Translators: A value reported by the cycle script defining how spelling errors are reported, also used
			# as choice in a checklist box in the document formatting dialog to report spelling errors with a sound.
			ReportSpellingErrors.SOUND: pgettext("reportSpellingErrorsSetting", "Sound"),
			ReportSpellingErrors.SPEECH_AND_SOUND: pgettext(
				"reportSpellingErrorsSetting",
				# Translators: A value reported by the cycle script defining how spelling errors are reported.
				"Speech and sound",
			),
			# Translators: A value used as choice in a checklist box in the document formatting dialog to report spelling errors in braille.
			ReportSpellingErrors.BRAILLE: pgettext("reportSpellingErrorsSetting", "Braille"),
		}


@unique
class ReportTableHeaders(DisplayStringIntEnum):
	"""Enumeration containing the possible config values to report table headers.

	Use ReportTableHeaders.MEMBER.value to compare with the config;
	use ReportTableHeaders.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	OFF = 0
	ROWS_AND_COLUMNS = 1
	ROWS = 2
	COLUMNS = 3

	@property
	def _displayStringLabels(self):
		return {
			# Translators: This is the label for a combobox in the
			# document formatting settings panel.
			ReportTableHeaders.OFF: _("Off"),
			# Translators: This is the label for a combobox in the
			# document formatting settings panel.
			ReportTableHeaders.ROWS_AND_COLUMNS: _("Rows and columns"),
			# Translators: This is the label for a combobox in the
			# document formatting settings panel.
			ReportTableHeaders.ROWS: _("Rows"),
			# Translators: This is the label for a combobox in the
			# document formatting settings panel.
			ReportTableHeaders.COLUMNS: _("Columns"),
		}


@unique
class ReportCellBorders(DisplayStringIntEnum):
	"""Enumeration containing the possible config values to report cell borders.

	Use ReportCellBorders.MEMBER.value to compare with the config;
	use ReportCellBorders.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	OFF = 0
	STYLE = 1
	COLOR_AND_STYLE = 2

	@property
	def _displayStringLabels(self):
		return {
			# Translators: This is the label for a combobox in the
			# document formatting settings panel.
			ReportCellBorders.OFF: _("Off"),
			# Translators: This is the label for a combobox in the
			# document formatting settings panel.
			ReportCellBorders.STYLE: _("Styles"),
			# Translators: This is the label for a combobox in the
			# document formatting settings panel.
			ReportCellBorders.COLOR_AND_STYLE: _("Both Colors and Styles"),
		}


class AddonsAutomaticUpdate(DisplayStringStrEnum):
	NOTIFY = "notify"
	UPDATE = "update"
	DISABLED = "disabled"

	@property
	def _displayStringLabels(self):
		return {
			# Translators: This is a label for the automatic update behaviour for add-ons.
			# It will notify the user when updates are available.
			self.NOTIFY: _("Notify"),
			# Translators: This is a label for the automatic update behaviour for add-ons.
			self.UPDATE: _("Update Automatically"),
			# Translators: This is a label for the automatic update behaviour for add-ons.
			self.DISABLED: _("Disabled"),
		}


@unique
class OutputMode(DisplayStringIntFlag):
	"""Enumeration for ways to output information, such as formatting.
	Use OutputMode.MEMBER.value to compare with the config;
	use OutputMode.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	OFF = 0b0
	SPEECH = 0b01
	BRAILLE = 0b10
	SPEECH_AND_BRAILLE = SPEECH | BRAILLE

	@property
	def _displayStringLabels(self):
		return {
			# Translators: A label for an option to choose a method of reporting information, e.g. font attributes.
			self.OFF: _("Off"),
			# Translators: A label for an option to choose a method of reporting information, e.g. font attributes.
			self.SPEECH: _("Speech"),
			# Translators: A label for an option to choose a method of reporting information, e.g. font attributes.
			self.BRAILLE: _("Braille"),
			# Translators: A label for an option to choose a method of reporting information, e.g. font attributes.
			self.SPEECH_AND_BRAILLE: _("Speech and braille"),
		}


class ParagraphStartMarker(DisplayStringStrEnum):
	NONE = ""
	SPACE = " "
	PILCROW = "¶"

	@property
	def _displayStringLabels(self):
		return {
			# Translators: This is a label for a paragraph start marker.
			self.NONE: pgettext("paragraphMarker", "No paragraph start marker (default)"),
			# Translators: This is a label for a paragraph start marker.
			self.SPACE: pgettext("paragraphMarker", "Double space (  )"),
			# Translators: This is a label for a paragraph start marker.
			# Pilcrow is a symbol also known as "paragraph symbol" or "paragraph marker".
			# Ensure this is consistent with other strings with the context "paragraphMarker".
			self.PILCROW: pgettext("paragraphMarker", "Pilcrow (¶)"),
		}


class ReportNotSupportedLanguage(DisplayStringStrEnum):
	SPEECH = "speech"
	BEEP = "beep"
	OFF = "off"

	@property
	def _displayStringLabels(self) -> dict[ReportNotSupportedLanguage, str]:
		return {
			# Translators: A label for an option to report when the language of the text being read is not supported by the current synthesizer.
			self.SPEECH: pgettext("reportLanguage", "Speech"),
			# Translators: A label for an option to report when the language of the text being read is not supported by the current synthesizer.
			self.BEEP: pgettext("reportLanguage", "Beep"),
			# Translators: A label for an option to report when the language of the text being read is not supported by the current synthesizer.
			self.OFF: pgettext("reportLanguage", "Off"),
		}


@verify(CONTINUOUS)
class RemoteConnectionMode(DisplayStringIntEnum):
	"""Enumeration containing the possible remote connection modes (roles for connected clients).

	Use RemoteConnectionMode.MEMBER.value to compare with the config;
	use RemoteConnectionMode.MEMBER.displayString in the UI for a translatable description of this member.

	Note: This datatype has been chosen as it may be desireable to implement further roles in future.
	For instance, an "observer" role, which is neither controlling or controlled, but which allows the user to listen to the other computers in the channel.
	"""

	FOLLOWER = 0
	LEADER = 1

	@property
	def _displayStringLabels(self):
		return {
			# Translators: Option that allows this computer to be controlled by the remote computer.
			RemoteConnectionMode.FOLLOWER: pgettext("remote", "Allow this computer to be controlled"),
			# Translators: Option that allows this computer to control the remote computer.
			RemoteConnectionMode.LEADER: pgettext("remote", "Control another computer"),
		}

	def toConnectionMode(self) -> _remoteClient.connectionInfo.ConnectionMode:
		from _remoteClient.connectionInfo import ConnectionMode

		match self:
			case RemoteConnectionMode.LEADER:
				return ConnectionMode.LEADER
			case RemoteConnectionMode.FOLLOWER:
				return ConnectionMode.FOLLOWER


@verify(CONTINUOUS)
class RemoteServerType(DisplayStringFlag):
	"""Enumeration containing the possible types of Remote relay server.

	Use RemoteServerType.MEMBER.value to compare with the config;
	use RemoteServerType.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	EXISTING = False
	LOCAL = True

	@property
	def _displayStringLabels(self):
		return {
			# Translators: Use an existing Remote control server
			RemoteServerType.EXISTING: pgettext("remote", "Use existing"),
			# Translators: Use NVDA as the Remote control server
			RemoteServerType.LOCAL: pgettext("remote", "Host locally"),
		}


class LoggingLevel(DisplayStringIntEnum):
	"""Enumeration containing the possible logging levels.

	Use LoggingLevel.MEMBER.value to compare with the config;
	use LoggingLevel.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	OFF = Logger.OFF
	INFO = Logger.INFO
	DEBUGWARNING = Logger.DEBUGWARNING
	IO = Logger.IO
	DEBUG = Logger.DEBUG
	DEBUG_UNREDACTED = Logger.DEBUG_UNREDACTED

	@property
	def _displayStringLabels(self) -> dict[int, str]:
		return {
			# Translators: One of the log levels of NVDA (the disabled mode turns off logging completely).
			self.OFF: _("disabled"),
			# Translators: One of the log levels of NVDA (the info mode shows info as NVDA runs).
			self.INFO: _("info"),
			# Translators: One of the log levels of NVDA (the debug warning shows debugging messages and warnings as NVDA runs).
			self.DEBUGWARNING: _("debug warning"),
			# Translators: One of the log levels of NVDA (the input/output shows keyboard commands and/or braille commands as well as speech and/or braille output of NVDA).
			self.IO: _("input/output"),
			# Translators: One of the log levels of NVDA (the debug mode shows debug messages as NVDA runs).
			self.DEBUG: _("debug"),
			# Translators: One of the log levels of NVDA (the "debug (unredacted)" mode mode logs debug messages
			# without redacting secrets).
			self.DEBUG_UNREDACTED: _("debug (unredacted)"),
		}


@unique
class PlayErrorSound(DisplayStringIntEnum):
	"""Enumeration containing the possible config values to play a sound when an error is logged, depending on
	NVDA version type.

	Use PlayErrorSound.MEMBER.value to compare with the config;
	use PlayErrorSound.MEMBER.displayString in the UI for a translatable description of this member.
	"""

	ONLY_IN_TEST_VERSIONS = 0
	YES = 1
	NO = 2

	@property
	def _displayStringLabels(self):
		return {
			PlayErrorSound.ONLY_IN_TEST_VERSIONS: pgettext(
				"advanced.playErrorSound",
				# Translators: Label for a value in the Play a sound for logged errors combobox, in the Advanced settings.
				"Only in NVDA test versions",
			),
			# Translators: Label for a value in the Play a sound for logged errors combobox, in the Advanced settings.
			PlayErrorSound.YES: pgettext("advanced.playErrorSound", "Yes"),
			# Translators: Label for a value in the Play a sound for logged errors combobox, in the Advanced settings.
			PlayErrorSound.NO: pgettext("advanced.playErrorSound", "No"),
		}
