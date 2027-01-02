# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2022-2026 NV Access Limited, Cyrille Bougot, Leonard de Ruijter, Cary-rowen, Andrew Johnson
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

import enum
import io
import logging
import os
import tempfile
import typing
import unittest
from collections.abc import Callable, Generator
from unittest.mock import MagicMock, mock_open, patch

import configobj
import configobj.validate
import globalVars
import logHandler
import yaml
from config import (
	AggregatedSection,
	ConfigManager,
	featureFlag,
)
from config.configFlags import (
	NVDAKey,
	OutputMode,
	ReportCellBorders,
	ReportLineIndentation,
	ReportSpellingErrors,
	ShowMessages,
	TetherTo,
)
from config.configSections import (
	_customSections,
	_loadCustomSections,
)
from config.configSpec import confspec
from config.featureFlag import (
	FeatureFlag,
)
from config.featureFlagEnums import (
	BoolFlag,
	getAvailableEnums,
)
from config.profileUpgradeSteps import (
	_friendlyNameToEndpointId,
	_upgradeConfigFrom_8_to_9_cellBorders,
	_upgradeConfigFrom_8_to_9_lineIndent,
	_upgradeConfigFrom_8_to_9_showMessages,
	_upgradeConfigFrom_8_to_9_tetherTo,
	upgradeConfigFrom_9_to_10,
	upgradeConfigFrom_11_to_12,
	upgradeConfigFrom_13_to_14,
	upgradeConfigFrom_16_to_17,
	upgradeConfigFrom_17_to_18,
	upgradeConfigFrom_18_to_19,
	upgradeConfigFrom_21_to_22,
)
from pycaw.constants import DEVICE_STATE
from utils.displayString import (
	DisplayStringEnum,
)
from utils.mmdevice import AudioOutputDevice


class Config_FeatureFlagEnums_getAvailableEnums(unittest.TestCase):
	def test_knownEnumsReturned(self):
		self.assertTrue(
			set(getAvailableEnums()).issuperset(
				{
					("BoolFlag", BoolFlag),
				},
			),
		)

	def test_allEnumsHaveDefault(self):
		noDefault = []
		for name, klass in getAvailableEnums():
			if not hasattr(klass, "DEFAULT"):
				noDefault.append((name, klass))
		self.assertEqual(noDefault, [])


class Config_FeatureFlag_specTransform(unittest.TestCase):
	def test_defaultGetsAdded(self):
		self.assertEqual(
			featureFlag._transformSpec_AddFeatureFlagDefault(
				'featureFlag(behaviorOfDefault="disabled", optionsEnum="BoolFlag")',
				behaviorOfDefault="disabled",
				optionsEnum="BoolFlag",
				# note: configObj treats param 'default' specially, it isn't passed through as a kwarg.
			),
			'_featureFlag(optionsEnum="BoolFlag", behaviorOfDefault="DISABLED", default="DEFAULT")',
		)

	def test_behaviorOfDefaultGetsKept(self):
		self.assertEqual(
			featureFlag._transformSpec_AddFeatureFlagDefault(
				'featureFlag(behaviorOfDefault="enabled", optionsEnum="BoolFlag")',
				behaviorOfDefault="enabled",
				optionsEnum="BoolFlag",
			),
			'_featureFlag(optionsEnum="BoolFlag", behaviorOfDefault="ENABLED", default="DEFAULT")',
		)

	def test_paramDefaultIsError(self):
		with self.assertRaises(configobj.validate.VdtParamError):
			featureFlag._transformSpec_AddFeatureFlagDefault(
				'featureFlag(behaviorOfDefault="disabled", optionsEnum="BoolFlag", default="enabled")',
				behaviorOfDefault="disabled",
				optionsEnum="BoolFlag",
				# note: configObj treats param 'default' specially, it isn't passed through as a kwarg.
			)

	def test_behaviorOfDefaultMissingIsError(self):
		with self.assertRaises(configobj.validate.VdtParamError):
			featureFlag._transformSpec_AddFeatureFlagDefault(
				'featureFlag(optionsEnum="BoolFlag")',
				optionsEnum="BoolFlag",
			)

	def test_optionsEnumMissingIsError(self):
		with self.assertRaises(configobj.validate.VdtParamError):
			featureFlag._transformSpec_AddFeatureFlagDefault(
				'featureFlag(behaviorOfDefault="enabled")',
				behaviorOfDefault="enabled",
			)

	def test_argsMissingIsError(self):
		with self.assertRaises(configobj.validate.VdtParamError):
			featureFlag._transformSpec_AddFeatureFlagDefault(
				"featureFlag()",
			)

	def test_behaviorOfDefaultTypeMustBeStr(self):
		with self.assertRaises(configobj.validate.VdtParamError):
			featureFlag._transformSpec_AddFeatureFlagDefault(
				'featureFlag(behaviorOfDefault=True, optionsEnum="BoolFlag")',
				behaviorOfDefault=True,
				optionsEnum="BoolFlag",
			)

	def test_tooManyParamsIsError(self):
		with self.assertRaises(configobj.validate.VdtParamError):
			featureFlag._transformSpec_AddFeatureFlagDefault(
				'featureFlag(behaviorOfDefault="enabled", optionsEnum="BoolFlag", someOther=True)',
				behaviorOfDefault="enabled",
				optionsEnum="BoolFlag",
				someOther=True,
			)

	def test_optionsEnumMustBeKnown(self):
		with self.assertRaises(configobj.validate.VdtParamError):
			featureFlag._transformSpec_AddFeatureFlagDefault(
				'featureFlag(behaviorOfDefault="enabled", optionsEnum="UnknownEnumClass", someOther=True)',
				behaviorOfDefault="enabled",
				optionsEnum="UnknownEnumClass",
				someOther=True,
			)


class Config_FeatureFlag_validateFeatureFlag(unittest.TestCase):
	def assertFeatureFlagState(
		self,
		flag: FeatureFlag,
		enumType: type,
		value: enum.Enum,
		behaviorOfDefault: enum.Enum,
		calculatedValue: bool,
	) -> None:
		self.assertIsInstance(flag.value, enumType, msg="Wrong enum type created")
		self.assertIsInstance(value, enumType, msg="Test error: wrong enum type for checking value")
		self.assertIsInstance(
			behaviorOfDefault,
			enumType,
			msg="Test error: wrong enum type for checking behaviorOfDefault",
		)

		self.assertEqual(bool(flag), calculatedValue, msg="Calculated value for behaviour is unexpected")
		self.assertEqual(flag.value, value, msg="Flag value is unexpected")
		self.assertEqual(
			flag.behaviorOfDefault,
			behaviorOfDefault,
			msg="Flag behaviorOfDefault value is unexpected",
		)
		self.assertEqual(
			str(flag),  # conversion to string required to save to config.
			value.name.upper(),
			msg="Flag string conversion not as expected",
		)

	def test_enabled_lower(self):
		flag = featureFlag._validateConfig_featureFlag(
			"enabled",
			behaviorOfDefault="disabled",
			optionsEnum=BoolFlag.__name__,
		)
		self.assertFeatureFlagState(
			flag,
			enumType=BoolFlag,
			value=BoolFlag.ENABLED,
			behaviorOfDefault=BoolFlag.DISABLED,
			calculatedValue=True,
		)

	def test_enabled_upper(self):
		flag = featureFlag._validateConfig_featureFlag(
			"ENABLED",
			behaviorOfDefault="disabled",
			optionsEnum=BoolFlag.__name__,
		)
		self.assertFeatureFlagState(
			flag,
			enumType=BoolFlag,
			value=BoolFlag.ENABLED,
			behaviorOfDefault=BoolFlag.DISABLED,
			calculatedValue=True,
		)

	def test_disabled_lower(self):
		flag = featureFlag._validateConfig_featureFlag(
			"disabled",
			behaviorOfDefault="enabled",
			optionsEnum=BoolFlag.__name__,
		)
		self.assertFeatureFlagState(
			flag,
			enumType=BoolFlag,
			value=BoolFlag.DISABLED,
			behaviorOfDefault=BoolFlag.ENABLED,
			calculatedValue=False,
		)

	def test_disabled_upper(self):
		flag = featureFlag._validateConfig_featureFlag(
			"DISABLED",
			behaviorOfDefault="enabled",
			optionsEnum=BoolFlag.__name__,
		)
		self.assertFeatureFlagState(
			flag,
			enumType=BoolFlag,
			value=BoolFlag.DISABLED,
			behaviorOfDefault=BoolFlag.ENABLED,
			calculatedValue=False,
		)

	def test_default_lower(self):
		flag = featureFlag._validateConfig_featureFlag(
			"default",
			behaviorOfDefault="enabled",
			optionsEnum=BoolFlag.__name__,
		)
		self.assertFeatureFlagState(
			flag,
			enumType=BoolFlag,
			value=BoolFlag.DEFAULT,
			behaviorOfDefault=BoolFlag.ENABLED,
			calculatedValue=True,
		)

	def test_default_upper(self):
		flag = featureFlag._validateConfig_featureFlag(
			"DEFAULT",
			behaviorOfDefault="enabled",
			optionsEnum=BoolFlag.__name__,
		)
		self.assertFeatureFlagState(
			flag,
			enumType=BoolFlag,
			value=BoolFlag.DEFAULT,
			behaviorOfDefault=BoolFlag.ENABLED,
			calculatedValue=True,
		)

	def test_empty_raises(self):
		with self.assertRaises(configobj.validate.ValidateError):
			featureFlag._validateConfig_featureFlag(
				"",  # Given our usage of ConfigObj, this situation is unexpected.
				behaviorOfDefault="disabled",
				optionsEnum=BoolFlag.__name__,
			)

	def test_None_raises(self):
		with self.assertRaises(configobj.validate.ValidateError):
			featureFlag._validateConfig_featureFlag(
				None,  # Given our usage of ConfigObj, this situation is unexpected.
				behaviorOfDefault="disabled",
				optionsEnum=BoolFlag.__name__,
			)

	def test_invalid_raises(self):
		with self.assertRaises(configobj.validate.ValidateError):
			featureFlag._validateConfig_featureFlag(
				"invalid",  # must be a valid member of BoolFlag
				behaviorOfDefault="disabled",
				optionsEnum=BoolFlag.__name__,
			)


class Config_FeatureFlag_with_BoolFlag(unittest.TestCase):
	def test_Enabled_DisabledByDefault(self):
		f = FeatureFlag(value=BoolFlag.ENABLED, behaviorOfDefault=BoolFlag.DISABLED)
		self.assertEqual(True, bool(f))
		self.assertEqual(BoolFlag.ENABLED, f.calculated())
		self.assertTrue(f == BoolFlag.ENABLED)  # overloaded operator ==
		self.assertEqual(f.enumClassType, BoolFlag)

	def test_Enabled_EnabledByDefault(self):
		f = FeatureFlag(value=BoolFlag.ENABLED, behaviorOfDefault=BoolFlag.ENABLED)
		self.assertEqual(True, bool(f))
		self.assertEqual(BoolFlag.ENABLED, f.calculated())
		self.assertTrue(f == BoolFlag.ENABLED)  # overloaded operator ==
		self.assertEqual(f.enumClassType, BoolFlag)

	def test_Disabled_DisabledByDefault(self):
		f = FeatureFlag(value=BoolFlag.DISABLED, behaviorOfDefault=BoolFlag.DISABLED)
		self.assertEqual(False, bool(f))
		self.assertEqual(BoolFlag.DISABLED, f.calculated())
		self.assertTrue(f == BoolFlag.DISABLED)  # overloaded operator ==
		self.assertEqual(f.enumClassType, BoolFlag)

	def test_Disabled_EnabledByDefault(self):
		f = FeatureFlag(value=BoolFlag.DISABLED, behaviorOfDefault=BoolFlag.ENABLED)
		self.assertEqual(False, bool(f))
		self.assertEqual(BoolFlag.DISABLED, f.calculated())
		self.assertTrue(f == BoolFlag.DISABLED)  # overloaded operator ==
		self.assertEqual(f.enumClassType, BoolFlag)

	def test_Default_EnabledByDefault(self):
		f = FeatureFlag(value=BoolFlag.DEFAULT, behaviorOfDefault=BoolFlag.ENABLED)
		self.assertEqual(True, bool(f))
		self.assertEqual(BoolFlag.ENABLED, f.calculated())
		self.assertTrue(f == BoolFlag.ENABLED)  # overloaded operator ==
		self.assertEqual(f.enumClassType, BoolFlag)

	def test_Default_DisabledByDefault(self):
		f = FeatureFlag(value=BoolFlag.DEFAULT, behaviorOfDefault=BoolFlag.DISABLED)
		self.assertEqual(False, bool(f))
		self.assertEqual(BoolFlag.DISABLED, f.calculated())
		self.assertTrue(f == BoolFlag.DISABLED)  # overloaded operator ==
		self.assertEqual(f.enumClassType, BoolFlag)

	def test_DefaultBehaviorOfDefault_Raises(self):
		with self.assertRaises(AssertionError):
			FeatureFlag(value=BoolFlag.DEFAULT, behaviorOfDefault=BoolFlag.DEFAULT)


class CustomEnum(DisplayStringEnum):
	DEFAULT = enum.auto()
	ALWAYS = enum.auto()
	WHEN_REQUIRED = enum.auto()
	NEVER = enum.auto()

	def _displayStringLabels(self) -> dict[enum.Enum, str]:
		return {}


class Config_FeatureFlag_with_CustomEnum(unittest.TestCase):
	def test_CustomEnum_boolRaises(self):
		f = FeatureFlag(value=CustomEnum.ALWAYS, behaviorOfDefault=CustomEnum.NEVER)
		with self.assertRaises(NotImplementedError):
			bool(f)

	def test_CustomEnum_equalsOp(self):
		always = FeatureFlag(value=CustomEnum.ALWAYS, behaviorOfDefault=CustomEnum.NEVER)

		alsoAlways = FeatureFlag(value=CustomEnum.ALWAYS, behaviorOfDefault=CustomEnum.NEVER)
		whenRequired = FeatureFlag(value=CustomEnum.WHEN_REQUIRED, behaviorOfDefault=CustomEnum.NEVER)
		defaultAlways = FeatureFlag(value=CustomEnum.DEFAULT, behaviorOfDefault=CustomEnum.ALWAYS)
		defaultNever = FeatureFlag(value=CustomEnum.DEFAULT, behaviorOfDefault=CustomEnum.NEVER)

		self.assertFalse(always.isDefault())
		self.assertTrue(defaultAlways.isDefault())

		# overloaded operator == accepts enum or featureFlag
		self.assertTrue(always == CustomEnum.ALWAYS)
		self.assertTrue(always == alsoAlways)
		self.assertTrue(whenRequired == CustomEnum.WHEN_REQUIRED)
		self.assertTrue(whenRequired != alsoAlways)
		self.assertTrue(defaultAlways == CustomEnum.ALWAYS)
		self.assertTrue(defaultAlways == always)
		self.assertTrue(defaultNever == CustomEnum.NEVER)


def _loadProfile(configString: str) -> configobj.ConfigObj:
	fn = io.StringIO(configString)
	profile = configobj.ConfigObj(fn, indent_type="\t", encoding="UTF-8", file_error=False)
	# Python converts \r\n to \n when reading files in Windows, so ConfigObj can't determine
	# the true line ending.
	profile.newlines = "\r\n"
	return profile


class Config_profileUpgradeSteps__upgradeConfigFrom_8_to_9_lineIndent(unittest.TestCase):
	def test_DefaultProfile_Unmodified(self):
		"""Document formatting Line indentation reporting option not modified in default profile."""

		configString = "[documentFormatting]"
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_lineIndent(profile)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportLineIndentation"]
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportLineIndentationWithTones"]

	def test_DefaultProfile_LineIndentationRestoredToOff(self):
		"""Document formatting Line indentation reporting option explicitely restored to off in default profile
		after having previously selected speech and tones.
		"""

		configString = """
[documentFormatting]
	reportLineIndentation = False
	reportLineIndentationWithTones = False
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_lineIndent(profile)
		self.assertEqual(
			profile["documentFormatting"]["reportLineIndentation"],
			ReportLineIndentation.OFF.value,
		)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportLineIndentationWithTones"]

	def test_DefaultProfile_LineIndentationSpeech(self):
		"""Document formatting Line indentation reporting option set to Speech in default profile."""

		configString = """
[documentFormatting]
	reportLineIndentation = True
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_lineIndent(profile)
		self.assertEqual(
			profile["documentFormatting"]["reportLineIndentation"],
			ReportLineIndentation.SPEECH.value,
		)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportLineIndentationWithTones"]

	def test_DefaultProfile_LineIndentationTones(self):
		"""Document formatting Line indentation reporting option set to tones in default profile."""

		configString = """
[documentFormatting]
	reportLineIndentationWithTones = True
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_lineIndent(profile)
		self.assertEqual(
			profile["documentFormatting"]["reportLineIndentation"],
			ReportLineIndentation.TONES.value,
		)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportLineIndentationWithTones"]

	def test_DefaultProfile_LineIndentationSpeechAndTones(self):
		"""Document formatting Line indentation reporting option set to Speech and tones in default profile."""

		configString = """
[documentFormatting]
	reportLineIndentation = True
	reportLineIndentationWithTones = True
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_lineIndent(profile)
		self.assertEqual(
			profile["documentFormatting"]["reportLineIndentation"],
			ReportLineIndentation.SPEECH_AND_TONES.value,
		)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportLineIndentationWithTones"]


class Config_profileUpgradeSteps_upgradeConfigFrom_8_to_9_cellBorders(unittest.TestCase):
	def _checkOldKeysRemoved(self, profile: configobj.ConfigObj) -> None:
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportBorderStyle"]
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportBorderColor"]

	def test_DefaultProfile_Unmodified(self):
		"""Document formatting Cell borders option not modified in default profile."""

		configString = "[documentFormatting]"
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_cellBorders(profile)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportCellBorders"]
		self._checkOldKeysRemoved(profile)

	def test_DefaultProfile_CellBordersStyle(self):
		"""Document formatting Cell borders option set on style in default profile."""

		configString = """
[documentFormatting]
	reportBorderStyle = True
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_cellBorders(profile)
		self.assertEqual(profile["documentFormatting"]["reportCellBorders"], ReportCellBorders.STYLE.value)
		self._checkOldKeysRemoved(profile)

	def test_DefaultProfile_CellBordersColorAndStyle(self):
		"""Document formatting Cell borders option set on Both color and style in default profile."""

		configString = """
[documentFormatting]
	reportBorderStyle = True
	reportBorderColor = True
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_cellBorders(profile)
		self.assertEqual(
			profile["documentFormatting"]["reportCellBorders"],
			ReportCellBorders.COLOR_AND_STYLE.value,
		)
		self._checkOldKeysRemoved(profile)

	def test_DefaultProfile_CellBordersRestoreOff(self):
		"""Document formatting Cell borders option explicitely restored to Off after having been set
		on Both color and style in default profile.
		"""

		configString = """
[documentFormatting]
	reportBorderStyle = False
	reportBorderColor = False
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_cellBorders(profile)
		self.assertEqual(profile["documentFormatting"]["reportCellBorders"], ReportCellBorders.OFF.value)
		self._checkOldKeysRemoved(profile)

	def test_ManualProfile_CellBordersColorAndStyle(self):
		"""Document formatting Cell borders option set on:
		- Both color and style in manually activated profile
		- Style in default profile
		when manually activated profile is activated on top of default profile.
		Thus the configuration for manually activated profile only specifies the reportBorderColor key
		since reportBorderStyle is the same as default profile.
		"""

		# Note that this config is not possible in default profile
		configString = """
[documentFormatting]
	reportBorderColor = True
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_cellBorders(profile)
		self.assertEqual(
			profile["documentFormatting"]["reportCellBorders"],
			ReportCellBorders.COLOR_AND_STYLE.value,
		)
		self._checkOldKeysRemoved(profile)


class Config_profileUpgradeSteps_upgradeConfigFrom_8_to_9_showMessages(unittest.TestCase):
	def _checkOldKeyRemoved(self, profile: configobj.ConfigObj) -> None:
		with self.assertRaises(KeyError):
			profile["braille"]["noMessageTimeout"]

	def test_DefaultProfile_Unmodified(self):
		"""Braille Show message and Message timeout option not modified in default profile."""

		configString = "[braille]"
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_showMessages(profile)
		self._checkOldKeyRemoved(profile)
		with self.assertRaises(KeyError):
			profile["braille"]["showMessages"]
		with self.assertRaises(KeyError):
			profile["braille"]["messageTimeout"]

	def test_DefaultProfile_ShowMessageDisabled(self):
		"""Braille Show message option set to Disabled in default profile."""

		configString = """
[braille]
	messageTimeout = 0
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_showMessages(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(profile["braille"]["showMessages"], ShowMessages.DISABLED.value)
		with self.assertRaises(KeyError):
			profile["braille"]["messageTimeout"]

	def test_DefaultProfile_ShowMessageIndefinitely(self):
		"""Braille Show message option set to Show indefinitely in default profile."""

		configString = """
[braille]
	noMessageTimeout = True
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_showMessages(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(profile["braille"]["showMessages"], ShowMessages.SHOW_INDEFINITELY.value)
		with self.assertRaises(KeyError):
			profile["braille"]["messageTimeout"]

	def test_DefaultProfile_ShowMessageRestoreUseTimeout(self):
		"""Braille Show message option explicitely restored to Use timeout in default profile
		after having been set to Show indefinitely.
		"""

		configString = """
[braille]
	noMessageTimeout = False
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_showMessages(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(profile["braille"]["showMessages"], ShowMessages.USE_TIMEOUT.value)
		with self.assertRaises(KeyError):
			profile["braille"]["messageTimeout"]

	def test_DefaultProfile_UseTimeout1s(self):
		"""Braille Message timeout option set to 1 second in default profile."""

		configString = """
[braille]
	messageTimeout = 1
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_showMessages(profile)
		self._checkOldKeyRemoved(profile)
		with self.assertRaises(KeyError):
			profile["braille"]["showMessages"]
		self.assertEqual(profile["braille"]["messageTimeout"], "1")

	def test_DefaultProfile_RestoreUseTimeout4s(self):
		"""Braille Message timeout option explicitely restored to 4 second (default value) in default profile
		after having been set to a different value.
		"""

		configString = """
[braille]
	messageTimeout = 4
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_showMessages(profile)
		self._checkOldKeyRemoved(profile)
		with self.assertRaises(KeyError):
			profile["braille"]["showMessages"]
		self.assertEqual(profile["braille"]["messageTimeout"], "4")


class Config_profileUpgradeSteps_upgradeConfigFrom_8_to_9_tetherTo(unittest.TestCase):
	def _checkOldKeyRemoved(self, profile: configobj.ConfigObj) -> None:
		with self.assertRaises(KeyError):
			profile["braille"]["autoTether"]

	def test_DefaultProfile_Unmodified(self):
		"""Braille Tether Braille option not modified in default profile."""

		configString = "[braille]"
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_tetherTo(profile)
		with self.assertRaises(KeyError):
			profile["braille"]["autoTether"]
		with self.assertRaises(KeyError):
			profile["braille"]["tetherTo"]

	def test_DefaultProfile_TetherToFocus(self):
		"""Braille Tether Braille option set on Focus in default profile."""

		configString = """
[braille]
	autoTether = False
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_tetherTo(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(profile["braille"]["tetherTo"], TetherTo.FOCUS.value)

	def test_DefaultProfile_TetherToReview(self):
		"""Braille Tether Braille option set on Review in default profile."""

		configString = """
[braille]
	tetherTo = review
	autoTether = False
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_tetherTo(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(profile["braille"]["tetherTo"], TetherTo.REVIEW.value)

	def test_DefaultProfile_TetherToRestoreAuto(self):
		"""Braille Tether Braille option explicitely restored on Automatic in default profile,
		after having been set on Review."""

		configString = """
[braille]
	tetherTo = focus
	autoTether = True
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_tetherTo(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(profile["braille"]["tetherTo"], TetherTo.AUTO.value)

	def test_ManualProfile_TetherToReview(self):
		"""Braille Tether Braille option set on:
		- Review in manually activated profile
		- Focus in default profile
		when manually activated profile is activated on top of default profile.
		Thus the configuration for manually activated profile only specifies tetherTo key
		since autoTether is the same as default profile.
		"""

		# Note that this config is not possible in default profile
		configString = """
[braille]
	tetherTo = review
"""
		profile = _loadProfile(configString)
		_upgradeConfigFrom_8_to_9_tetherTo(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(profile["braille"]["tetherTo"], TetherTo.REVIEW.value)


class Config_profileUpgradeSteps_upgradeConfigFrom_9_to_10(unittest.TestCase):
	def _checkOldKeyRemoved(self, profile: configobj.ConfigObj) -> None:
		with self.assertRaises(KeyError):
			profile["keyboard"]["useCapsLockAsNVDAModifierKey"]
		with self.assertRaises(KeyError):
			profile["keyboard"]["useNumpadInsertAsNVDAModifierKey"]
		with self.assertRaises(KeyError):
			profile["keyboard"]["useExtendedInsertAsNVDAModifierKey"]

	def test_DefaultProfile_Unmodified(self):
		"""Keyboard settings, NVDA Modifiers Keys option not modified in default profile."""

		configString = "[keyboard]"
		profile = _loadProfile(configString)
		upgradeConfigFrom_9_to_10(profile)
		self._checkOldKeyRemoved(profile)
		with self.assertRaises(KeyError):
			profile["keyboard"]["NVDAModifierKeys"]

	def test_DefaultProfile_setCapsLockTrue(self):
		"""Keyboard settings, Caps Lock enabled as NVDA Modifier key in default profile; other keys remain enabled
		(default).
		"""

		configString = """
[keyboard]
	useCapsLockAsNVDAModifierKey = True
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_9_to_10(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(
			profile["keyboard"]["NVDAModifierKeys"],
			NVDAKey.CAPS_LOCK.value | NVDAKey.NUMPAD_INSERT.value | NVDAKey.EXTENDED_INSERT.value,
		)

	def test_DefaultProfile_setCapsLockTrueOtherFalse(self):
		"""Keyboard settings, Caps Lock enabled as NVDA Modifier key in default profile; other keys disabled."""

		configString = """
[keyboard]
	useCapsLockAsNVDAModifierKey = True
	useNumpadInsertAsNVDAModifierKey = False
	useExtendedInsertAsNVDAModifierKey = False
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_9_to_10(profile)
		self._checkOldKeyRemoved(profile)
		self.assertEqual(
			profile["keyboard"]["NVDAModifierKeys"],
			NVDAKey.CAPS_LOCK.value,
		)

	def test_ManualProfile_setNumpadInsertFalseExtendedInsertFalse(self):
		"""Keyboard settings, NVDA Modifier keys option set on:
		- numpad insert and extended insert explicitely disabled in the manual profile, while caps lock was still
		enabled in default profile
		- caps lock explicitely disabled in the default profile afterwards

		Thus the configuration for manually activated profile only explicitely disables numpad insert and
		extended insert since caps lock enabled was inherited from default profile.

		See issue #14527 for full description.
		"""

		# Note that this config is not possible in default profile using only NVDA GUI options, i.e. not using
		# Python console or manually editing nvda.ini.
		configString = """
[keyboard]
	useNumpadInsertAsNVDAModifierKey = False
	useExtendedInsertAsNVDAModifierKey = False
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_9_to_10(profile)
		self._checkOldKeyRemoved(profile)
		# Check that Caps Lock is restored to avoid having no NVDA modifier key at all.
		self.assertEqual(
			profile["keyboard"]["NVDAModifierKeys"],
			NVDAKey.CAPS_LOCK.value,
		)


class Config_upgradeProfileSteps_upgradeProfileFrom_11_to_12(unittest.TestCase):
	def test_DefaultProfile_Unmodified(self):
		"""reportFontAttributes unmodified."""
		configString = "[documentFormatting]"
		profile = _loadProfile(configString)
		upgradeConfigFrom_11_to_12(profile)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportFontAttributes"]
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["fontAttributeReporting"]

	def test_defaultProfile_reportFontAttributes_false(self):
		"""reportFontAttributes set to False."""
		configString = """
		[documentFormatting]
		reportFontAttributes = False
		"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_11_to_12(profile)
		self.assertEqual(profile["documentFormatting"]["reportFontAttributes"], "False")
		self.assertEqual(profile["documentFormatting"]["fontAttributeReporting"], OutputMode.OFF.value)

	def test_defaultProfile_reportFontAttributes_true(self):
		"""reportFontAttributes set to True."""
		configString = """
		[documentFormatting]
		reportFontAttributes = True
		"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_11_to_12(profile)
		self.assertEqual(profile["documentFormatting"]["reportFontAttributes"], "True")
		self.assertEqual(
			profile["documentFormatting"]["fontAttributeReporting"],
			OutputMode.SPEECH_AND_BRAILLE.value,
		)

	def test_defaultProfile_reportFontAttributes_invalid(self):
		"""reportFontAttributes set to a non-boolean value."""
		configString = """
		[documentFormatting]
		reportFontAttributes = notABool
		"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_11_to_12(profile)
		self.assertEqual(profile["documentFormatting"]["reportFontAttributes"], "notABool")
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["fontAttributeReporting"]


class Config_AggregatedSection_getitem(unittest.TestCase):
	def setUp(self):
		manager = MagicMock(ConfigManager())
		spec = MagicMock(configobj.ConfigObj())
		self.testSection = AggregatedSection(
			manager=manager,
			path=(),
			spec=spec,
			profiles=[],
		)

	def test_cached(self):
		self.testSection._cache["foo"] = "bar"
		self.assertEqual(self.testSection["foo"], "bar")

	def test_KeyError(self):
		self.testSection._cache["foo"] = KeyError
		with self.assertRaises(KeyError):
			self.testSection["foo"]


class Config_AggregatedSection_setitem(unittest.TestCase):
	def setUp(self):
		manager = MagicMock(ConfigManager())
		spec = MagicMock(configobj.ConfigObj())
		profile = MagicMock(configobj.ConfigObj())
		self.testSection = AggregatedSection(
			manager=manager,
			path=(),
			spec=spec,
			profiles=[profile],
		)

	def test_update_str(self):
		self.testSection._cache["foo"] = "bar"
		self.testSection["foo"] = "zoo"
		self.assertEqual(self.testSection["foo"], "zoo")

	def test_update_FeatureFlag_defaultValue_fromValueOfDefault(self):
		"""
		Documents bug raised in #14133,
		where the config did not update when changing from the value of the default to the default value
		"""
		valueOfDefaultFlag = FeatureFlag(value=CustomEnum.NEVER, behaviorOfDefault=CustomEnum.NEVER)
		defaultFlag = FeatureFlag(value=CustomEnum.DEFAULT, behaviorOfDefault=CustomEnum.NEVER)
		self.testSection["foo"] = defaultFlag
		self.assertIs(self.testSection["foo"], defaultFlag)
		self.testSection["foo"] = valueOfDefaultFlag
		self.assertIs(self.testSection["foo"], valueOfDefaultFlag)


class Config_BaseOnlySections_featureFlags(unittest.TestCase):
	"""Ensure that feature flags work in sections which only apply to the base configuration."""

	_FLAG_SPEC = 'featureFlag(optionsEnum="BoolFlag", behaviorOfDefault="enabled")'

	def setUp(self):
		for specSection in (confspec["general"], confspec["remote"]["ui"]):
			specSection["testFlag"] = self._FLAG_SPEC
			self.addCleanup(specSection.pop, "testFlag")
		self.manager = ConfigManager()

	def _assertFlag(self, flag: FeatureFlag, value: BoolFlag) -> None:
		self.assertIsInstance(flag, FeatureFlag)
		self.assertIs(flag.value, value)
		self.assertIs(flag.behaviorOfDefault, BoolFlag.ENABLED)

	def test_default(self):
		self._assertFlag(self.manager["general"]["testFlag"], BoolFlag.DEFAULT)

	def test_setString(self):
		self.manager["general"]["testFlag"] = "DISABLED"
		self._assertFlag(self.manager["general"]["testFlag"], BoolFlag.DISABLED)

	def test_setFeatureFlag(self):
		self.manager["general"]["testFlag"] = featureFlag._validateConfig_featureFlag(
			"disabled",
			optionsEnum="BoolFlag",
			behaviorOfDefault="enabled",
		)
		self._assertFlag(self.manager["general"]["testFlag"], BoolFlag.DISABLED)

	def test_setInvalid(self):
		with self.assertRaises(configobj.validate.ValidateError):
			self.manager["general"]["testFlag"] = "invalid"
		self._assertFlag(self.manager["general"]["testFlag"], BoolFlag.DEFAULT)

	def test_setInSubsection(self):
		self.manager["remote"]["ui"]["testFlag"] = "DISABLED"
		self._assertFlag(self.manager["remote"]["ui"]["testFlag"], BoolFlag.DISABLED)

	def test_setAfterReset(self):
		self.manager.reset(factoryDefaults=True)
		self.manager["general"]["testFlag"] = "DISABLED"
		self._assertFlag(self.manager["general"]["testFlag"], BoolFlag.DISABLED)

	def test_writtenAsString(self):
		self.manager["general"]["testFlag"] = "DISABLED"
		self._assertFlag(self.manager["general"]["testFlag"], BoolFlag.DISABLED)
		output = io.BytesIO()
		self.manager.profiles[0].write(output)
		self.assertIn(b"testFlag = DISABLED", output.getvalue())


class Config_AggregatedSection_pollution(unittest.TestCase):
	"""Ensure that config profiles don't get polluted with overridden values equal to the base config"""

	def setUp(self):
		manager = ConfigManager()
		spec = configobj.ConfigObj({"someBool": "boolean(default=True)"})
		self.baseConfig = configobj.ConfigObj({"someBool": True})
		self.profile = configobj.ConfigObj()
		self.profile.name = "test"
		self.testSection = AggregatedSection(
			manager=manager,
			path=(),
			spec=spec,
			profiles=[self.baseConfig, self.profile],
		)

	def test_updateToSameValue(self):
		self.testSection["someBool"] = True
		# Since we set someBool to its existing value, don't touch the profile.
		self.assertEqual(self.profile, {})

	def test_updateToDifferentValue(self):
		self.testSection["someBool"] = False
		# Since we set someBool to a different value, update the profile.
		self.assertEqual(self.profile, {"someBool": False})


_DevicesT: typing.TypeAlias = dict[DEVICE_STATE, list[AudioOutputDevice]]  # noqa: PYI043, UP040


def getOutputDevicesFactory(
	devices: _DevicesT,
) -> Callable[[DEVICE_STATE], Generator[AudioOutputDevice]]:
	"""Create a callable that can be used to patch utils.mmdevice.getOutputDevices."""

	def getOutputDevices(stateMask: DEVICE_STATE, **kw) -> Generator[AudioOutputDevice]:
		yield from devices.get(stateMask, [])

	return getOutputDevices


class Config_ProfileUpgradeSteps_FriendlyNameToEndpointId(unittest.TestCase):
	DEFAULT_DEVICES: _DevicesT = {  # noqa: RUF012
		DEVICE_STATE.ACTIVE: [AudioOutputDevice("id1", "Device 1")],
		DEVICE_STATE.UNPLUGGED: [AudioOutputDevice("id2", "Device 2")],
		DEVICE_STATE.DISABLED: [AudioOutputDevice("id3", "Device 3")],
		DEVICE_STATE.NOTPRESENT: [AudioOutputDevice("id4", "Device 4")],
	}

	def test_noDuplicates(self):
		"""Test that mapping from a friendly name to an endpoint ID works as expected when there are no duplicate friendly names."""
		devices = self.DEFAULT_DEVICES
		for devicesState, devicesInState in devices.items():
			for device in devicesInState:
				with self.subTest(id=device.id, FriendlyName=device.friendlyName, state=devicesState):
					self.performTest(*device, devices)

	def test_orderOfPrecedence(self):
		"""Test that, when there are devices with duplicate names in different states, the one with the preferred state is returned."""
		FRIENDLY_NAME = "Device friendly name"
		devices: _DevicesT = {
			DEVICE_STATE.ACTIVE: [AudioOutputDevice("idA", FRIENDLY_NAME)],
			DEVICE_STATE.DISABLED: [AudioOutputDevice("idD", FRIENDLY_NAME)],
			DEVICE_STATE.NOTPRESENT: [AudioOutputDevice("idN", FRIENDLY_NAME)],
			DEVICE_STATE.UNPLUGGED: [AudioOutputDevice("idU", FRIENDLY_NAME)],
		}
		with self.subTest("Friendly name is active"):
			self.performTest(*devices[DEVICE_STATE.ACTIVE][0], devices)
		devices[DEVICE_STATE.ACTIVE].pop()
		with self.subTest("Friendly name is unplugged"):
			self.performTest(*devices[DEVICE_STATE.UNPLUGGED][0], devices)
		devices[DEVICE_STATE.UNPLUGGED].pop()
		with self.subTest("Friendly name is disabled"):
			self.performTest(*devices[DEVICE_STATE.DISABLED][0], devices)
		devices[DEVICE_STATE.DISABLED].pop()
		with self.subTest("Friendly name is notpresent"):
			self.performTest(*devices[DEVICE_STATE.NOTPRESENT][0], devices)
		devices[DEVICE_STATE.NOTPRESENT].pop()

	def test_nonexistant(self):
		"""Test that attempting a match for a friendly name that no device has returns None."""
		devices = self.DEFAULT_DEVICES
		self.performTest(friendlyName="Nonexistant", expectedId=None, devices=devices)

	def test_noDevices(self):
		"""Test that attempting a match for a friendly name that no device has returns None."""
		devices: _DevicesT = {}
		self.performTest(friendlyName="Anything", expectedId=None, devices=devices)

	def performTest(self, expectedId: str | None, friendlyName: str, devices: _DevicesT):
		"""Patch utils.mmdevice.getOutputDevices to return what we tell it, then test that friendlyNameToEndpointId returns the correct ID given a friendly name.
		The odd order of arguments is so you can directly unpack an AudioOutputDevice.
		"""
		with patch(
			"utils.mmdevice.getOutputDevices",
			autospec=True,
			side_effect=getOutputDevicesFactory(devices),
		):
			self.assertEqual(_friendlyNameToEndpointId(friendlyName), expectedId)


class Config_upgradeProfileSteps_upgradeProfileFrom_13_to_14(unittest.TestCase):
	def setUp(self):
		devices: _DevicesT = {
			DEVICE_STATE.ACTIVE: [AudioOutputDevice("id", "Friendly name")],
		}
		self._getOutputDevicesPatcher = patch(
			"utils.mmdevice.getOutputDevices",
			autospec=True,
			side_effect=getOutputDevicesFactory(devices),
		)
		self._getOutputDevicesPatcher.start()
		super().setUp()

	def tearDown(self):
		self._getOutputDevicesPatcher.stop()
		super().tearDown()

	def test_outputDeviceNotSet(self):
		"""Test that upgrading with no output device set works."""
		configString = ""
		profile = _loadProfile(configString)
		upgradeConfigFrom_13_to_14(profile)
		with self.assertRaises(KeyError):
			profile["speech"]["outputDevice"]
		with self.assertRaises(KeyError):
			profile["audio"]["outputDevice"]

	def test_outputDeviceFound(self):
		"""Test that upgrading the profile correctly creates the new key and value."""
		configString = """
		[speech]
			outputDevice=Friendly name
		"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_13_to_14(profile)
		self.assertEqual(profile["audio"]["outputDevice"], "id")
		with self.assertRaises(KeyError):
			profile["speech"]["outputDevice"]

	def test_outputDeviceNotFound(self):
		"""Test that upgrading the profile with an unidentifiable device doesn't create a new entry."""
		configString = """
		[speech]
			outputDevice=Nonexistant device
		"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_13_to_14(profile)
		with self.assertRaises(KeyError):
			profile["speech"]["outputDevice"]
		with self.assertRaises(KeyError):
			profile["audio"]["outputDevice"]


class Config_upgradeProfileSteps_upgradeProfileFrom_16_to_17(unittest.TestCase):
	def test_rename(self):
		v15Config = """
[remote]
	[[connections]]
		last_connected = nvdaremote:6837, 192.168.0.123:456
	[[controlserver]]
		autoconnect = True
		self_hosted = True
		connection_type = 0
		host = remote.example.com:1234
		port = 31415
		key = superSecurePassw0rd
	[[seen_motds]]
		nvdaremote.com:6837=7B502C3A1F48C8609AE212CDFB639DEE39673F5E
	[[trusted_certs]]
		sketchyServer.example.com:6837 = 64EC88CA00B268E5BA1A35678A1B5316D212F4F366B2477232534A8AECA37F3C
"""
		expectedV16Config = {
			"remote": {
				"connections": {
					"lastConnected": ["nvdaremote:6837", "192.168.0.123:456"],
				},
				"controlServer": {
					"autoconnect": "True",
					"selfHosted": "True",
					"connectionMode": "0",
					"host": "remote.example.com:1234",
					"port": "31415",
					"key": "superSecurePassw0rd",
				},
				"seenMOTDs": {
					"nvdaremote.com:6837": "7B502C3A1F48C8609AE212CDFB639DEE39673F5E",
				},
				"trustedCertificates": {
					"sketchyServer.example.com:6837": "64EC88CA00B268E5BA1A35678A1B5316D212F4F366B2477232534A8AECA37F3C",
				},
			},
		}
		conf = configobj.ConfigObj(io.StringIO(v15Config))
		upgradeConfigFrom_16_to_17(conf)
		actualV16Config = conf.dict()
		self.maxDiff = None
		self.assertEqual(expectedV16Config, actualV16Config)


class Config_upgradeProfileSteps_upgradeProfileFrom_17_to_18(unittest.TestCase):
	def test_noBrailleSection(self):
		"""Test upgrading when there is no braille section - should create the structure and add dotPad."""
		configString = ""
		profile = _loadProfile(configString)
		upgradeConfigFrom_17_to_18(profile)
		self.assertEqual(profile["braille"]["auto"]["excludedDisplays"], ["dotPad"])

	def test_noAutoSection(self):
		"""Test upgrading when braille section exists but no auto section - should create auto section and add dotPad."""
		configString = """
[braille]
	display = auto
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_17_to_18(profile)
		self.assertEqual(profile["braille"]["auto"]["excludedDisplays"], ["dotPad"])

	def test_noExcludedDisplaysKey(self):
		"""Test upgrading when auto section exists but no excludedDisplays key - should create key and add dotPad."""
		configString = """
[braille]
	display = auto
	[[auto]]
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_17_to_18(profile)
		self.assertEqual(profile["braille"]["auto"]["excludedDisplays"], ["dotPad"])

	def test_emptyExcludedDisplays(self):
		"""Test upgrading when excludedDisplays exists but is empty - should add dotPad."""
		configString = """
[braille]
	display = auto
	[[auto]]
		excludedDisplays =
"""
		profile = _loadProfile(configString)
		# Manually set to empty list to simulate the state after config parsing
		profile["braille"]["auto"]["excludedDisplays"] = []
		upgradeConfigFrom_17_to_18(profile)
		self.assertEqual(profile["braille"]["auto"]["excludedDisplays"], ["dotPad"])

	def test_existingExcludedDisplays(self):
		"""Test upgrading when excludedDisplays has other entries - should add dotPad to the list."""
		configString = """
[braille]
	display = auto
	[[auto]]
		excludedDisplays = hidBrailleStandard,
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_17_to_18(profile)
		expected = ["hidBrailleStandard", "dotPad"]
		self.assertEqual(profile["braille"]["auto"]["excludedDisplays"], expected)

	def test_dotPadAlreadyExcluded(self):
		"""Test upgrading when dotPad is already in excludedDisplays - should not add it again."""
		configString = """
[braille]
	display = auto
	[[auto]]
		excludedDisplays = dotPad, hidBrailleStandard
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_17_to_18(profile)
		expected = ["dotPad", "hidBrailleStandard"]
		self.assertEqual(profile["braille"]["auto"]["excludedDisplays"], expected)


class Config_upgradeProfileSteps_upgradeProfileFrom_18_to_19(unittest.TestCase):
	def test_DefaultProfile_Unmodified(self):
		"""reportSpellingErrors unmodified."""
		configString = "[documentFormatting]"
		profile = _loadProfile(configString)
		upgradeConfigFrom_18_to_19(profile)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportSpellingErrors"]
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportSpellingErrors2"]

	def test_defaultProfile_reportSpellingErrors_false(self):
		"""reportSpellingErrors set to False."""
		configString = """
		[documentFormatting]
		reportSpellingErrors = False
		"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_18_to_19(profile)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportSpellingErrors"]
		self.assertEqual(
			profile["documentFormatting"]["reportSpellingErrors2"],
			ReportSpellingErrors.OFF.value,
		)

	def test_defaultProfile_reportSpellingErrors_true(self):
		"""reportSpellingErrors set to True."""
		configString = """
		[documentFormatting]
		reportSpellingErrors = True
		"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_18_to_19(profile)
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportSpellingErrors"]
		self.assertEqual(
			profile["documentFormatting"]["reportSpellingErrors2"],
			ReportSpellingErrors.SPEECH.value,
		)

	def test_defaultProfile_reportSpellingErrors_invalid(self):
		"""reportSpellingErrors set to a non-boolean value."""
		configString = """
		[documentFormatting]
		reportSpellingErrors = notABool
		"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_18_to_19(profile)
		self.assertEqual(profile["documentFormatting"]["reportSpellingErrors"], "notABool")
		with self.assertRaises(KeyError):
			profile["documentFormatting"]["reportSpellingErrors2"]


class Config_profileUpgradeSteps_upgradeConfigFrom_21_to_22(unittest.TestCase):
	def test_noMathSection_unchanged(self):
		"""Profile with no [math] section is not modified."""
		profile = _loadProfile("")
		upgradeConfigFrom_21_to_22(profile)
		with self.assertRaises(KeyError):
			profile["math"]

	def test_noSpeechSection_unchanged(self):
		"""Profile with [math] but no [[speech]] sub-section is not modified."""
		configString = """
[math]
	impairment = Blindness
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_21_to_22(profile)
		with self.assertRaises(KeyError):
			profile["math"]["speech"]

	def test_noLanguageKey_unchanged(self):
		"""Profile with [math] / [[speech]] but no language key is not modified."""
		configString = """
[math]
	impairment = Blindness
	[[speech]]
		verbosity = Medium
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_21_to_22(profile)
		with self.assertRaises(KeyError):
			profile["math"]["speech"]["language"]

	def test_autoMixedCase_migratedToEn(self):
		"""language = Auto (canonical old default) is migrated to 'en'."""
		configString = """
[math]
	[[speech]]
		language = Auto
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_21_to_22(profile)
		self.assertEqual(profile["math"]["speech"]["language"], "en")

	def test_autoLowerCase_migratedToEn(self):
		"""language = auto (all lowercase) is migrated to 'en'."""
		configString = """
[math]
	[[speech]]
		language = auto
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_21_to_22(profile)
		self.assertEqual(profile["math"]["speech"]["language"], "en")

	def test_autoUpperCase_migratedToEn(self):
		"""language = AUTO (all uppercase) is migrated to 'en'."""
		configString = """
[math]
	[[speech]]
		language = AUTO
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_21_to_22(profile)
		self.assertEqual(profile["math"]["speech"]["language"], "en")

	def test_nonAutoLanguage_unchanged(self):
		"""language set to a valid non-Auto value is not modified."""
		configString = """
[math]
	[[speech]]
		language = fr
"""
		profile = _loadProfile(configString)
		upgradeConfigFrom_21_to_22(profile)
		self.assertEqual(profile["math"]["speech"]["language"], "fr")


class Config_loadCustomSections(unittest.TestCase):
	def setUp(self):
		globalVars.appArgs.disableAddons = False
		_customSections.clear()
		self._origConfspecKeys = set(confspec.keys())
		self._origBaseOnlySections = set(ConfigManager.BASE_ONLY_SECTIONS)

	def tearDown(self):
		globalVars.appArgs.disableAddons = True
		for key in list(confspec.keys()):
			if key not in self._origConfspecKeys:
				del confspec[key]
		_customSections.clear()
		ConfigManager.BASE_ONLY_SECTIONS.clear()
		ConfigManager.BASE_ONLY_SECTIONS.update(self._origBaseOnlySections)

	def _callWithYamlData(self, data):
		"""Call _loadCustomSections with yaml.safe_load returning data."""
		with (
			patch("builtins.open", mock_open()),
			patch("config.configSections.yaml.safe_load", return_value=data),
		):
			_loadCustomSections()

	def test_fileNotFound_returnsWithoutAdding(self):
		"""FileNotFoundError means nothing is loaded and customSections remains empty."""
		with patch("builtins.open", side_effect=FileNotFoundError):
			_loadCustomSections()
		self.assertEqual(_customSections, {})

	def test_osError_logsAndReturnsWithoutAdding(self):
		"""OSError is logged and customSections remains empty."""
		with (
			patch("builtins.open", side_effect=OSError),
			patch("config.configSections.log.exception") as mockLog,
		):
			_loadCustomSections()
		mockLog.assert_called_once()
		self.assertEqual(_customSections, {})

	def test_yamlError_logsAndReturnsWithoutAdding(self):
		"""yaml.YAMLError is logged and customSections remains empty."""

		with (
			patch("builtins.open", mock_open()),
			patch("config.configSections.yaml.safe_load", side_effect=yaml.YAMLError),
			patch("config.configSections.log.exception") as mockLog,
		):
			_loadCustomSections()
		mockLog.assert_called_once()
		self.assertEqual(_customSections, {})

	def test_noneContent_returnsWithoutAdding(self):
		"""yaml.safe_load returning None means customSections remains empty."""
		self._callWithYamlData(None)
		self.assertEqual(_customSections, {})

	def test_nonDictContent_logsErrorAndReturnsWithoutAdding(self):
		"""Non-dict YAML content logs an error and nothing is added."""
		with (
			patch("builtins.open", mock_open()),
			patch("config.configSections.yaml.safe_load", return_value=["notADict"]),
			patch("config.configSections.log.error") as mockLog,
		):
			_loadCustomSections()
		mockLog.assert_called_once()
		self.assertEqual(_customSections, {})

	def test_nonStringName_skipped(self):
		"""Entries with non-string section names are skipped with a debug warning."""
		data = {42: {"spec": {"key": "string(default='val')"}}}
		with (
			patch("builtins.open", mock_open()),
			patch("config.configSections.yaml.safe_load", return_value=data),
			patch("config.configSections.log.debugWarning") as mockLog,
		):
			_loadCustomSections()
		mockLog.assert_called_once()
		self.assertEqual(_customSections, {})

	def test_missingSpec_skipped(self):
		"""Entries without a 'spec' key are skipped."""
		data = {"mySection": {"isBaseOnly": False}}
		self._callWithYamlData(data)
		self.assertNotIn("mySection", _customSections)

	def test_nonDictEntry_skipped(self):
		"""Entries that are not dicts are skipped."""
		data = {"mySection": "notADict"}
		self._callWithYamlData(data)
		self.assertNotIn("mySection", _customSections)

	def test_nonDictSpec_skipped(self):
		"""Entries whose 'spec' value is not a dict are skipped."""
		data = {"mySection": {"spec": "notADict"}}
		self._callWithYamlData(data)
		self.assertNotIn("mySection", _customSections)

	def test_sectionWithInvalidSpec_skipped(self):
		"""Sections with invalid specs are skipped with a debug warning."""
		data = {"mySection": {"spec": {"key": "boolea(default=False)"}}}
		with (
			patch("builtins.open", mock_open()),
			patch("config.configSections.yaml.safe_load", return_value=data),
			patch("config.configSections.log.debugWarning") as mockLog,
		):
			_loadCustomSections()
		mockLog.assert_called_once()
		self.assertEqual(_customSections, {})

	def test_sectionWithInvalidNestedValueInSpec_skipped(self):
		"""Sections with invalid nested values in their specs are skipped with a debug warning."""
		spec = {
			"topKey": "string(default='top')",
			"subA": {
				"keyA1": "int(default=1)",
			},
		}
		data = {"myNestedSection": {"spec": spec}}
		with (
			patch("builtins.open", mock_open()),
			patch("config.configSections.yaml.safe_load", return_value=data),
			patch("config.configSections.log.debugWarning") as mockLog,
		):
			_loadCustomSections()
		mockLog.assert_called_once()
		self.assertEqual(_customSections, {})

	def test_featureFlagSpecWithoutDefault_valid(self):
		"""A feature flag spec without a default value is considered valid. and is added to custom sections."""
		spec = {"myFeatureFlag": "featureFlag(optionsEnum='BoolFlag', behaviorOfDefault='enabled')"}
		data = {"mySection": {"spec": spec}}
		self._callWithYamlData(data)
		self.assertIn("mySection", _customSections)
		self.assertEqual(_customSections["mySection"]["spec"], spec)

	def test_featureFlagSpecWithDefault_invalid(self):
		"""A feature flag spec with a default value is considered invalid and skipped."""
		spec = {
			"myFeatureFlag": "featureFlag(optionsEnum='BoolFlag', behaviorOfDefault='enabled', default='enabled')",
		}
		data = {"mySection": {"spec": spec}}
		with (
			patch("builtins.open", mock_open()),
			patch("config.configSections.yaml.safe_load", return_value=data),
			patch("config.configSections.log.debugWarning") as mockLog,
		):
			_loadCustomSections()
		mockLog.assert_called_once()
		self.assertEqual(_customSections, {})

	def test_validSection_addedToCustomSections(self):
		"""A valid section is added to customSections with isBaseOnly defaulting to False."""
		spec = {"myKey": "string(default='hello')"}
		data = {"mySection": {"spec": spec}}
		self._callWithYamlData(data)
		self.assertIn("mySection", _customSections)
		self.assertEqual(_customSections["mySection"]["spec"], spec)
		self.assertFalse(_customSections["mySection"]["isBaseOnly"])

	def test_validSection_baseOnly_addedToBaseOnlySections(self):
		"""A valid isBaseOnly section is added to ConfigManager.BASE_ONLY_SECTIONS."""
		spec = {"myKey": "string(default='hello')"}
		data = {"mySection": {"spec": spec, "isBaseOnly": True}}
		self._callWithYamlData(data)
		self.assertIn("mySection", _customSections)
		self.assertTrue(_customSections["mySection"]["isBaseOnly"])
		self.assertIn("mySection", ConfigManager.BASE_ONLY_SECTIONS)

	def test_validSection_notBaseOnly_notInBaseOnlySections(self):
		"""A valid section with isBaseOnly=False is not added to ConfigManager.BASE_ONLY_SECTIONS."""
		spec = {"myKey": "string(default='hello')"}
		data = {"mySection": {"spec": spec, "isBaseOnly": False}}
		self._callWithYamlData(data)
		self.assertIn("mySection", _customSections)
		self.assertNotIn("mySection", ConfigManager.BASE_ONLY_SECTIONS)

	def test_multipleSections_allAdded(self):
		"""Multiple valid sections are all added to customSections."""
		data = {
			"section1": {"spec": {"k1": "string(default='a')"}},
			"section2": {"spec": {"k2": "integer(default=1)"}},
		}
		self._callWithYamlData(data)
		self.assertIn("section1", _customSections)
		self.assertIn("section2", _customSections)

	def test_nestedSubsections_addedToConfspecAndCustomSections(self):
		"""A spec with nested subsections (dicts within dicts) is accepted and stored verbatim."""
		spec = {
			"topKey": "string(default='top')",
			"subA": {
				"keyA1": "integer(default=1)",
				"keyA2": "boolean(default=False)",
				"subB": {
					"deepKey": "string(default='deep')",
				},
			},
		}
		data = {"myNestedSection": {"spec": spec}}
		self._callWithYamlData(data)
		self.assertIn("myNestedSection", _customSections)
		self.assertEqual(_customSections["myNestedSection"]["spec"], spec)
		self.assertFalse(_customSections["myNestedSection"]["isBaseOnly"])
		self.assertIn("myNestedSection", confspec)
		self.assertEqual(confspec["myNestedSection"], spec)


class Config_initBaseConf_invalidConfig(unittest.TestCase):
	"""Tests for loading a base configuration that fails validation,
	such as one saved by a newer version of NVDA.
	"""

	_INVALID_CONFIG = "schemaVersion = 99\n[general]\nsaveConfigurationOnExit = notABoolean\n"

	def setUp(self):
		tempDir = tempfile.TemporaryDirectory()
		self.addCleanup(tempDir.cleanup)
		configPathPatch = patch.object(globalVars.appArgs, "configPath", tempDir.name)
		configPathPatch.start()
		self.addCleanup(configPathPatch.stop)
		self._configFile = os.path.join(tempDir.name, "nvda.ini")
		self._backupFile = self._configFile + ".corrupted.bak"
		with open(self._configFile, "w", encoding="utf-8") as f:
			f.write(self._INVALID_CONFIG)

	def _readConfigOnLoggedErrors(self, manager: ConfigManager) -> list[int]:
		"""Read the configuration whenever an error is logged, as NVDA's error sound handling does.
		:return: The error sound setting read for each logged error.
		"""
		values: list[int] = []
		testCase = self

		class ConfigReadingHandler(logging.Handler):
			def handle(self, record: logging.LogRecord) -> bool:
				# Errors raised here propagate to the code that logged, as they do from NVDA's file handler.
				values.append(manager["featureFlag"]["playErrorSound"])
				# Verify log.exception still captured the config-load exception after loading defaults.
				testCase.assertIsNotNone(record.exc_info)
				assert record.exc_info is not None
				testCase.assertIsNotNone(record.exc_info[1])
				return True

		handler = ConfigReadingHandler(logging.ERROR)
		logHandler.log.addHandler(handler)
		self.addCleanup(logHandler.log.removeHandler, handler)
		# Unit tests disable logging.
		self.addCleanup(logHandler.log.setLevel, logHandler.log.level)
		logHandler.log.setLevel(logging.ERROR)
		return values

	def _readFile(self, path: str) -> str:
		with open(path, encoding="utf-8") as f:
			return f.read()

	def test_launcher_leavesConfigFileUnchanged(self):
		"""The launcher uses factory defaults without moving the installed copy's configuration aside."""
		with patch.object(globalVars.appArgs, "launcher", True):
			manager = ConfigManager()
		self.assertTrue(manager.baseConfigError)
		self.assertIs(
			manager["general"]["saveConfigurationOnExit"],
			manager.getConfigValidation(("general", "saveConfigurationOnExit")).default,
		)
		self.assertEqual(self._readFile(self._configFile), self._INVALID_CONFIG)
		self.assertFalse(os.path.exists(self._backupFile))

	def test_launcher_revertLeavesConfigFileUnchanged(self):
		"""Reverting to the saved configuration in the launcher fails to load the file again,
		and falls back to factory defaults while the error is logged.
		"""
		with patch.object(globalVars.appArgs, "launcher", True):
			manager = ConfigManager()
			errorSoundSettings = self._readConfigOnLoggedErrors(manager)
			manager.reset()
		self.assertEqual(
			errorSoundSettings,
			[manager.getConfigValidation(("featureFlag", "playErrorSound")).default],
		)
		self.assertTrue(manager.baseConfigError)
		self.assertIs(
			manager["general"]["saveConfigurationOnExit"],
			manager.getConfigValidation(("general", "saveConfigurationOnExit")).default,
		)
		self.assertEqual(self._readFile(self._configFile), self._INVALID_CONFIG)
		self.assertFalse(os.path.exists(self._backupFile))

	def test_writableCopy_backsUpConfigFile(self):
		"""A copy that may write to disk moves the invalid configuration aside and uses factory defaults."""
		with patch.object(globalVars.appArgs, "launcher", False):
			manager = ConfigManager()
		self.assertTrue(manager.baseConfigError)
		self.assertIs(
			manager["general"]["saveConfigurationOnExit"],
			manager.getConfigValidation(("general", "saveConfigurationOnExit")).default,
		)
		self.assertFalse(os.path.exists(self._configFile))
		self.assertEqual(self._readFile(self._backupFile), self._INVALID_CONFIG)

	def test_writableCopy_revertBacksUpConfigFile(self):
		"""Reverting to an invalid saved configuration in a writable copy loads factory defaults
		before logging and moves the invalid configuration aside.
		"""
		revertedInvalidConfig = "schemaVersion = 100\n[general]\nsaveConfigurationOnExit = stillNotABoolean\n"
		with patch.object(globalVars.appArgs, "launcher", False):
			manager = ConfigManager()
			with open(self._configFile, "w", encoding="utf-8") as f:
				f.write(revertedInvalidConfig)
			errorSoundSettings = self._readConfigOnLoggedErrors(manager)
			manager.reset()
		self.assertEqual(
			errorSoundSettings,
			[manager.getConfigValidation(("featureFlag", "playErrorSound")).default],
		)
		self.assertTrue(manager.baseConfigError)
		self.assertIs(
			manager["general"]["saveConfigurationOnExit"],
			manager.getConfigValidation(("general", "saveConfigurationOnExit")).default,
		)
		self.assertFalse(os.path.exists(self._configFile))
		self.assertEqual(self._readFile(self._backupFile), revertedInvalidConfig)

	def test_secureMode_leavesConfigFileUnchanged(self):
		"""Secure mode, such as on the sign-in screen, never writes to disk,
		so it uses factory defaults without moving the invalid configuration aside.
		"""
		with (
			patch.object(globalVars.appArgs, "launcher", False),
			patch.object(globalVars.appArgs, "secure", True),
		):
			manager = ConfigManager()
		self.assertTrue(manager.baseConfigError)
		self.assertIs(
			manager["general"]["saveConfigurationOnExit"],
			manager.getConfigValidation(("general", "saveConfigurationOnExit")).default,
		)
		self.assertEqual(self._readFile(self._configFile), self._INVALID_CONFIG)
		self.assertFalse(os.path.exists(self._backupFile))
