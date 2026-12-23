# A part of NonVisual Desktop Access (NVDA)
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.
# Copyright (C) 2006-2026 NV Access Limited, Peter Vágner, Aleksey Sadovoy, Babbage B.V., Bill Dengler,
# Julien Cochuyt, Leonard de Ruijter, Cyrille Bougot

from .speech import (  # noqa: I001
	_extendSpeechSequence_addMathForTextInfo,
	_getSpellingSpeechAddCharMode,
	_getSpellingCharAddCapNotification,
	_getSpellingSpeechWithoutCharMode,
	_getPlaceholderSpeechIfTextEmpty,
	_getSelectionMessageSpeech,
	_getSpeakMessageSpeech,
	_manager,
	_objectSpeech_calculateAllowedProps,
	_suppressSpeakTypedCharacters,
	BLANK_CHUNK_CHARS,
	cancelSpeech,
	CHUNK_SEPARATOR,
	clearTypedWordBuffer,
	FIRST_NONCONTROL_CHAR,
	getCharDescListFromText,
	getControlFieldSpeech,
	getCurrentLanguage,
	getFormatFieldSpeech,
	getIndentationSpeech,
	getObjectPropertiesSpeech,
	getObjectSpeech,
	getPreselectedTextSpeech,
	getPropertiesSpeech,
	getSpellingSpeech,
	getState,
	getTableInfoSpeech,
	getTextInfoSpeech,
	IDT_BASE_FREQUENCY,
	IDT_MAX_SPACES,
	getIndentToneDuration,
	isBlank,
	isSpeaking,
	LANGS_WITH_CONJUNCT_CHARS,
	pauseSpeech,
	processText,
	PROTECTED_CHAR,
	RE_CONVERT_WHITESPACE,
	RE_INDENTATION_CONVERT,
	RE_INDENTATION_SPLIT,
	setSpeechMode,
	speak,
	speakMessage,
	speakSsml,
	speakObject,
	speakObjectProperties,
	speakPreselectedText,
	speakSelectionChange,
	speakSelectionMessage,
	speakSpelling,
	speakText,
	speakTextInfo,
	SpeakTextInfoState,
	speakTextSelected,
	speakTypedCharacters,
	SpeechMode,
	spellTextInfo,
	splitTextIndentation,
)
from . import history
from .extensions import speechCanceled, post_speechPaused, pre_speechQueued, filter_speechSequence, pre_speech
from .languageHandling import getSpeechSequenceWithLangs
from .priorities import Spri

from .types import (
	SpeechSequence,
	SequenceItemT,
	logBadSequenceTypes,
	GeneratorWithReturn,
	_flattenNestedSequences,
)

__all__ = [  # noqa: RUF022
	# from .priorities
	"Spri",
	# from .types
	"SpeechSequence",
	"SequenceItemT",
	"logBadSequenceTypes",
	"GeneratorWithReturn",
	"_flattenNestedSequences",
	# from .speech
	"_getSpellingSpeechAddCharMode",
	"_getSpellingCharAddCapNotification",
	"_getSpellingSpeechWithoutCharMode",
	"_extendSpeechSequence_addMathForTextInfo",
	"_getPlaceholderSpeechIfTextEmpty",
	"_getSelectionMessageSpeech",
	"_getSpeakMessageSpeech",
	"_manager",
	"_objectSpeech_calculateAllowedProps",
	"_suppressSpeakTypedCharacters",
	"BLANK_CHUNK_CHARS",
	"cancelSpeech",
	"CHUNK_SEPARATOR",
	"clearTypedWordBuffer",
	"FIRST_NONCONTROL_CHAR",
	"getCharDescListFromText",
	"getControlFieldSpeech",
	"getCurrentLanguage",
	"getFormatFieldSpeech",
	"getIndentationSpeech",
	"getObjectPropertiesSpeech",
	"getObjectSpeech",
	"getPreselectedTextSpeech",
	"getPropertiesSpeech",
	"getSpellingSpeech",
	"getState",
	"getTableInfoSpeech",
	"getTextInfoSpeech",
	"IDT_BASE_FREQUENCY",
	"IDT_MAX_SPACES",
	"getIndentToneDuration",
	"isBlank",
	"isSpeaking",
	"LANGS_WITH_CONJUNCT_CHARS",
	"pauseSpeech",
	"processText",
	"PROTECTED_CHAR",
	"RE_CONVERT_WHITESPACE",
	"RE_INDENTATION_CONVERT",
	"RE_INDENTATION_SPLIT",
	"setSpeechMode",
	"speak",
	"speakSsml",
	"speakMessage",
	"speakObject",
	"speakObjectProperties",
	"speakPreselectedText",
	"speakSelectionChange",
	"speakSelectionMessage",
	"speakSpelling",
	"speakText",
	"speakTextInfo",
	"SpeakTextInfoState",
	"speakTextSelected",
	"speakTypedCharacters",
	"SpeechMode",
	"spellTextInfo",
	"splitTextIndentation",
	"speechCanceled",
	"post_speechPaused",
	"pre_speechQueued",
]

import synthDriverHandler  # noqa: I001
import config
from .speech import initialize as speechInitialize
from .sayAll import initialize as sayAllInitialize


def initialize() -> None:
	"""Loads and sets the synth driver configured in nvda.ini.
	Initializes the state of speech and initializes the sayAllHandler
	"""
	synthDriverHandler.initialize()
	synthDriverHandler.setSynth(config.conf["speech"]["synth"])
	speechInitialize()
	sayAllInitialize(
		speak,
		speakObject,
		getTextInfoSpeech,
		SpeakTextInfoState,
	)
	history.initialize()
	filter_speechSequence.register(getSpeechSequenceWithLangs)
	pre_speech.register(history.speechHistoryBuffer.addSequence)


def terminate():
	synthDriverHandler.setSynth(None)
	filter_speechSequence.unregister(getSpeechSequenceWithLangs)
	pre_speech.unregister(history.speechHistoryBuffer.addSequence)
