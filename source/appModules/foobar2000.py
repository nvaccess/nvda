# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2009-2026 NV Access Limited, Aleksey Sadovoy, James Teh, Joseph Lee, Tuukka Ojala,
# Bram Duvigneau, Cyrille Bougot
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

import re
from datetime import timedelta
from typing import (
	TYPE_CHECKING,
	NamedTuple,
)

import api
import appModuleHandler
import ui
from logHandler import log
from scriptHandler import script
from utils.localisation import TimeOutputFormat

if TYPE_CHECKING:
	from inputCore import InputGesture
	from NVDAObjects import NVDAObject

_timestampRe = re.compile(
		r"^"
		r"(?:(?P<D>[0-9]+)d )?"
		r"(?:(?P<HH_MM>[0-9]{1,2}):)?"  # if both HH_MM and MM match, the time is HH_MM:MM:SS in HH:MM:SS format
		r"(?:(?P<MM>[0-9]{1,2}):)?"  # if HH_MM matches and not MM, the time is HH_MM:SS in MM:SS format
		r"(?P<SS>[0-9]{1,2})"
		r"$",
	)

def _getTimeOutputFormat(timeStr: str) -> TimeOutputFormat | None:
	"""
	Attempts to find a suitable output format for a
	D HH:MM:SS, HH:MM:SS, MM:SS or SS -style interval.
	"""
	timeStr = timeStr.strip()
	match = _timestampRe.match(timeStr)
	if match is None:
		return None
	matchDict = match.groupdict()
	if matchDict["D"] == "1":
		return TimeOutputFormat.DAY
	elif matchDict["D"]:
		return TimeOutputFormat.DAYS
	elif matchDict["HH_MM"] and matchDict["MM"]:
		return TimeOutputFormat.HOURS
	elif matchDict["HH_MM"] and not matchDict["MM"]:
		return TimeOutputFormat.MINUTES
	elif matchDict["SS"]:
		return TimeOutputFormat.SECONDS
	else:
		log.error(f"Unexpected parsing format {timeStr}")
		return None


def _parseTimeStrToTimeDelta(timeStr: str) -> timedelta | None:
	"""
	Attempts to convert a time string to a timedelta for a
	D HH:MM:SS, HH:MM:SS, MM:SS or SS -style interval.

	Note days D must be less than or equal to 31.
	"""
	timeStr = timeStr.strip()
	outputFormat = _getTimeOutputFormat(timeStr)
	if outputFormat is None:
		return None

	match = _timestampRe.match(timeStr)
	if match is None:
		return None

	matchDict = match.groupdict()
	days = int(matchDict["D"]) if matchDict["D"] is not None else 0
	hours = 0
	minutes = 0
	seconds = int(matchDict["SS"])

	if matchDict["D"] is not None:
		if matchDict["HH_MM"] is None or matchDict["MM"] is None:
			return None
		hours = int(matchDict["HH_MM"])
		minutes = int(matchDict["MM"])
	elif matchDict["HH_MM"] and matchDict["MM"]:
		hours = int(matchDict["HH_MM"])
		minutes = int(matchDict["MM"])
	elif matchDict["HH_MM"]:
		minutes = int(matchDict["HH_MM"])

	if days > 31 or hours > 23 or minutes > 59 or seconds > 59:
		return None
	return timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)


def _parseTimeStrToOutputFormatted(timeStr: str) -> str | None:
	td = _parseTimeStrToTimeDelta(timeStr)
	if td is None:
		return td
	return TimeOutputFormat.parseTimeDeltaToFormatted(td)


class _StatusBarTimes(NamedTuple):
	"""
	A named tuple for holding the elapsed and total playing times from Foobar2000's status bar
	"""

	elapsed: str | None
	total: str | None


class AppModule(appModuleHandler.AppModule):
	_statusBar: NVDAObject | None = None

	def event_gainFocus(self, obj, nextHandler):
		if not self._statusBar:
			self._statusBar = api.getStatusBar()
		nextHandler()

	def getElapsedAndTotal(self) -> _StatusBarTimes:
		empty = _StatusBarTimes(None, None)
		if not self._statusBar:
			return empty
		statusBarContents = self._statusBar.firstChild.name
		try:
			playingTimes = statusBarContents.split("|")[4].split("/")
		except IndexError:
			return empty
		elapsed = playingTimes[0]
		if len(playingTimes) > 1:
			total = playingTimes[1]
		else:
			total = None
		return _StatusBarTimes(elapsed, total)

	def getElapsedAndTotalIfPlaying(self) -> _StatusBarTimes:
		elapsedAndTotalTime = self.getElapsedAndTotal()
		if elapsedAndTotalTime.elapsed is None and elapsedAndTotalTime.total is None:
			# Translators: Reported when no track is playing in Foobar 2000.
			ui.message(_("No track playing"))
		return elapsedAndTotalTime

	@script(
		# Translators: The description of an NVDA command for reading the remaining time of the currently playing
		# track in Foobar 2000.
		description=_("Reports the remaining time of the currently playing track, if any"),
		gesture="kb:control+shift+r",
		speakOnDemand=True,
	)
	def script_reportRemainingTime(self, gesture: "InputGesture"):
		elapsedTime, totalTime = self.getElapsedAndTotalIfPlaying()
		parsedElapsedTime = None
		parsedTotalTime = None
		if elapsedTime is not None and totalTime is not None:
			parsedElapsedTime = _parseTimeStrToTimeDelta(elapsedTime)
			parsedTotalTime = _parseTimeStrToTimeDelta(totalTime)

		if parsedElapsedTime is not None and parsedTotalTime is not None:
			remainingTime = parsedTotalTime - parsedElapsedTime
			remainingTimeFormatted = TimeOutputFormat.parseTimeDeltaToFormatted(remainingTime)
			ui.message(
				# Translators: Reported remaining time in Foobar2000
				_("{remainingTimeFormatted} remaining").format(remainingTimeFormatted=remainingTimeFormatted),
			)
		else:
			# Translators: Reported if the remaining time can not be calculated in Foobar2000
			ui.message(_("Remaining time not available"))

	@script(
		# Translators: The description of an NVDA command for reading the elapsed time of the currently playing
		# track in Foobar 2000.
		description=_("Reports the elapsed time of the currently playing track, if any"),
		gesture="kb:control+shift+e",
		speakOnDemand=True,
	)
	def script_reportElapsedTime(self, gesture: "InputGesture"):
		elapsedTime = self.getElapsedAndTotalIfPlaying().elapsed
		if elapsedTime:
			elapsedTime = _parseTimeStrToOutputFormatted(elapsedTime)
		if elapsedTime is not None:
			# Translators: Reported elapsed time in Foobar2000
			ui.message(_("{elapsedTime} elapsed").format(elapsedTime=elapsedTime))
		else:
			# Translators: Reported if the elapsed time is not available in Foobar2000
			ui.message(_("Elapsed time not available"))

	@script(
		# Translators: The description of an NVDA command for reading the length of the currently playing track in
		# Foobar 2000.
		description=_("Reports the length of the currently playing track, if any"),
		gesture="kb:control+shift+t",
		speakOnDemand=True,
	)
	def script_reportTotalTime(self, gesture: "InputGesture"):
		totalTime = self.getElapsedAndTotalIfPlaying().total
		if totalTime:
			totalTime = _parseTimeStrToOutputFormatted(totalTime)
		if totalTime is not None:
			# Translators: Reported remaining time in Foobar2000
			ui.message(_("{totalTime} total").format(totalTime=totalTime))
		else:
			# Translators: Reported if the total time is not available in Foobar2000
			ui.message(_("Total time not available"))
