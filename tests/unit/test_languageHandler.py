# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2017-2026 NV Access Limited, Łukasz Golonka, Leonard de Ruijter
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the languageHandler module."""

import contextlib  # noqa: I001
import os
import struct
import tempfile
import unittest
import winBindings.kernel32
import languageHandler
from languageHandler import LCID_NONE
from localesData import LANG_NAMES_TO_LOCALIZED_DESCS
import locale


def generateWindowsLocales():
	"""Generates the set of locale names Windows can report,
	by resolving every locale identifier in the 16 bit range."""
	locales = set()
	for lcid in range(0x10000):
		localeName = languageHandler.windowsLCIDToLocaleName(lcid)
		if localeName:
			locales.add(localeName)
	return locales


def generateUnsupportedWindowsLocales():
	"""Generates list of languages which are not supported under the current version of Windows.
	Uses `localesData.LANG_NAMES_TO_LOCALIZED_DESCS` as a base but filters further
	since unsupported languages are different under different systems."""
	unsupportedLangs = set()
	for localeName in LANG_NAMES_TO_LOCALIZED_DESCS.keys():  # noqa: SIM118
		# `languageHandler.englishCountryNameFromNVDALocale` returns `None` for locale unknown to Windows.
		if not languageHandler.englishCountryNameFromNVDALocale(localeName):
			unsupportedLangs.add(localeName)
	return unsupportedLangs


LCID_ENGLISH_US = 0x0409
LCID_CENTRAL_KURDISH = 0x0492
LCID_KHMER_CAMBODIA = 0x0453
LCID_INVALID = 0xFFFF
UNSUPPORTED_WIN_LANGUAGES = generateUnsupportedWindowsLocales()
TRANSLATABLE_LANGS = set(l[0] for l in languageHandler.getAvailableLanguages()) - {"Windows"}  # noqa: C401
WINDOWS_LANGS = generateWindowsLocales()


class TestLocaleNameToWindowsLCID(unittest.TestCase):
	def test_knownLocale(self):
		lcid = languageHandler.localeNameToWindowsLCID("en")
		self.assertEqual(lcid, LCID_ENGLISH_US)

	def test_windowsUnknownLocale(self):
		# "an" is the locale name for Aragonese, but Windows doesn't know about it.
		lcid = languageHandler.localeNameToWindowsLCID("an")
		self.assertEqual(lcid, LCID_NONE)

	def test_nonStandardLocale(self):
		lcid = languageHandler.localeNameToWindowsLCID("us")
		self.assertEqual(lcid, LCID_NONE)

	def test_invalidLocale(self):
		lcid = languageHandler.localeNameToWindowsLCID("zzzz")
		self.assertEqual(lcid, LCID_NONE)


class TestWindowsLCIDToLocaleName(unittest.TestCase):
	def test_knownLocale(self):
		self.assertEqual(languageHandler.windowsLCIDToLocaleName(LCID_ENGLISH_US), "en_US")

	def test_overriddenLocale(self):
		"""Ensures NVDA's own language code is returned for an LCID
		where it differs from the code reported by Windows.
		Windows maps Central Kurdish to "ku-Arab-IQ",
		whereas NVDA ships its translation under "ckb".
		"""
		self.assertEqual(languageHandler.windowsLCIDToLocaleName(LCID_CENTRAL_KURDISH), "ckb")

	def test_localeNotRequiringAnOverride(self):
		"""Ensures Windows reports Khmer correctly, so that no override is needed for it."""
		self.assertEqual(languageHandler.windowsLCIDToLocaleName(LCID_KHMER_CAMBODIA), "km_KH")

	def test_invalidLocale(self):
		self.assertIsNone(languageHandler.windowsLCIDToLocaleName(LCID_INVALID))


class Test_Normalization_For_Win32(unittest.TestCase):
	def test_isNormalizedWin32LocaleNormalizedLocale(self):
		self.assertTrue(languageHandler.isNormalizedWin32Locale("en"))
		self.assertTrue(languageHandler.isNormalizedWin32Locale("ro"))
		self.assertTrue(languageHandler.isNormalizedWin32Locale("so"))
		self.assertTrue(languageHandler.isNormalizedWin32Locale("ckb"))
		self.assertTrue(languageHandler.isNormalizedWin32Locale("de-CH"))
		self.assertTrue(languageHandler.isNormalizedWin32Locale("pl-PL"))
		self.assertTrue(languageHandler.isNormalizedWin32Locale("de-DE_phoneb"))
		self.assertTrue(languageHandler.isNormalizedWin32Locale("mn-Mong-CN"))

	def test_isNormalizedWin32LocaleInvalidLocales(self):
		self.assertFalse(languageHandler.isNormalizedWin32Locale("pl_PL"))
		self.assertFalse(languageHandler.isNormalizedWin32Locale("de_CH"))
		self.assertFalse(languageHandler.isNormalizedWin32Locale("ru_RU"))

	def test_localeNormalizationForWin32(self):
		self.assertEqual(languageHandler.normalizeLocaleForWin32("en"), "en")
		self.assertEqual(languageHandler.normalizeLocaleForWin32("en-US"), "en-US")
		self.assertEqual(languageHandler.normalizeLocaleForWin32("en_US"), "en-US")
		self.assertEqual(languageHandler.normalizeLocaleForWin32("de-DE_phoneb"), "de-DE_phoneb")
		self.assertEqual(languageHandler.normalizeLocaleForWin32("de_DE_phoneb"), "de-DE_phoneb")


class Test_GetLocaleInfoEx_Wrappers(unittest.TestCase):
	"""Set of tests for wrappers around `GetLocaleInfoEx` from `languageHandler`"""

	POSSIBLE_CODE_PAGES_FOR_UNICODE_ONLY_LOCALES = {  # noqa: RUF012
		str(winBindings.kernel32.GetACP()),
		"65001",
	}

	def test_ValidEnglishLangNamesAreReturned(self):
		"""Smoke tests `languageHandler.englishLanguageNameFromNVDALocale` with some known locale names"""
		self.assertEqual(languageHandler.englishLanguageNameFromNVDALocale("en"), "English")
		self.assertEqual(languageHandler.englishLanguageNameFromNVDALocale("de"), "German")
		self.assertEqual(languageHandler.englishLanguageNameFromNVDALocale("ne"), "Nepali")
		self.assertEqual(languageHandler.englishLanguageNameFromNVDALocale("pt-BR"), "Portuguese")
		self.assertEqual(languageHandler.englishLanguageNameFromNVDALocale("de_CH"), "German")

	def test_noLangNameFromUnknownLocale(self):
		"""Smoke tests `languageHandler.englishLanguageNameFromNVDALocale`
		with locale names unknown to Windows"""
		self.assertIsNone(languageHandler.englishLanguageNameFromNVDALocale("an"))
		self.assertIsNone(languageHandler.englishLanguageNameFromNVDALocale("kmr"))

	def test_englishLanguageNameFromNVDALocaleNonASCIILangNames(self):
		"""Ensures that `languageHandler.englishLanguageNameFromNVDALocale`
		can deal with non ASCII language names returned from Windows."""
		self.assertEqual(languageHandler.englishLanguageNameFromNVDALocale("nb"), "Norwegian")
		self.assertEqual(languageHandler.englishLanguageNameFromNVDALocale("nb_NO"), "Norwegian")

	def test_ValidEnglishCountryNamesAreReturned(self):
		"""Smoke tests `languageHandler.englishCountryNameFromNVDALocale` with some known locale names"""
		self.assertEqual(languageHandler.englishCountryNameFromNVDALocale("en"), "United States")
		self.assertEqual(languageHandler.englishCountryNameFromNVDALocale("de"), "Germany")
		self.assertEqual(languageHandler.englishCountryNameFromNVDALocale("ne"), "Nepal")
		self.assertEqual(languageHandler.englishCountryNameFromNVDALocale("pt-BR"), "Brazil")
		self.assertEqual(languageHandler.englishCountryNameFromNVDALocale("pt-PT"), "Portugal")
		self.assertEqual(languageHandler.englishCountryNameFromNVDALocale("de_CH"), "Switzerland")

	def test_noCountryNameFromUnknownLocale(self):
		"""Smoke tests `languageHandler.englishCountryNameFromNVDALocale`
		with locale names unknown to Windows"""
		self.assertIsNone(languageHandler.englishCountryNameFromNVDALocale("an"))
		self.assertIsNone(languageHandler.englishCountryNameFromNVDALocale("kmr"))

	def test_englishCountryNameFromNVDALocaleLocaleWithDot(self):
		"""Ensures that `languageHandler.englishCountryNameFromNVDALocale` removes all dots
		from the affected country names."""
		self.assertEqual(languageHandler.englishCountryNameFromNVDALocale("zh_HK"), "Hong Kong SAR")

	def test_validAnsiCodePagesAreReturned(self):
		"""Smoke tests `languageHandler.ansiCodePageFromNVDALocale` with some known
		not Unicode only locale names"""
		self.assertEqual(languageHandler.ansiCodePageFromNVDALocale("en"), "1252")
		self.assertEqual(languageHandler.ansiCodePageFromNVDALocale("pl_PL"), "1250")
		self.assertEqual(languageHandler.ansiCodePageFromNVDALocale("ja_JP"), "932")
		self.assertEqual(languageHandler.ansiCodePageFromNVDALocale("de-CH"), "1252")

	def test_noCodePageFromUnknownLocale(self):
		"""Smoke tests `languageHandler.ansiCodePageFromNVDALocale`
		with locale names unknown to Windows"""
		self.assertIsNone(languageHandler.ansiCodePageFromNVDALocale("an"))
		self.assertIsNone(languageHandler.ansiCodePageFromNVDALocale("kmr"))

	def test_validAnsiCodePagesAreReturnedUnicodeOnlyLocales(self):
		"""Smoke tests `languageHandler.ansiCodePageFromNVDALocale` with some known
		Unicode only locale names"""
		self.assertIn(
			languageHandler.ansiCodePageFromNVDALocale("hi"),
			self.POSSIBLE_CODE_PAGES_FOR_UNICODE_ONLY_LOCALES,
		)
		self.assertIn(
			languageHandler.ansiCodePageFromNVDALocale("Ne"),
			self.POSSIBLE_CODE_PAGES_FOR_UNICODE_ONLY_LOCALES,
		)


class Test_languageHandler_setLocale(unittest.TestCase):
	"""Tests for the function languageHandler.setLocale"""

	SUPPORTED_LOCALES = [  # noqa: RUF012
		("en", "English_United States.1252"),
		("fa-IR", "Persian_Iran.1256"),
		("pl_PL", "Polish_Poland.1250"),
	]

	def setUp(self):
		"""
		`setLocale` doesn't change current NVDA language, so reset the locale using `setLanguage` to
		the current language for each test.
		"""
		languageHandler.setLanguage(languageHandler.getLanguage())

	@classmethod
	def tearDownClass(cls):
		"""
		`setLocale` doesn't change current NVDA language, so reset the locale using `setLanguage` to
		the current language so the tests can continue normally.
		"""
		languageHandler.setLanguage(languageHandler.getLanguage())

	def test_SupportedLocale_LocaleIsSet(self):
		"""
		Tests several locale formats that should result in an expected python locale being set.
		"""
		for localeName in self.SUPPORTED_LOCALES:
			with self.subTest(localeName=localeName):
				languageHandler.setLocale(localeName[0])
				self.assertEqual(locale.setlocale(locale.LC_ALL), localeName[1])

	def test_PythonUnsupportedLocale_LocaleUnchanged(self):
		"""
		Tests several locale formats that python doesn't support which will result in a return to the
		current locale
		"""
		original_locale = locale.setlocale(locale.LC_ALL)
		for localeName in UNSUPPORTED_WIN_LANGUAGES:
			with self.subTest(localeName=localeName):
				languageHandler.setLocale(localeName)
				self.assertEqual(locale.setlocale(locale.LC_ALL), original_locale)

	def test_NVDASupportedAndPythonSupportedLocale_LanguageCodeMatches(self):
		"""
		Tests all the translatable languages that NVDA shows in the user preferences
		excludes the locales that python doesn't support, as the expected behaviour is different.
		"""
		for localeName in TRANSLATABLE_LANGS - UNSUPPORTED_WIN_LANGUAGES:
			with self.subTest(localeName=localeName):
				languageHandler.setLocale(localeName)
				current_locale = locale.setlocale(locale.LC_ALL)
				# check that the language codes are correctly set for python
				# They can be set to the exact locale that was requested, to the locale gotten
				# from the language name if language_country cannot be set
				# or just to English name of the language.
				lang_country = languageHandler.localeStringFromLocaleCode(localeName)
				possibleVariants = {lang_country}
				if "65001" in lang_country:
					# Python normalizes Unicode Windows code page to 'utf8'
					possibleVariants.add(lang_country.replace("65001", "utf8"))
				if "_" in lang_country:
					possibleVariants.add(languageHandler.localeStringFromLocaleCode(localeName.split("_")[0]))
				possibleVariants.add(languageHandler.englishLanguageNameFromNVDALocale(localeName))
				self.assertIn(
					current_locale,
					possibleVariants,
					f"full values: {localeName} {current_locale}",
				)

	def test_WindowsLang_LocaleCanBeRetrieved(self):
		"""
		We don't know whether python supports a specific windows locale so just ensure locale isn't
		broken after testing these values.
		Even though we cannot use `locale.getlocale` when checking if the correct locale has been set
		in all other tests since it normalizes locale making it impossible to do comparisons
		it is important that whatever is being set can be retrieved with `getlocale`
		since some parts of Python standard library such as `time.strptime` relies on `getlocale`
		being able to return current locale.
		"""
		for localeName in WINDOWS_LANGS:
			with self.subTest(localeName=localeName):
				languageHandler.setLocale(localeName)
				locale.getlocale()


class Test_LanguageHandler_SetLanguage(unittest.TestCase):
	"""Tests for the function languageHandler.setLanguage"""

	def tearDown(self):
		"""
		Resets the language to whatever it was before the testing suite begun.
		"""
		languageHandler.setLanguage(self._prevLang)

	def __init__(self, *args, **kwargs):
		self._prevLang = languageHandler.getLanguage()

		winBindings.kernel32.SetThreadLocale(0)
		defaultThreadLocale = winBindings.kernel32.GetThreadLocale()
		self._defaultThreadLocaleName = languageHandler.windowsLCIDToLocaleName(
			defaultThreadLocale,
		)

		locale.setlocale(locale.LC_ALL, "")
		self._defaultPythonLocale = locale.setlocale(locale.LC_ALL)

		languageHandler.setLanguage(self._prevLang)
		super().__init__(*args, **kwargs)

	def test_NVDASupportedLanguages_LanguageIsSetCorrectly(self):
		"""
		Tests languageHandler.setLanguage, using all NVDA supported languages, which should do the following:
		- set the translation service and current NVDA language
		- set the windows locale for the thread (fallback to system default)
		- set the python locale for the thread (match the translation service, fallback to system default)
		"""
		for localeName in TRANSLATABLE_LANGS:
			with self.subTest(localeName=localeName):
				langOnly = localeName.split("_")[0]
				languageHandler.setLanguage(localeName)
				# check current NVDA language/translation service is set
				self.assertEqual(languageHandler.getLanguage(), localeName)

				# check Windows thread is set
				threadLocale = winBindings.kernel32.GetThreadLocale()
				threadLocaleName = languageHandler.windowsLCIDToLocaleName(threadLocale)
				threadLocaleLang = threadLocaleName.split("_")[0]
				if localeName in UNSUPPORTED_WIN_LANGUAGES:
					# our translatable locale isn't supported by windows
					# check that the system locale is unchanged
					self.assertEqual(self._defaultThreadLocaleName, threadLocaleName)
				else:
					# check that the language codes are correctly set for the thread
					self.assertEqual(
						langOnly,
						threadLocaleLang,
						f"full values: {localeName} {threadLocaleName}",
					)

				# check that the python locale is set
				python_locale = locale.setlocale(locale.LC_ALL)
				if localeName in UNSUPPORTED_WIN_LANGUAGES:
					# our translatable locale isn't supported by python
					# check that the system locale is unchanged
					self.assertEqual(self._defaultPythonLocale, python_locale)
				else:
					# check that the language codes are correctly set for python
					# They can be set to the exact locale that was requested, to the locale gotten
					# from the language name if language_country cannot be set
					# or just to English name of the language.
					lang_country = languageHandler.localeStringFromLocaleCode(localeName)
					possibleVariants = {lang_country}
					if "65001" in lang_country:
						# Python normalizes Unicode Windows code page to 'utf8'
						possibleVariants.add(lang_country.replace("65001", "utf8"))
					if "_" in lang_country:
						possibleVariants.add(
							languageHandler.localeStringFromLocaleCode(localeName.split("_")[0]),
						)
					possibleVariants.add(languageHandler.englishLanguageNameFromNVDALocale(localeName))
					self.assertIn(
						locale.setlocale(locale.LC_ALL),
						possibleVariants,
						f"full values: {localeName} {python_locale}",
					)

	def test_WindowsLanguages_NoErrorsThrown(self):
		"""
		We don't know whether python or our translator system supports a specific windows locale
		so just ensure the setLanguage process doesn't fail.
		"""
		for localeName in WINDOWS_LANGS:
			with self.subTest(localeName=localeName):
				languageHandler.setLanguage(localeName)


class Test_language_Normalization_for_NVDA(unittest.TestCase):
	"""Set of unit tests for `languageHandler.normalizeLanguage`."""

	def test_normalization_no_country_info(self):
		"""Makes sure that if no country info is provided language is normalized to lower case."""
		self.assertEqual("en", languageHandler.normalizeLanguage("en"))
		self.assertEqual("en", languageHandler.normalizeLanguage("EN"))
		self.assertEqual("kmr", languageHandler.normalizeLanguage("kmr"))

	def test_underscore_used_as_separator_after_normalization(self):
		"""Ensures that underscore is used to separate country info from language.
		Also implicitly test the fact that country code is converted to upper case."""
		self.assertEqual("pt_BR", languageHandler.normalizeLanguage("pt_BR"))
		self.assertEqual("pt_BR", languageHandler.normalizeLanguage("pt-BR"))

	def test_meta_languages_no_normalization(self):
		"""Ensures that for meta languages such as x-western `None` is returned."""
		self.assertIsNone(languageHandler.normalizeLanguage("x-western"))


class test_getAvailableLanguages(unittest.TestCase):
	"""Set of unit tests for `languageHandler.getAvailableLanguages`"""

	def test_langsListExpectedFormat(self):
		"""Ensures that for all languages except user default each element of the returned list consists of
		language code, and language  description containing language code
		(necessary since lang descriptions are localized to the default Windows language)."""
		for langCode, langDesc in languageHandler.getAvailableLanguages()[1:]:
			self.assertIn(langCode, langDesc)
			self.assertIn(languageHandler.getLanguageDescription(langCode), langDesc)

	def test_knownLanguageCodesInList(self):
		"""Ensure that expected languages are in the list."""
		langCodes = [lang[0] for lang in languageHandler.getAvailableLanguages()]
		self.assertIn("pl", langCodes)
		self.assertIn("ru", langCodes)
		self.assertIn("zh_TW", langCodes)
		self.assertIn("kmr", langCodes)

	def test_langsWithOutTranslationsNotInList(self):
		"""Ensure that languages which do  not have a translations
		(i.e. only symbol  files are present) are excluded ."""
		langCodes = [lang[0] for lang in languageHandler.getAvailableLanguages()]
		self.assertNotIn("be", langCodes)
		self.assertNotIn("te", langCodes)
		self.assertNotIn("zh", langCodes)
		self.assertNotIn("kok", langCodes)

	def test_manuallyAddedLocalesPresentInList(self):
		"""Some locales do not have translations, yet they should be  present in the list."""
		langCodes = [lang[0] for lang in languageHandler.getAvailableLanguages()]
		self.assertEqual("Windows", langCodes[0])
		self.assertIn("en", langCodes)

	def test_noDuplicates(self):
		seenLangCodes = set()
		seenLangDescs = set()
		for langCode, langDesc in languageHandler.getAvailableLanguages():
			self.assertNotIn(langCode, seenLangCodes)
			seenLangCodes.add(langCode)
			self.assertNotIn(langDesc, seenLangDescs)
			seenLangDescs.add(langDesc)

	def test_userDefaultDescriptionIsCorrect(self):
		"""Description for the 'user default' should not contain a language code."""
		userDefaultLangCode, userDefaultLangDesc = languageHandler.getAvailableLanguages()[0]
		self.assertEqual(userDefaultLangCode, "Windows")
		self.assertNotIn(userDefaultLangCode, userDefaultLangDesc)


def _compileCatalog(messages: dict[str, str]) -> bytes:
	"""Compiles messages to the binary format of gettext .mo files.
	:param messages: Maps message identifiers to translations, both in the form in which .mo files store them:
		plural forms are separated by a null character, and a context is separated from its message by \\x04.
	:return: The content of the .mo file.
	"""
	entries = sorted((key.encode("utf-8"), value.encode("utf-8")) for key, value in messages.items())
	HEADER_SIZE = 7 * 4
	TABLE_SIZE = len(entries) * 2 * 4
	tables = b""
	strings = b""
	stringsOffset = HEADER_SIZE + 2 * TABLE_SIZE
	for column in range(2):
		for entry in entries:
			tables += struct.pack("<2I", len(entry[column]), stringsOffset + len(strings))
			strings += entry[column] + b"\0"
	header = struct.pack(
		"<7I",
		0x950412DE,  # Magic number
		0,  # Version
		len(entries),
		HEADER_SIZE,
		HEADER_SIZE + TABLE_SIZE,
		0,  # Size of the optional hash table
		stringsOffset,
	)
	return header + tables + strings


class Test_partiallyTranslatedPlurals(unittest.TestCase):
	"""Tests that plural forms missing from a translation fall back to English."""

	LANG = "it"
	CATALOG = {  # noqa: RUF012
		"": "Content-Type: text/plain; charset=UTF-8\nPlural-Forms: nplurals=2; plural=(n != 1);\n",
		"%d percent\0%d percent": "%d percento\0",
		"%d row\0%d rows": "\0%d righe",
		"%d item\0%d items": "%d elemento\0%d elementi",
		"addonStore\x04%d add-on\0%d add-ons": "%d componente\0",
		"addonStore\x04%d update\0%d updates": "\0%d aggiornamenti",
	}

	def setUp(self):
		tempDir = tempfile.TemporaryDirectory()
		self.addCleanup(tempDir.cleanup)
		messagesDir = os.path.join(tempDir.name, "locale", self.LANG, "LC_MESSAGES")
		os.makedirs(messagesDir)
		with open(os.path.join(messagesDir, "nvda.mo"), "wb") as f:
			f.write(_compileCatalog(self.CATALOG))
		# Translations are looked up relative to the current directory.
		with contextlib.chdir(tempDir.name):
			translation, localeName = languageHandler._createGettextTranslation(self.LANG)
		self.assertEqual(localeName, self.LANG)
		assert translation is not None
		self.translation = translation

	def test_missingPluralFallsBackToEnglish(self):
		self.assertEqual(self.translation.ngettext("%d percent", "%d percent", 50) % 50, "50 percent")
		self.assertEqual(self.translation.ngettext("%d percent", "%d percent", 1) % 1, "1 percento")

	def test_missingSingularFallsBackToEnglish(self):
		self.assertEqual(self.translation.ngettext("%d row", "%d rows", 1), "%d row")
		self.assertEqual(self.translation.ngettext("%d row", "%d rows", 2), "%d righe")

	def test_missingFormWithContextFallsBackToEnglish(self):
		self.assertEqual(
			self.translation.npgettext("addonStore", "%d add-on", "%d add-ons", 2),
			"%d add-ons",
		)
		self.assertEqual(
			self.translation.npgettext("addonStore", "%d add-on", "%d add-ons", 1),
			"%d componente",
		)
		self.assertEqual(
			self.translation.npgettext("addonStore", "%d update", "%d updates", 1),
			"%d update",
		)

	def test_completeTranslationIsUsed(self):
		self.assertEqual(self.translation.ngettext("%d item", "%d items", 1), "%d elemento")
		self.assertEqual(self.translation.ngettext("%d item", "%d items", 2), "%d elementi")

	def test_untranslatedMessageIsInEnglish(self):
		self.assertEqual(self.translation.ngettext("%d link", "%d links", 1), "%d link")
		self.assertEqual(self.translation.ngettext("%d link", "%d links", 2), "%d links")
