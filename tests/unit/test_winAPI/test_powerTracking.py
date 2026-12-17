# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2022-2026 NV Access Limited, Cyrille Bougot, Cary-rowen
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

import os
import unittest
from typing import cast
from unittest.mock import ANY, MagicMock, call, patch

import globalVars
from config.configFlags import PowerStatusNotification
from parameterized import parameterized
from winAPI import _powerTracking
from winAPI._powerTracking import (
	BATTERY_LIFE_TIME_UNKNOWN,
	BatteryFlag,
	PowerState,
	SystemPowerStatus,
	_getSpeechForBatteryStatus,
	_ReportContext,
)


class TestPowerStatusNotifications(unittest.TestCase):
	def setUp(self) -> None:
		self.status = SystemPowerStatus(
			ACLineStatus=PowerState.AC_ONLINE,
			BatteryFlag=BatteryFlag.HIGH,
			BatteryLifePercent=75,
			BatteryLifeTime=BATTERY_LIFE_TIME_UNKNOWN,
		)
		self.generalConfig = {"powerStatusNotification": PowerStatusNotification.SOUND.value}
		self.enterContext(patch.object(_powerTracking.config, "conf", {"general": self.generalConfig}))
		self.enterContext(patch.object(_powerTracking, "_powerState", PowerState.AC_OFFLINE))
		self.getStatus = self.enterContext(
			patch.object(_powerTracking, "_getPowerStatus", return_value=self.status),
		)
		self.output = MagicMock()
		self.enterContext(patch("nvwave.playWaveFile", self.output.sound))
		self.enterContext(patch("ui.message", self.output.message))
		self.enterContext(patch("braille.handler.message", self.output.braille))

	@parameterized.expand([(mode,) for mode in PowerStatusNotification])
	def test_notificationModes(self, mode: PowerStatusNotification) -> None:
		self.generalConfig["powerStatusNotification"] = mode.value
		expected = []
		for state, sound, message in (
			(PowerState.AC_ONLINE, "powerConnected.wav", "Plugged in 75 percent"),
			(PowerState.AC_OFFLINE, "powerDisconnected.wav", "Unplugged 75 percent"),
		):
			self.status.ACLineStatus = state
			_powerTracking.reportACStateChange()
			if mode != PowerStatusNotification.SPEECH:
				expected.append(call.sound(os.path.join(globalVars.appDir, "waves", sound)))
			expected.append(
				call.braille(message) if mode == PowerStatusNotification.SOUND else call.message(message),
			)
		self.assertEqual(self.output.mock_calls, expected)

	@parameterized.expand(
		[
			(_ReportContext.FETCH_STATUS, SystemPowerStatus(ACLineStatus=PowerState.AC_ONLINE)),
			(_ReportContext.AC_STATUS_CHANGE, None),
			(_ReportContext.AC_STATUS_CHANGE, SystemPowerStatus(BatteryFlag=BatteryFlag.UNKNOWN)),
			(_ReportContext.AC_STATUS_CHANGE, SystemPowerStatus(BatteryFlag=BatteryFlag.NO_SYSTEM_BATTERY)),
			(_ReportContext.AC_STATUS_CHANGE, SystemPowerStatus(ACLineStatus=PowerState.UNKNOWN)),
		],
	)
	def test_statusReportsRemainSpoken(
		self,
		context: _ReportContext,
		status: SystemPowerStatus | None,
	) -> None:
		self.getStatus.return_value = status
		_powerTracking._reportPowerStatus(context)
		self.assertEqual(self.output.mock_calls, [call.message(ANY)])

	def test_soundFailurePreservesBrailleAndSuppressesDuplicateEvents(self) -> None:
		self.output.sound.side_effect = OSError("Audio device unavailable")
		_powerTracking.reportACStateChange()
		_powerTracking.reportACStateChange()
		self.assertEqual(self.output.mock_calls, [call.sound(ANY), call.braille("Plugged in 75 percent")])


class Test_GetSpeechForBatteryStatus(unittest.TestCase):
	def setUp(self) -> None:
		self.testPowerStatus = cast(
			SystemPowerStatus,
			MagicMock(SystemPowerStatus()),
		)

	def test_fetch_status_fetchFailed(self):
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=None,
			context=_ReportContext.FETCH_STATUS,
			oldPowerState=PowerState.UNKNOWN,
		)
		self.assertEqual(
			["Unknown power status"],
			actualSpeech,
		)

	def test_fetch_status_fetchSuccessful_unknownPowerStatus(self):
		self.testPowerStatus.BatteryFlag = BatteryFlag.UNKNOWN
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.FETCH_STATUS,
			oldPowerState=PowerState.UNKNOWN,
		)
		self.assertEqual(
			["Unknown power status"],
			actualSpeech,
		)

	def test_fetch_status_fetchSuccessful_noSystemBattery(self):
		self.testPowerStatus.BatteryFlag = 0 ^ BatteryFlag.NO_SYSTEM_BATTERY
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.FETCH_STATUS,
			oldPowerState=PowerState.UNKNOWN,
		)
		self.assertEqual(
			["No system battery"],
			actualSpeech,
		)

	def test_fetch_status_full_report(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifeTime = 3660
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.FETCH_STATUS,
			oldPowerState=PowerState.AC_OFFLINE,
		)
		self.assertEqual(
			["1 percent", "1 hour and 1 minute remaining", "Unplugged"],
			actualSpeech,
		)

	def test_ac_status_change_statusUnchanged_ignore(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_OFFLINE,
		)
		self.assertEqual(
			[],
			actualSpeech,
		)

	def test_ac_status_change_statusChanged_connected(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_ONLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifeTime = 3660
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_OFFLINE,
		)
		self.assertEqual(
			["Plugged in", "1 percent", "1 hour and 1 minute remaining"],
			actualSpeech,
		)

	def test_ac_status_change_statusChanged_disconnected(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifeTime = 3660
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_ONLINE,
		)
		self.assertEqual(
			["Unplugged", "1 percent", "1 hour and 1 minute remaining"],
			actualSpeech,
		)

	def test_ac_status_change_batteryLifetimeUnknown(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifeTime = BATTERY_LIFE_TIME_UNKNOWN
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_ONLINE,
		)
		self.assertEqual(
			["Unplugged", "1 percent"],
			actualSpeech,
		)

	def test_ac_status_change_batteryLifePercent(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifePercent = 7
		self.testPowerStatus.BatteryLifeTime = BATTERY_LIFE_TIME_UNKNOWN
		actualSpeech = _getSpeechForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_ONLINE,
		)
		self.assertEqual(
			["Unplugged", "7 percent"],
			actualSpeech,
		)
