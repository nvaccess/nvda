# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Cary-rowen, Leonard de Ruijter
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for NVDAObjects.UIA."""

import unittest  # noqa: I001
from unittest.mock import Mock, patch

import api
import controlTypes
import eventHandler
from NVDAObjects.behaviors import EditableTextWithAutoSelectDetection
from NVDAObjects.UIA import ListItem, MenuItem, UIA, _NetFrameworkWinFormsComboBox, rune, web
import oleacc
import textInfos
import UIAHandler
from winBindings import user32


class TestMenuItemDescription(unittest.TestCase):
	def test_legacyDescriptionFallback(self) -> None:
		menuItem = object.__new__(MenuItem)
		menuItem.name = "Name"
		menuItem.UIAElement = Mock(
			cachedFrameworkID="WinForm",
			cachedProviderDescription=(
				"managed:System.Windows.Forms.ToolStripMenuItem+ToolStripMenuItemAccessibleObject, "
				"System.Windows.Forms, Version=4.0.0.0"
			),
		)
		notSupportedValue = object()
		testCases = (
			("UIA description", "Legacy description", "UIA description", False),
			("", "Legacy description", "Legacy description", True),
			("Name", "Legacy description", "Legacy description", True),
			("Name", "Name", None, True),
			("Name", notSupportedValue, None, True),
		)
		for uiaDescription, legacyDescription, expectedDescription, shouldReadLegacyDescription in testCases:
			with (
				self.subTest(
					uiaDescription=uiaDescription,
					legacyDescription=legacyDescription,
				),
				patch.object(UIA, "_get_description", return_value=uiaDescription),
				patch.object(
					MenuItem,
					"_getUIACacheablePropertyValue_handlesCOMErrors",
					return_value=legacyDescription,
				) as getLegacyDescription,
			):
				self.assertEqual(expectedDescription, menuItem._get_description())
				if shouldReadLegacyDescription:
					getLegacyDescription.assert_called_once()
				else:
					getLegacyDescription.assert_not_called()

	def test_legacyDescriptionFallbackIsLimitedToNetFrameworkWinFormsToolStripMenuItems(self) -> None:
		menuItem = object.__new__(MenuItem)
		menuItem.name = "Name"
		for frameworkID, providerDescription in (
			(
				"WPF",
				"managed:System.Windows.Forms.ToolStripMenuItem+ToolStripMenuItemAccessibleObject, "  # noqa: ISC004
				"System.Windows.Forms, Version=4.0.0.0",
			),
			(
				"WinForm",
				"managed:System.Windows.Forms.ToolStripMenuItem+ToolStripMenuItemAccessibleObject, "  # noqa: ISC004
				"System.Windows.Forms, Version=8.0.0.0",
			),
			("WinForm", "System.Windows.Forms.Button, System.Windows.Forms, Version=4.0.0.0"),
		):
			with (
				self.subTest(frameworkID=frameworkID, providerDescription=providerDescription),
				patch.object(UIA, "_get_description", return_value=""),
				patch.object(
					MenuItem,
					"_getUIACacheablePropertyValue_handlesCOMErrors",
					return_value="Legacy description",
				) as getLegacyDescription,
			):
				menuItem.UIAElement = Mock(
					cachedFrameworkID=frameworkID,
					cachedProviderDescription=providerDescription,
				)
				self.assertEqual("", menuItem._get_description())
				getLegacyDescription.assert_not_called()


class TestUIAFocusEvent(unittest.TestCase):
	def test_shouldAllowUIAFocusEventIgnoresStaleCache(self):
		obj = object.__new__(UIA)
		obj.UIAElement = Mock(currentHasKeyboardFocus=False)

		with patch.object(UIA, "_getUIACacheablePropertyValue", return_value=True) as getCachedValue:
			self.assertFalse(obj._get_shouldAllowUIAFocusEvent())
			getCachedValue.assert_not_called()

	def test_focusEventObjectFetchesCurrentName(self) -> None:
		"""An object created for a UIA focus event gets its name from the focus prefetch.
		The name cached with the event is not used.
		"""
		sender = Mock()
		sender.getCachedPropertyValueEx.return_value = "old name"
		sender.buildUpdatedCache.return_value = Mock(
			getCachedPropertyValueEx=Mock(return_value="new name"),
		)
		obj = UIA.__new__(UIA)
		obj.UIAElement = sender
		elementCache = obj._coreCycleUIAPropertyCacheElementCache
		for ID in UIAHandler._focusEventCachedPropertyIDs:
			elementCache[ID] = sender

		with patch.object(UIAHandler, "handler"):
			obj._prefetchUIACacheForPropertyIDs(obj._focusPrefetchUIAPropertyIDs | obj._UIAStatesPropertyIDs)
		self.assertEqual(obj.name, "new name")
		sender.getCurrentPropertyValueEx.assert_not_called()


class TestMenuItemStates(unittest.TestCase):
	def test_legacyCheckedStateFallback(self) -> None:
		menuItem = object.__new__(MenuItem)
		testCases = (
			(
				set(),
				oleacc.STATE_SYSTEM_CHECKED,
				{controlTypes.State.CHECKABLE, controlTypes.State.CHECKED},
				True,
			),
			(set(), 0, set(), True),
			(
				{controlTypes.State.CHECKABLE},
				oleacc.STATE_SYSTEM_CHECKED,
				{controlTypes.State.CHECKABLE},
				False,
			),
		)
		for uiaStates, legacyState, expectedStates, shouldReadLegacyState in testCases:
			with (
				self.subTest(
					uiaStates=uiaStates,
					legacyState=legacyState,
				),
				patch.object(UIA, "_get_states", return_value=uiaStates.copy()),
				patch.object(
					MenuItem,
					"_getUIACacheablePropertyValue_handlesCOMErrors",
					return_value=legacyState,
				) as getLegacyState,
			):
				self.assertEqual(expectedStates, menuItem._get_states())
				if shouldReadLegacyState:
					getLegacyState.assert_called_once_with(
						UIAHandler.UIA_LegacyIAccessibleStatePropertyId,
						True,
					)
				else:
					getLegacyState.assert_not_called()


class _TestNetFrameworkWinFormsComboBox(_NetFrameworkWinFormsComboBox):
	processID: int = 1
	windowHandle: int = 100


class _ComboLBoxListItem(ListItem):
	processID: int = 1
	windowClassName: str = "ComboLBox"
	windowHandle: int = 200


class TestNetFrameworkWinFormsComboBox(unittest.TestCase):
	def setUp(self) -> None:
		self.comboBox: _TestNetFrameworkWinFormsComboBox = object.__new__(
			_TestNetFrameworkWinFormsComboBox,
		)
		self.comboBox.event_valueChange = Mock()

	def test_initOverlayClassRequestsElementSelectedEvents(self) -> None:
		with patch.object(eventHandler, "requestEvents", autospec=True) as requestEvents:
			self.comboBox.initOverlayClass()
		requestEvents.assert_called_once_with(
			"UIA_elementSelected",
			processId=1,
			windowClassName="ComboLBox",
		)

	def test_elementSelectedForwardsValueChange(self) -> None:
		listItem = object.__new__(_ComboLBoxListItem)
		comboBoxInfo = user32.COMBOBOXINFO(hwndList=listItem.windowHandle)
		with (
			patch.object(api, "getFocusObject", return_value=self.comboBox),
			patch.object(user32, "COMBOBOXINFO", return_value=comboBoxInfo),
			patch.object(user32, "GetComboBoxInfo", return_value=True) as getComboBoxInfo,
			patch.object(UIA, "event_UIA_elementSelected", autospec=True) as baseHandler,
		):
			listItem.event_UIA_elementSelected()
		baseHandler.assert_called_once_with(listItem)
		getComboBoxInfo.assert_called_once()
		self.assertEqual(self.comboBox.windowHandle, getComboBoxInfo.call_args.args[0])
		self.comboBox.event_valueChange.assert_called_once_with()

	def test_elementSelectedFromAnotherComboBoxDoesNotForwardValueChange(self) -> None:
		listItem = object.__new__(_ComboLBoxListItem)
		comboBoxInfo = user32.COMBOBOXINFO(hwndList=listItem.windowHandle + 1)
		with (
			patch.object(api, "getFocusObject", return_value=self.comboBox),
			patch.object(user32, "COMBOBOXINFO", return_value=comboBoxInfo),
			patch.object(user32, "GetComboBoxInfo", return_value=True),
			patch.object(UIA, "event_UIA_elementSelected", autospec=True),
		):
			listItem.event_UIA_elementSelected()
		self.comboBox.event_valueChange.assert_not_called()

	def test_elementSelectedWithUnrelatedFocusDoesNotForwardValueChange(self) -> None:
		listItem = object.__new__(_ComboLBoxListItem)
		focus = Mock(processID=1)
		with (
			patch.object(api, "getFocusObject", return_value=focus),
			patch.object(UIA, "event_UIA_elementSelected", autospec=True),
		):
			listItem.event_UIA_elementSelected()
		focus.event_valueChange.assert_not_called()


class TestRuneOverlayClasses(unittest.TestCase):
	def _makeRuneObject(
		self,
		*,
		controlType: int,
		role: controlTypes.Role,
		states: set[controlTypes.State] | None = None,
		textPattern: object | None = None,
		isWindowElement: bool = False,
	) -> UIA:
		obj = UIA.__new__(UIA)
		obj.UIAElement = Mock(
			cachedControlType=controlType,
			cachedClassName="",
			cachedFrameworkID="Rune",
		)
		obj.UIAAutomationId = ""
		obj.UIAFrameworkId = "Rune"
		obj.windowClassName = "RuneWindow"
		obj.UIAIsWindowElement = isWindowElement
		obj.UIATextPattern = textPattern
		obj.role = role
		obj.states = set() if states is None else states
		return obj

	def _makeRuneDocument(
		self,
		*,
		role: controlTypes.Role = controlTypes.Role.DOCUMENT,
		states: set[controlTypes.State],
	) -> rune.RuneUIADocument:
		doc = rune.RuneUIADocument.__new__(rune.RuneUIADocument)
		doc.role = role
		doc.states = states
		return doc

	def _findOverlays(self, obj: UIA) -> list[type]:
		clsList: list[type] = []
		parentEl = Mock(cachedAutomationId="")
		with (
			patch.object(UIA, "_getUIACacheablePropertyValue", return_value=False),
			patch.object(UIAHandler, "handler") as mockHandler,
			patch("NVDAObjects.window.Window.findOverlayClasses"),
		):
			mockHandler.baseTreeWalker.GetParentElementBuildCache.return_value = parentEl
			obj.findOverlayClasses(clsList)
		return clsList

	def test_documentWithTextPatternUsesRuneUIADocument(self) -> None:
		for states in ({controlTypes.State.READONLY}, set()):
			with self.subTest(states=states):
				textPattern = Mock(SupportedTextSelection=UIAHandler.UIA.SupportedTextSelection_None)
				obj = self._makeRuneObject(
					controlType=UIAHandler.UIA_DocumentControlTypeId,
					role=controlTypes.Role.DOCUMENT,
					states=states,
					textPattern=textPattern,
				)
				self.assertEqual(
					self._findOverlays(obj),
					[rune.RuneUIADocument, EditableTextWithAutoSelectDetection, UIA],
				)

	def test_documentWithoutTextPatternUsesRuneUIA(self) -> None:
		obj = self._makeRuneObject(
			controlType=UIAHandler.UIA_DocumentControlTypeId,
			role=controlTypes.Role.DOCUMENT,
			textPattern=None,
		)
		self.assertEqual(self._findOverlays(obj), [rune.RuneUIA, UIA])

	def test_listAndGenericChildUseRuneWebOverlays(self) -> None:
		listObj = self._makeRuneObject(
			controlType=UIAHandler.UIA_ListControlTypeId,
			role=controlTypes.Role.LIST,
		)
		self.assertEqual(self._findOverlays(listObj), [web.List, rune.RuneUIA, UIA])
		textObj = self._makeRuneObject(
			controlType=UIAHandler.UIA_TextControlTypeId,
			role=controlTypes.Role.STATICTEXT,
		)
		self.assertEqual(self._findOverlays(textObj), [rune.RuneUIA, UIA])

	def test_windowElementSkipsRuneWebOverlay(self) -> None:
		winObj = self._makeRuneObject(
			controlType=UIAHandler.UIA_WindowControlTypeId,
			role=controlTypes.Role.WINDOW,
			isWindowElement=True,
		)
		self.assertEqual(self._findOverlays(winObj), [UIA])

	def test_readOnlyDocumentUsesUIAWebTreeInterceptor(self) -> None:
		doc = self._makeRuneDocument(states={controlTypes.State.READONLY})
		self.assertTrue(doc.shouldCreateTreeInterceptor)
		self.assertIs(doc.treeInterceptorClass, web.UIAWebTreeInterceptor)

	def test_editableOrNonDocumentRejectsTreeInterceptor(self) -> None:
		cases = (
			(controlTypes.Role.DOCUMENT, set()),
			(controlTypes.Role.DOCUMENT, {controlTypes.State.EDITABLE}),
			(controlTypes.Role.PANE, {controlTypes.State.READONLY}),
		)
		for role, states in cases:
			with self.subTest(role=role, states=states):
				doc = self._makeRuneDocument(role=role, states=states)
				self.assertFalse(doc.shouldCreateTreeInterceptor)
				with self.assertRaises(NotImplementedError):
					_ = doc.treeInterceptorClass

	def test_runeTextInfoStripsHeadingLevel(self) -> None:
		cases = (
			({"heading-level": 2, "bold": True}, {"bold": True}),
			({"bold": True}, {"bold": True}),
		)
		for rawField, expectedField in cases:
			with self.subTest(rawField=rawField):
				info = object.__new__(rune.RuneUIATextInfo)
				fmt = textInfos.FieldCommand("formatChange", textInfos.FormatField(rawField))
				with patch.object(web.UIAWebTextInfo, "_getFormatFieldAtRange", return_value=fmt):
					result = info._getFormatFieldAtRange(Mock(), {})
				self.assertIs(result, fmt)
				self.assertEqual(fmt.field, expectedField)
