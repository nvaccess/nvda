# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2010-2026 NV Access Limited, Babbage B.V., Mozilla Corporation, Cyrille Bougot,
# Leonard de Ruijter, Cary-rowen
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Core framework for handling input from the user.
Every piece of input from the user (e.g. a key press) is represented by an L{InputGesture}.
The singleton L{InputManager} (L{manager}) manages functionality related to input from the user.
For example, it is used to execute gestures and handle input help.
"""

import sys  # noqa: I001
import inspect
import os
import weakref
import time
from typing import (
	Any,
	TypeVar,
)
from collections.abc import Callable, Generator
from gui import blockAction
import configobj
from speech import sayAll
import baseObject
import addonHandler
import scriptHandler
import queueHandler
import api
import speech
import characterProcessing
import config
from fileUtils import FaultTolerantFile
import systemUtils
import watchdog
from logHandler import log
import globalVars
import languageHandler
import controlTypes
import extensionPoints
from NVDAState import WritePaths, shouldWriteToDisk


InputGestureBindingClassT = TypeVar("InputGestureBindingClassT")
ScriptNameT = str

InputGestureScriptT = tuple[InputGestureBindingClassT, ScriptNameT | None]
"""
The Python class and script name for each script;
the script name may be C{None} indicating that the gesture should be unbound for this class.
"""

#: Script category for emulated keyboard keys.
# Translators: The name of a category of NVDA commands.
SCRCAT_KBEMU = _("Emulated system keyboard keys")
#: Script category for miscellaneous commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_MISC = _("Miscellaneous")
#: Script category for Browse Mode  commands.
# Translators: The name of a category of NVDA commands.
SCRCAT_BROWSEMODE = _("Browse mode")
_INPUT_HELP_SPEECH_SYMBOL_LEVEL = characterProcessing.SymbolLevel.ALL


def _shouldSpellInputHelpCharacter(text: str) -> bool:
	"""Return whether input help should report a character via spelling."""
	return text.isspace() or (len(text) == 1 and text.isalpha() and text.isupper())


def _getNormalizedInputHelpTextSpeech(text: str, locale: str) -> str:
	"""Return normalized speech for the input-help speakText path."""
	return speech.processText(locale, text, _INPUT_HELP_SPEECH_SYMBOL_LEVEL).casefold()


def _getNormalizedInputHelpSpellingSpeech(text: str, locale: str) -> str:
	"""Return normalized speech for the input-help speakSpelling path."""
	return "".join(
		item
		for item in speech.getSpellingSpeech(
			text,
			locale=locale,
			endsUtterance=False,
			useCharMode=False,
		)
		if isinstance(item, str)
	).casefold()


class NoInputGestureAction(LookupError):
	"""Informs that there is no action to execute for a gesture."""


class InputGesture(baseObject.AutoPropertyObject):
	"""A single gesture of input from the user.
	For example, this could be a key press on a keyboard or Braille display or a click of the mouse.
	At the very least, subclasses must implement L{_get_identifiers}.
	"""

	cachePropertiesByDefault = True

	#: indicates that sayAll was running before this gesture
	#: @type: bool
	wasInSayAll = False

	#: Indicates that while in Input Help Mode, this gesture should be handled as if Input Help mode was currently off.
	#: @type: bool
	bypassInputHelp = False

	#: Indicates that this gesture should be reported in Input help mode. This would only be false
	#: for flooding Gestures like touch screen hovers.
	#: @type: bool
	reportInInputHelp = True

	#: Indicates whether executing this gesture should explicitly prevent the system from being idle.
	#: For example, the system is unaware of C{BrailleDisplayGesture} execution,
	#: and might even get into sleep mode when reading a long portion of text in braille.
	#: In contrast, the system is aware of C{KeyboardInputGesture} execution itself.
	shouldPreventSystemIdle: bool = False

	# typing information for auto property _get_identifiers
	identifiers: list[str] | tuple[str, ...]

	_abstract_identifiers = True

	def _get_identifiers(self):
		"""The identifier(s) which will be used in input gesture maps to represent this gesture.
		These identifiers will be normalized and looked up in order until a match is found.
		A single identifier should take the form: C{source:id}
		where C{source} is a few characters representing the source of this gesture
		and C{id} is the specific gesture.
		An example identifier is: C{kb(desktop):NVDA+1}

		This property should not perform normalization itself.
		However, please note the following regarding normalization.
		If C{id} contains multiple chunks separated by a + sign, they are considered to be ordered arbitrarily
		and may be reordered when normalized.
		Normalization also ensures that the entire identifier is lower case.
		For example, NVDA+control+f1 and control+nvda+f1 will match when normalized.
		See L{normalizeGestureIdentifier} for more details.

		Subclasses must implement this method.
		@return: One or more identifiers which uniquely identify this gesture.
		@rtype: list or tuple of str
		"""
		raise NotImplementedError

	# type information for auto property _get_normalizedIdentifiers
	normalizedIdentifiers: list[str]

	def _get_normalizedIdentifiers(self):
		"""The normalized identifier(s) for this gesture.
		This just normalizes the identifiers returned in L{identifiers}
		by calling L{normalizeGestureIdentifier} for each identifier.
		These normalized identifiers can be directly looked up in input gesture maps.
		Subclasses should not override this method.
		@return: One or more normalized identifiers which uniquely identify this gesture.
		@rtype: list of str
		"""
		return [normalizeGestureIdentifier(identifier) for identifier in self.identifiers]

	# type information for auto property _get_displayName
	displayName: str

	def _get_displayName(self):
		"""The name of this gesture as presented to the user.
		The base implementation calls L{getDisplayTextForIdentifier} for the first identifier.
		Subclasses need not override this unless they wish to provide a more optimal implementation.
		@return: The display name.
		@rtype: str
		"""
		return self.getDisplayTextForIdentifier(self.normalizedIdentifiers[0])[1]

	# type information for auto property _get_inputHelpCharacter
	inputHelpCharacter: str | None

	def _get_inputHelpCharacter(self) -> str | None:
		"""The character this gesture should additionally report in input help mode.

		The base implementation reports no extra character.
		Subclasses can override this to report a typed character when appropriate.
		"""
		return None

	#: Whether this gesture should be reported when reporting of command gestures is enabled.
	#: @type: bool
	shouldReportAsCommand = True

	#: whether this gesture represents a character being typed (i.e. not a potential command)
	#: @type bool
	isCharacter = False

	SPEECHEFFECT_CANCEL = "cancel"
	SPEECHEFFECT_PAUSE = "pause"
	SPEECHEFFECT_RESUME = "resume"
	#: The effect on speech when this gesture is executed; one of the SPEECHEFFECT_* constants or C{None}.
	speechEffectWhenExecuted = SPEECHEFFECT_CANCEL

	#: Whether this gesture is only a modifier, in which case it will not search for a script to execute.
	#: @type: bool
	isModifier = False

	def reportExtra(self):
		"""Report any extra information about this gesture to the user.
		This is called just after command gestures are reported.
		For example, it could be used to report toggle states.
		"""

	def _get_script(self):
		"""The script bound to this input gesture.
		@return: The script to be executed.
		@rtype: script function
		"""
		self.script = scriptHandler.findScript(self)
		return self.script

	def send(self):
		"""Send this gesture to the operating system.
		This is not possible for all sources.
		@raise NotImplementedError: If the source does not support sending of gestures.
		"""
		raise NotImplementedError

	#: typing information for autoproperty _get_scriptableObject
	scriptableObject: baseObject.ScriptableObject | None

	def _get_scriptableObject(self) -> baseObject.ScriptableObject | None:
		"""An object which contains scripts specific to this  gesture or type of gesture.
		This object will be searched for scripts before any other object when handling this gesture.
		@return: The gesture specific scriptable object or C{None} if there is none.
		"""
		return None

	@classmethod
	def getDisplayTextForIdentifier(cls, identifier):
		"""Get the text to be presented to the user describing a given gesture identifier.
		This should only be called with normalized gesture identifiers returned by the
		L{normalizedIdentifiers} property in the same subclass.
		For example, C{KeyboardInputGesture.getDisplayTextForIdentifier} should only be called
		for "kb:*" identifiers returned by C{KeyboardInputGesture.normalizedIdentifiers}.
		Most callers will want L{inputCore.getDisplayTextForIdentifier} instead.
		The display text consists of two strings:
		the gesture's source (e.g. "laptop keyboard")
		and the specific gesture (e.g. "alt+tab").
		@param identifier: The normalized gesture identifier in question.
		@type identifier: str
		@return: A tuple of (source, specificGesture).
		@rtype: tuple of (str, str)
		@raise Exception: If no display text can be determined.
		"""
		raise NotImplementedError

	def executeScript(self, script):
		"""
		Executes the given script with this gesture, using scriptHandler.executeScript.
		This is only implemented so as to allow Gesture subclasses
		to perform an action directly before / after the script executes.
		"""
		return scriptHandler.executeScript(script, self)


FlattenedGestureMapT = dict[
	str,  # moduleName.className
	dict[
		ScriptNameT | None,  # Script name
		str | list[str] | None,  # Normalized gestures
	],
]
ScriptT = Callable[[InputGesture], None]
_InternalGestureMapT = dict[
	str,  # Normalized gesture
	list[
		tuple[
			str,  # module
			str,  # class name
			ScriptNameT | None,  # script
		],
	],
]


class GlobalGestureMap:
	"""Maps gestures to scripts anywhere in NVDA.
	This is used to allow users and locales to bind gestures in addition to those bound by
	individual scriptable objects.
	Map entries will most often be loaded from a file using the L{load} method.
	See that method for details of the file format.
	"""

	def __init__(self, entries: FlattenedGestureMapT | None = None):
		"""Constructor.
		@param entries: Initial entries to add; see L{update} for the format.
		"""
		self._map: _InternalGestureMapT = {}
		#: Indicates that the last load or update contained an error.
		self.lastUpdateContainedError: bool = False
		#: The file name for this gesture map, if any.
		self.fileName: str | None = None
		if entries:
			self.update(entries)

	def clear(self):
		"""Clear this map."""
		self._map.clear()
		self.lastUpdateContainedError = False

	def add(
		self,
		gesture: str,
		module: str,
		className: str,
		script: ScriptNameT | None,
		replace: bool = False,
	):
		"""Add a gesture mapping.
		@param gesture: The gesture identifier.
		@param module: The name of the Python module containing the target script.
		@param className: The name of the class in L{module} containing the target script.
		@param script: The name of the target script
			or C{None} to unbind the gesture for this class.
		@param replace: if true replaces all existing bindings for this gesture with the given script,
			otherwise only appends this binding.
		"""
		gesture = normalizeGestureIdentifier(gesture)
		try:
			scripts = self._map[gesture]
		except KeyError:
			scripts = self._map[gesture] = []
		if replace:
			del scripts[:]
		scripts.append((module, className, script))

	def load(self, filename: str):
		"""Load map entries from a file.
		The file is an ini file.
		Each section contains entries for a particular scriptable object class.
		The section name must be the full Python module and class name.
		The key of each entry is the script name and the value is a comma separated list of one or more gestures.
		If the script name is "None", the gesture will be unbound for this class.
		For example, the following binds the "a" key to move to the next heading in virtual buffers
		and removes the default "h" binding::
			[virtualBuffers.VirtualBuffer]
			nextHeading = kb:a
			None = kb:h
		@param filename: The name of the file to load.
		"""
		self.fileName = filename
		try:
			conf = configobj.ConfigObj(filename, file_error=True, encoding="UTF-8")
		except (configobj.ConfigObjError, UnicodeDecodeError) as e:
			log.warning("Error in gesture map '%s': %s" % (filename, e))  # noqa: UP031
			self.lastUpdateContainedError = True
			return
		self.update(conf)

	def update(self, entries: FlattenedGestureMapT):
		"""Add multiple map entries.
		C{entries} must be a mapping of mappings.
		Each inner mapping contains entries for a particular scriptable object class.
		The key in the outer mapping must be the full Python module and class name.
		The key of each entry in the inner mappings is the script name
		and the value is one gesture string or a list of one or more gesture strings.
		If the script name is C{None}, the gesture will be unbound for this class.
		For example, the following binds the "a" key to move to the next heading in virtual buffers
		and removes the default "h" binding:
			{
				"virtualBuffers.VirtualBuffer": {
					"nextHeading": "kb:a",
					None: "kb:h",
				}
			}
		@param entries: The items to add.
		"""
		self.lastUpdateContainedError = False
		for locationName, location in entries.items():
			try:
				module, className = locationName.rsplit(".", 1)
			except:  # noqa: E722
				log.error("Invalid module/class specification: %s" % locationName)  # noqa: UP031
				self.lastUpdateContainedError = True
				continue
			for script, gestures in location.items():
				if script == "None":
					script = None
				if gestures in ("", None):
					gestures = ()
				elif isinstance(gestures, str):
					gestures = [gestures]
				for gesture in gestures:
					try:
						self.add(gesture, module, className, script)
					except:  # noqa: E722
						log.error("Invalid gesture: %s" % gesture)  # noqa: UP031
						self.lastUpdateContainedError = True
						continue

	def getScriptsForGesture(self, gesture: str) -> Generator[InputGestureScriptT]:
		"""Get the scripts associated with a particular gesture.
		@param gesture: The gesture identifier.
		@return: The Python class and script name for each script;
			the script name may be C{None} indicating that the gesture should be unbound for this class.
		"""
		try:
			scripts = self._map[gesture]
		except KeyError:
			return
		for moduleName, className, scriptName in scripts:
			try:
				module = sys.modules[moduleName]
			except KeyError:
				continue
			try:
				cls = getattr(module, className)
			except AttributeError:
				continue
			yield cls, scriptName

	def getScriptsForAllGestures(self):
		"""Get all of the scripts and their gestures.
		@return: The Python class, gesture and script name for each mapping;
			the script name may be C{None} indicating that the gesture should be unbound for this class.
		@rtype: generator of (class, str, str)
		"""
		for gesture in self._map:
			for cls, scriptName in self.getScriptsForGesture(gesture):
				yield cls, gesture, scriptName

	def remove(self, gesture: str, module: str, className: str, script: ScriptNameT):
		"""Remove a gesture mapping.
		@param gesture: The gesture identifier.
		@param module: The name of the Python module containing the target script.
		@param className: The name of the class in L{module} containing the target script.
		@param script: The name of the target script.
		@raise ValueError: If the requested mapping does not exist.
		"""
		gesture = normalizeGestureIdentifier(gesture)
		try:
			scripts = self._map[gesture]
		except KeyError:
			raise ValueError("Mapping not found")
		scripts.remove((module, className, script))

	def export(self) -> FlattenedGestureMapT:
		"""Exports this gesture map to a dictionary that can be saved to disk or imported into another gesture map."""
		out: FlattenedGestureMapT = {}
		for gesture, scripts in self._map.items():
			for module, className, script in scripts:
				key = f"{module}.{className}"
				try:
					outSect = out[key]
				except KeyError:
					out[key] = {}
					outSect = out[key]
				if script is None:
					script = "None"
				try:
					outVal = outSect[script]
				except KeyError:
					# Write the first value as a string so configobj doesn't output a comma if there's only one value.
					outVal = outSect[script] = gesture
				else:
					if isinstance(outVal, list):
						outVal.append(gesture)
					else:
						outSect[script] = [outVal, gesture]
		return out

	@blockAction.when(blockAction.Context.SECURE_MODE)
	def save(self):
		"""Save this gesture map to disk.
		@precondition: L{load} must have been called.
		"""
		if not shouldWriteToDisk():
			log.debug("Not saving user gesture map, as shouldWriteToDisk returned false.")
			return
		if not self.fileName:
			raise ValueError("No file name")
		out = configobj.ConfigObj(self.export(), encoding="UTF-8")
		out.filename = self.fileName

		with FaultTolerantFile(out.filename) as f:
			out.write(f)

	def __eq__(self, other: object) -> bool:
		if isinstance(other, GlobalGestureMap):
			return self._map == other._map
		return NotImplemented


decide_handleRawKey = extensionPoints.Decider()
"""
Notifies when a raw keyboard event is received, before any NVDA processing.
Handlers can decide whether the key should be processed by NVDA and/or passed to the OS.
:param vkCode: The virtual key code
:type vkCode: int
:param scanCode: The scan code
:type scanCode: int
:param extended: Whether this is an extended key
:type extended: bool
:param pressed: Whether this is a key press or release
:type pressed: bool
:param injected: Whether the event was injected by software rather than generated by the keyboard
:type injected: bool
:return: True to allow normal processing, False to block the key
:rtype: bool
"""

decide_executeGesture = extensionPoints.Decider()
"""
Notifies when a gesture is about to be executed,
and allows components or add-ons to decide whether or not to execute a gesture.
For example, when controlling a remote system with a connected local braille display,
braille display gestures should not be executed locally.
Handlers are called with one argument:
@param gesture: The gesture that is about to be executed.
@type gesture: L{InputGesture}
"""


class InputManager(baseObject.AutoPropertyObject):
	"""Manages functionality related to input from the user.
	Input includes key presses on the keyboard, as well as key presses on Braille displays, etc.
	"""

	#: a modifier gesture was just executed while sayAll was running
	#: @type: bool
	lastModifierWasInSayAll = False

	def __init__(self):
		#: The function to call when capturing gestures.
		#: If it returns C{False}, normal execution will be prevented.
		#: @type: callable
		self._captureFunc = None
		#: The gestures mapped for the NVDA locale.
		#: @type: L{GlobalGestureMap}
		self.localeGestureMap = GlobalGestureMap()
		#: The gestures mapped by the user.
		#: @type: L{GlobalGestureMap}
		self.userGestureMap = GlobalGestureMap()
		self.loadLocaleGestureMap()
		self.loadUserGestureMap()
		self._lastInputTime = None

	def executeGesture(self, gesture):
		"""Perform the action associated with a gesture.
		@param gesture: The gesture to execute.
		@type gesture: L{InputGesture}
		@raise NoInputGestureAction: If there is no action to perform.
		"""
		if watchdog.isAttemptingRecovery:
			# The core is dead, so don't try to perform an action.
			# This lets gestures pass through unhindered where possible,
			# as well as stopping a flood of actions when the core revives.
			raise NoInputGestureAction

		if not decide_executeGesture.decide(gesture=gesture):
			# A registered handler decided that this gesture shouldn't be executed.
			# Purposely do not raise a NoInputGestureAction here, as that could
			# lead to unexpected behavior for gesture emulation, i.e. the gesture will be send to the system
			# when the decider decided not to execute it.
			log.debug(
				"Gesture execution canceled by handler registered to decide_executeGesture extension point",
			)
			return

		script = gesture.script
		focus = api.getFocusObject()
		if focus.sleepMode is focus.SLEEP_FULL or (
			focus.sleepMode and not getattr(script, "allowInSleepMode", False)
		):
			raise NoInputGestureAction

		wasInSayAll = False
		if gesture.isModifier:
			if not self.lastModifierWasInSayAll:
				wasInSayAll = self.lastModifierWasInSayAll = sayAll.SayAllHandler.isRunning()
		elif self.lastModifierWasInSayAll:
			wasInSayAll = True
			self.lastModifierWasInSayAll = False
		else:
			wasInSayAll = sayAll.SayAllHandler.isRunning()
		if wasInSayAll:
			gesture.wasInSayAll = True

		immediate = getattr(gesture, "_immediate", True)
		speechEffect = gesture.speechEffectWhenExecuted
		if speechEffect == gesture.SPEECHEFFECT_CANCEL:
			# Import late to avoid circular import.
			import braille

			if braille.handler:

				@braille.handler.suppressClearBrailleRegions(script)
				def suppressCancelSpeech():
					speech.cancelSpeech()

				queueHandler.queueFunction(
					queueHandler.eventQueue,
					suppressCancelSpeech,
					_immediate=immediate,
				)
			else:
				queueHandler.queueFunction(
					queueHandler.eventQueue,
					speech.cancelSpeech,
					_immediate=immediate,
				)

		elif speechEffect in (gesture.SPEECHEFFECT_PAUSE, gesture.SPEECHEFFECT_RESUME):
			queueHandler.queueFunction(
				queueHandler.eventQueue,
				speech.pauseSpeech,
				speechEffect == gesture.SPEECHEFFECT_PAUSE,
			)

		if gesture.shouldPreventSystemIdle:
			systemUtils.preventSystemIdle()

		if log.isEnabledFor(log.IO) and not gesture.isModifier:
			self._lastInputTime = time.time()
			log.io("Input: %s" % gesture.identifiers[0])  # noqa: UP031

		if self._captureFunc:
			try:
				if self._captureFunc(gesture) is False:
					return
			except:  # noqa: E722
				log.error("Error in capture function, disabling", exc_info=True)  # noqa: G201
				self._captureFunc = None

		if gesture.isModifier:
			raise NoInputGestureAction

		if config.conf["keyboard"]["speakCommandKeys"] and gesture.shouldReportAsCommand:
			queueHandler.queueFunction(
				queueHandler.eventQueue,
				speech.speakMessage,
				gesture.displayName,
				_immediate=True,
			)

		gesture.reportExtra()

		# #2953: if an intercepted command Script (script that sends a gesture) is queued
		# then queue all following gestures (that don't have a script) with a fake script so that they remain in order.
		if not script and scriptHandler._numIncompleteInterceptedCommandScripts:
			script = lambda gesture: gesture.send()

		if script:
			scriptHandler.queueScript(script, gesture)
			return
		else:
			# Clear memorized last script to avoid getLastScriptRepeatCount detect a repeat
			# in case an unbound gesture is executed between two identical bound gestures.
			queueHandler.queueFunction(queueHandler.eventQueue, scriptHandler.clearLastScript)
			raise NoInputGestureAction

	def _get_isInputHelpActive(self):
		"""Whether input help is enabled, wherein the function of each key pressed by the user is reported but not executed.
		@rtype: bool
		"""
		return self._captureFunc == self._inputHelpCaptor

	def _set_isInputHelpActive(self, enable):
		if enable:
			self._captureFunc = self._inputHelpCaptor
		elif self.isInputHelpActive:
			self._captureFunc = None

	def _inputHelpCaptor(self, gesture):
		bypass = gesture.bypassInputHelp or getattr(gesture.script, "bypassInputHelp", False)
		immediate = getattr(gesture, "_immediate", True)
		queueHandler.queueFunction(
			queueHandler.eventQueue,
			self._handleInputHelp,
			gesture,
			onlyLog=bypass or not gesture.reportInInputHelp,
			_immediate=immediate,
		)
		return bypass

	def _handleInputHelp(self, gesture: InputGesture, onlyLog: bool = False) -> None:
		displayName = gesture.displayName
		inputHelpCharacter = gesture.inputHelpCharacter
		reportInputHelpCharacter = False
		spellInputHelpCharacter = False
		script = gesture.script
		scriptDescription = None
		runScript = False
		logMsg = "Input help: gesture %s" % gesture.identifiers[0]  # noqa: UP031
		if script:
			scriptName = scriptHandler.getScriptName(script)
			logMsg += ", bound to script %s" % scriptName  # noqa: UP031
			scriptLocation = scriptHandler.getScriptLocation(script)
			if scriptLocation:
				logMsg += " on %s" % scriptLocation  # noqa: UP031
			if scriptName == "toggleInputHelp":
				runScript = True
			else:
				desc = script.__doc__
				if desc:
					scriptDescription = desc

		log.info(logMsg)
		if onlyLog:
			return

		addonMessage: str | None = None
		if script and not runScript:
			try:
				addon = addonHandler.getCodeAddon(inspect.unwrap(script))
			except addonHandler.AddonError:
				pass
			else:
				# Translators: In input help, identifies the add-on providing the command, after its description.
				addonMessage = _("From {addon}").format(addon=addon.manifest["summary"])

		locale = speech.getCurrentLanguage()
		if inputHelpCharacter is not None:
			spellInputHelpCharacter = _shouldSpellInputHelpCharacter(inputHelpCharacter)
			displayNameSpeech = _getNormalizedInputHelpTextSpeech(displayName, locale)
			inputHelpCharacterSpeech = (
				_getNormalizedInputHelpSpellingSpeech(inputHelpCharacter, locale)
				if spellInputHelpCharacter
				else _getNormalizedInputHelpTextSpeech(inputHelpCharacter, locale)
			)
			reportInputHelpCharacter = displayNameSpeech != inputHelpCharacterSpeech

		brailleItems = [displayName]
		if reportInputHelpCharacter:
			brailleItems.append(inputHelpCharacter)
		if scriptDescription:
			brailleItems.append(scriptDescription)
		if addonMessage:
			brailleItems.append(addonMessage)

		import braille

		braille.handler.message("\t\t".join(brailleItems))
		# Punctuation must be spoken for the gesture name so that punctuation keys are spoken.
		speech.speakText(
			displayName,
			reason=controlTypes.OutputReason.MESSAGE,
			symbolLevel=_INPUT_HELP_SPEECH_SYMBOL_LEVEL,
		)
		if reportInputHelpCharacter:
			if spellInputHelpCharacter:
				speech.speakSpelling(inputHelpCharacter)
			else:
				speech.speakText(
					inputHelpCharacter,
					reason=controlTypes.OutputReason.MESSAGE,
					symbolLevel=_INPUT_HELP_SPEECH_SYMBOL_LEVEL,
				)
		if scriptDescription:
			speech.speakMessage(scriptDescription)
		if addonMessage:
			speech.speakMessage(addonMessage)

		if runScript:
			script(gesture)

	def loadUserGestureMap(self):
		self.userGestureMap.clear()
		try:
			self.userGestureMap.load(WritePaths.gesturesConfigFile)
		except OSError:
			log.debugWarning("No user gesture map")

	def loadLocaleGestureMap(self):
		self.localeGestureMap.clear()
		lang = languageHandler.getLanguage()
		try:
			self.localeGestureMap.load(os.path.join(globalVars.appDir, "locale", lang, "gestures.ini"))
		except OSError:
			try:
				self.localeGestureMap.load(
					os.path.join(globalVars.appDir, "locale", lang.split("_")[0], "gestures.ini"),
				)
			except OSError:
				log.debugWarning("No locale gesture map for language %s" % lang)  # noqa: UP031

	def emulateGesture(self, gesture):
		"""Convenience method to emulate a gesture.
		First, an attempt will be made to execute the gesture using L{executeGesture}.
		If that fails, the gesture will be sent to the operating system if possible using L{InputGesture.send}.
		@param gesture: The gesture to execute.
		@type gesture: L{InputGesture}
		"""
		try:
			return self.executeGesture(gesture)
		except NoInputGestureAction:
			pass
		try:
			gesture.send()
		except NotImplementedError:
			pass

	def getAllGestureMappings(self, obj=None, ancestors=None):
		if not obj:
			obj = api.getFocusObject()
			ancestors = api.getFocusAncestors()
		return _AllGestureMappingsRetriever(obj, ancestors).results


class _AllGestureMappingsRetriever:
	results: dict[
		str,  # category name
		dict[
			str,  # command display name
			Any,  # AllGesturesScriptInfo
		],
	]

	def __init__(self, obj, ancestors):
		self.results = {}
		self.scriptInfo = {}
		self.handledGestures = set()

		self.addGlobalMap(manager.userGestureMap)
		self.addGlobalMap(manager.localeGestureMap)
		import braille

		gmap = braille.handler.display.gestureMap if braille.handler and braille.handler.display else None
		if gmap:
			self.addGlobalMap(gmap)

		# Global plugins.
		import globalPluginHandler

		for plugin in globalPluginHandler.runningPlugins:
			self.addObj(plugin)

		# App module.
		app = obj.appModule
		if app:
			self.addObj(app)

		# Braille display driver
		if isinstance(braille.handler.display, baseObject.ScriptableObject):
			self.addObj(braille.handler.display)

		# Vision enhancement provider
		import vision

		for provider in vision.handler.getActiveProviderInstances():
			if isinstance(provider, baseObject.ScriptableObject):
				self.addObj(provider)

		# Tree interceptor.
		ti = obj.treeInterceptor
		if ti:
			self.addObj(ti)

		# NVDAObject.
		self.addObj(obj)
		for anc in reversed(ancestors):
			self.addObj(anc, isAncestor=True)

		import globalCommands

		# Configuration profiles
		self.addObj(globalCommands.configProfileActivationCommands)

		# Global commands.
		self.addObj(globalCommands.commands)

	def addResult(self, scriptInfo):
		"""
		@type scriptInfo: AllGesturesScriptInfo
		"""
		self.scriptInfo[scriptInfo.cls, scriptInfo.scriptName] = scriptInfo
		try:
			cat = self.results[scriptInfo.category]
		except KeyError:
			cat = self.results[scriptInfo.category] = {}
		cat[scriptInfo.displayName] = scriptInfo

	def addGlobalMap(self, gmap):
		for cls, gesture, scriptName in gmap.getScriptsForAllGestures():
			key = (cls, gesture)
			if key in self.handledGestures:
				continue
			self.handledGestures.add(key)
			if scriptName is None:
				# The global map specified that no script should execute for this gesture and object.
				continue
			try:
				scriptInfo = self.scriptInfo[cls, scriptName]
			except KeyError:
				if scriptName.startswith("kb:"):
					scriptInfo = self.makeKbEmuScriptInfo(cls, kbGestureIdentifier=scriptName)
				else:
					try:
						script = getattr(cls, "script_%s" % scriptName)  # noqa: UP031
					except AttributeError:
						log.debugWarning(
							f"Unable to bind gesture: script '{scriptName}' not found in class {cls}.",
						)
						self.handledGestures.remove(key)
						continue
					scriptInfo = self.makeNormalScriptInfo(cls, scriptName, script)
					if not scriptInfo:
						# Scripts with no description are not displayed in the Input gesture dialog.
						continue
				self.addResult(scriptInfo)
			scriptInfo.gestures.append(gesture)

	@classmethod
	def makeKbEmuScriptInfo(cls, scriptCls, kbGestureIdentifier):
		"""
		@rtype AllGesturesScriptInfo
		"""
		info = KbEmuScriptInfo(scriptCls, kbGestureIdentifier)
		info.category = SCRCAT_KBEMU
		info.displayName = getDisplayTextForGestureIdentifier(
			normalizeGestureIdentifier(kbGestureIdentifier),
		)[1]
		return info

	@classmethod
	def makeNormalScriptInfo(cls, scriptCls, scriptName, script):
		info = AllGesturesScriptInfo(scriptCls, scriptName)
		info.category = cls.getScriptCategory(scriptCls, script)
		info.displayName = script.__doc__
		if not info.displayName:
			return None
		return info

	@classmethod
	def getScriptCategory(cls, scriptCls, script):
		try:
			return script.category
		except AttributeError:
			pass
		try:
			return scriptCls.scriptCategory
		except AttributeError:
			pass
		return SCRCAT_MISC

	def addObj(self, obj, isAncestor=False):
		scripts = {}
		for cls in obj.__class__.__mro__:
			for scriptName, script in cls.__dict__.items():
				if not scriptName.startswith("script_"):
					continue
				if isAncestor and not getattr(script, "canPropagate", False):
					continue
				scriptName = scriptName[7:]
				try:
					scriptInfo = self.scriptInfo[cls, scriptName]
				except KeyError:
					scriptInfo = self.makeNormalScriptInfo(cls, scriptName, script)
					if not scriptInfo:
						continue
					self.addResult(scriptInfo)
				scripts[script] = scriptInfo
		for gesture, script in obj._gestureMap.items():
			try:
				scriptInfo = scripts[script]
			except KeyError:
				continue
			key = (scriptInfo.cls, gesture)
			if key in self.handledGestures:
				continue
			self.handledGestures.add(key)
			scriptInfo.gestures.append(gesture)


class AllGesturesScriptInfo:
	__slots__ = ("category", "cls", "displayName", "gestures", "scriptName")

	def __init__(self, cls, scriptName):
		self.cls = cls
		self.scriptName = scriptName
		self.gestures = []

	@property
	def moduleName(self):
		return self.cls.__module__

	@property
	def className(self):
		return self.cls.__name__


class KbEmuScriptInfo(AllGesturesScriptInfo):
	pass


def normalizeGestureIdentifier(identifier):
	"""Normalize a gesture identifier so that it matches other identifiers for the same gesture.
	First, the entire identifier is converted to lower case.
	Then, any items separated by a + sign after the source prefix are considered to be of indeterminate order
	and are sorted by character.
	This is done because, for example, "kb:shift+alt+downArrow"
	must be treated the same as "kb:alt+shift+downarrow".
	"""
	identifier = identifier.lower()
	prefix, main = identifier.split(":", 1)
	main = main.split("+")
	# The order of the parts doesn't matter as far as the user is concerned,
	# but we need them to be in a determinate order so they will match other gesture identifiers.
	# We sort them by character.
	main.sort()
	main = "+".join(main)
	return f"{prefix}:{main}"


#: Maps registered source prefix strings to L{InputGesture} classes.
gestureSources = weakref.WeakValueDictionary()


def registerGestureSource(source, gestureCls):
	"""Register an input gesture class for a source prefix string.
	The specified gesture class will be used for queries regarding all gesture identifiers with the given source prefix.
	For example, if "kb" is registered with the C{KeyboardInputGesture} class,
	any queries for "kb:tab" or "kb(desktop):tab" will be directed to the C{KeyboardInputGesture} class.
	If there is no exact match for the source, any parenthesized portion is stripped.
	For example, for "br(baum):d1", if "br(baum)" isn't registered,
	"br" will be used if it is registered.
	This registration is used, for example, to get the display text for a gesture identifier.
	@param source: The source prefix for associated gesture identifiers.
	@type source: str
	@param gestureCls: The input gesture class.
	@type gestureCls: L{InputGesture}
	"""
	gestureSources[source] = gestureCls


def _getGestureClsForIdentifier(identifier):
	"""Get the registered gesture class for an identifier."""
	source = identifier.split(":", 1)[0]
	try:
		return gestureSources[source]
	except KeyError:
		pass
	genSource = source.split("(", 1)[0]
	if genSource:
		try:
			return gestureSources[genSource]
		except KeyError:
			pass
	raise LookupError("Gesture source not registered: %s" % source)  # noqa: UP031


def getDisplayTextForGestureIdentifier(identifier):
	"""Get the text to be presented to the user describing a given gesture identifier.
	The display text consists of two strings:
	the gesture's source (e.g. "laptop keyboard")
	and the specific gesture (e.g. "alt+tab").
	@param identifier: The normalized gesture identifier in question.
	@type identifier: str
	@return: A tuple of (source, specificGesture).
	@rtype: tuple of (str, str)
	@raise LookupError: If no display text can be determined.
	"""
	gcls = _getGestureClsForIdentifier(identifier)
	try:
		return gcls.getDisplayTextForIdentifier(identifier)
	except:  # noqa: TRY203
		raise
		raise LookupError("Couldn't get display text for identifier: %s" % identifier)  # noqa: UP031


#: The singleton input manager instance.
manager: InputManager | None = None


def initialize():
	"""Initializes input core, creating a global L{InputManager} singleton."""
	global manager
	manager = InputManager()


def terminate():
	"""Terminates input core."""
	global manager
	manager = None


def logTimeSinceInput():
	"""Log the time since the last input was received.
	This does nothing if time since input logging is disabled.
	"""
	if (
		not log.isEnabledFor(log.IO)
		or not config.conf["debugLog"]["timeSinceInput"]
		or not manager
		or not manager._lastInputTime
	):
		return
	log.io("%.3f sec since input" % (time.time() - manager._lastInputTime))
