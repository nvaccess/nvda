# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2022-2026 NV Access Limited
# This file is covered by the GNU General Public License.
# See the file COPYING for more details.

import extensionPoints

post_secureDesktopStateChange = extensionPoints.Action()
"""
Used to indicate that the user has switched to/from the secure desktop.
This is triggered when Windows notification EVENT_SYSTEM_DESKTOPSWITCH
notifies that the desktop has changed.

This occurs when NVDA is running on a user profile, then enters a secure screen,
such as the sign-in screen or UAC dialog.
If NVDA is installed and allowed to run on these screens, a new instance of NVDA will start.
A user instance of NVDA cannot read the contents of the secure screen,
so NVDA should enter sleep mode while it is active.

Usage:
```
def onSecureDesktopChange(isSecureDesktop: bool):
	'''
	@param isSecureDesktop: True if the new desktop is the secure desktop.
	'''
	pass

post_secureDesktopStateChange.register(onSecureDesktopChange)
# Later, when no longer needed:
post_secureDesktopStateChange.unregister(onSecureDesktopChange)
```
"""

_userSessionOnSecureDesktop = False
"""
True while this NVDA instance is the user-session instance and the secure desktop is active.
The user-session instance must stay silent then, because sleep mode only drops events for
objects that themselves have sleep mode. Notifications from the user session do not.
"""


def isUserSessionOnSecureDesktop() -> bool:
	"""Return True if the user-session NVDA instance should stay silent on the secure desktop."""
	return _userSessionOnSecureDesktop


def setUserSessionOnSecureDesktop(active: bool) -> None:
	"""Record whether the user-session instance is currently behind the secure desktop."""
	global _userSessionOnSecureDesktop
	_userSessionOnSecureDesktop = active


def _handleSecureDesktopChange():
	import api  # noqa: I001
	import keyboardHandler
	from NVDAObjects import NVDAObject
	from speech.priorities import SpeechPriority
	from speech.speech import cancelSpeech
	import ui

	# We don't receive key up events for any keys down before switching to a secure desktop,
	# so clear our recorded modifiers.
	keyboardHandler.currentModifiers.clear()

	# Before entering sleep mode,
	# cancel speech so that speech does not overlap with the new instance of NVDA
	# started on the secure desktop.
	cancelSpeech()

	# Translators: Message to indicate User Account Control (UAC) or other secure desktop screen is active.
	ui.message(_("Secure Desktop"), speechPriority=SpeechPriority.NOW)

	class _SecureDesktopNVDAObject(NVDAObject):
		"""
		An NVDAObject must be focused to enable sleep mode while the secure desktop is active.
		For security purposes, it is ideal we use a fake NVDAObject, that is not tied to any real window.
		"""

		# Must be implemented to instantiate.
		processID = None

		# NVDA should sleep while the secure desktop is active.
		# If the desktop changes again, a new object will be focused,
		# ending sleep mode.
		sleepMode = NVDAObject.SLEEP_FULL

	secureDesktopObject = _SecureDesktopNVDAObject()
	api.setFocusObject(secureDesktopObject)
	# The secure-screen instance itself must keep speaking.
	# Only the user-session instance is silenced while the secure desktop is showing.
	from utils.security import isRunningOnSecureDesktop

	if not isRunningOnSecureDesktop():
		setUserSessionOnSecureDesktop(True)
	post_secureDesktopStateChange.notify(isSecureDesktop=True)
