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
	_getSpeechAndSoundForBatteryStatus,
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

	@parameterized.expand(
		[
			(PowerStatusNotification.OFF, False, False),
			(PowerStatusNotification.MESSAGE, False, True),
			(PowerStatusNotification.SOUND, True, False),
			(PowerStatusNotification.MESSAGE_AND_SOUND, True, True),
		],
	)
	def test_notificationModes(
		self,
		mode: PowerStatusNotification,
		hasSound: bool,
		hasMessage: bool,
	) -> None:
		self.generalConfig["powerStatusNotification"] = mode.value
		expected = []
		for state, sound, message in (
			(PowerState.AC_ONLINE, "powerConnected.wav", "Plugged in 75 percent"),
			(PowerState.AC_OFFLINE, "powerDisconnected.wav", "Unplugged 75 percent"),
		):
			self.status.ACLineStatus = state
			self.status.BatteryLifePercent = 75
			_powerTracking.reportACStateChange()
			_powerTracking.reportACStateChange()
			self.status.BatteryLifePercent = 72
			_powerTracking.reportACStateChange()
			if hasSound:
				expected.append(call.sound(os.path.join(globalVars.appDir, "waves", sound)))
			if hasMessage:
				expected.append(call.message(message))
			self.assertEqual(self.output.mock_calls, expected)
			self.assertEqual(_powerTracking._powerState, state)

	@parameterized.expand([(PowerStatusNotification.OFF,), (PowerStatusNotification.SOUND,)])
	def test_manualQueryRemainsSpoken(self, mode: PowerStatusNotification) -> None:
		self.generalConfig["powerStatusNotification"] = mode.value
		_powerTracking.reportCurrentBatteryStatus()
		self.assertEqual(self.output.mock_calls, [call.message("75 percent Plugged in")])

	@parameterized.expand(
		[
			(None,),
			(SystemPowerStatus(BatteryFlag=BatteryFlag.UNKNOWN),),
			(SystemPowerStatus(BatteryFlag=BatteryFlag.NO_SYSTEM_BATTERY),),
			(SystemPowerStatus(ACLineStatus=PowerState.UNKNOWN),),
		],
	)
	def test_unavailableStatus(self, status: SystemPowerStatus | None) -> None:
		self.getStatus.return_value = status
		for mode in PowerStatusNotification.__members__.values():
			with self.subTest(mode=mode):
				self.generalConfig["powerStatusNotification"] = mode.value
				_powerTracking._powerState = PowerState.AC_OFFLINE
				self.output.reset_mock()
				_powerTracking.reportACStateChange()
				expected = (
					[call.message(ANY)]
					if mode in (PowerStatusNotification.MESSAGE, PowerStatusNotification.MESSAGE_AND_SOUND)
					else []
				)
				self.assertEqual(self.output.mock_calls, expected)

	@parameterized.expand(
		[
			(PowerStatusNotification.SOUND, [call.sound(ANY)]),
			(
				PowerStatusNotification.MESSAGE_AND_SOUND,
				[call.sound(ANY), call.message("Plugged in 75 percent")],
			),
		],
	)
	def test_soundFailure(
		self,
		mode: PowerStatusNotification,
		expected: list,
	) -> None:
		self.generalConfig["powerStatusNotification"] = mode.value
		self.output.sound.side_effect = OSError("Audio device unavailable")
		_powerTracking.reportACStateChange()
		_powerTracking.reportACStateChange()
		self.assertEqual(self.output.mock_calls, expected)


class Test_GetSpeechAndSoundForBatteryStatus(unittest.TestCase):
	def setUp(self) -> None:
		self.testPowerStatus = cast(
			SystemPowerStatus,
			MagicMock(SystemPowerStatus()),
		)

	def test_fetch_status_fetchFailed(self):
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=None,
			context=_ReportContext.FETCH_STATUS,
			oldPowerState=PowerState.UNKNOWN,
			notification=PowerStatusNotification.OFF,
		)
		self.assertEqual(
			["Unknown power status"],
			actualSpeech,
		)

	def test_fetch_status_fetchSuccessful_unknownPowerStatus(self):
		self.testPowerStatus.BatteryFlag = BatteryFlag.UNKNOWN
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.FETCH_STATUS,
			oldPowerState=PowerState.UNKNOWN,
			notification=PowerStatusNotification.OFF,
		)
		self.assertEqual(
			["Unknown power status"],
			actualSpeech,
		)

	def test_fetch_status_fetchSuccessful_noSystemBattery(self):
		self.testPowerStatus.BatteryFlag = 0 ^ BatteryFlag.NO_SYSTEM_BATTERY
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.FETCH_STATUS,
			oldPowerState=PowerState.UNKNOWN,
			notification=PowerStatusNotification.OFF,
		)
		self.assertEqual(
			["No system battery"],
			actualSpeech,
		)

	def test_fetch_status_full_report(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifeTime = 3660
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.FETCH_STATUS,
			oldPowerState=PowerState.AC_OFFLINE,
			notification=PowerStatusNotification.OFF,
		)
		self.assertEqual(
			["1 percent", "1 hour and 1 minute remaining", "Unplugged"],
			actualSpeech,
		)

	def test_ac_status_change_statusUnchanged_ignore(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_OFFLINE,
			notification=PowerStatusNotification.MESSAGE,
		)
		self.assertEqual(
			[],
			actualSpeech,
		)

	def test_ac_status_change_statusChanged_connected(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_ONLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifeTime = 3660
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_OFFLINE,
			notification=PowerStatusNotification.MESSAGE,
		)
		self.assertEqual(
			["Plugged in", "1 percent", "1 hour and 1 minute remaining"],
			actualSpeech,
		)

	def test_ac_status_change_statusChanged_disconnected(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifeTime = 3660
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_ONLINE,
			notification=PowerStatusNotification.MESSAGE,
		)
		self.assertEqual(
			["Unplugged", "1 percent", "1 hour and 1 minute remaining"],
			actualSpeech,
		)

	def test_ac_status_change_batteryLifetimeUnknown(self):
		self.testPowerStatus.ACLineStatus = PowerState.AC_OFFLINE
		self.testPowerStatus.BatteryFlag = BatteryFlag.HIGH
		self.testPowerStatus.BatteryLifeTime = BATTERY_LIFE_TIME_UNKNOWN
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_ONLINE,
			notification=PowerStatusNotification.MESSAGE,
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
		actualSpeech, _ = _getSpeechAndSoundForBatteryStatus(
			systemPowerStatus=self.testPowerStatus,
			context=_ReportContext.AC_STATUS_CHANGE,
			oldPowerState=PowerState.AC_ONLINE,
			notification=PowerStatusNotification.MESSAGE,
		)
		self.assertEqual(
			["Unplugged", "7 percent"],
			actualSpeech,
		)
