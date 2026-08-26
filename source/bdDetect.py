# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2013-2026 NV Access Limited, Babbage B.V., Leonard de Ruijter, Christian Comaschi, Dot Incorporated, Bram Duvigneau
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Support for braille display detection.
This allows devices to be automatically detected and used when they become available,
as well as providing utilities to query for possible devices for a particular driver.
To support detection for a driver, devices need to be associated
using the C{add*} functions.
Drivers distributed with NVDA do this at the bottom of this module.
For drivers in add-ons, this must be done in a global plugin.
"""

from dataclasses import dataclass, field  # noqa: I001
from functools import partial
import itertools
import threading
from concurrent.futures import ThreadPoolExecutor, Future
from enum import StrEnum
from typing import (
	Any,
	NamedTuple,
)
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterable, Iterator
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError
import hwIo
import hwIo.ble
import hwPortUtils
import NVDAState
import braille
import braille.display
import braille.display.driver
import winUser
import config
import appModuleHandler
from baseObject import AutoPropertyObject
import re
from winAPI import messageWindow
import extensionPoints
from logHandler import log
from collections import defaultdict


HID_USAGE_PAGE_BRAILLE = 0x41

DBT_DEVNODES_CHANGED = 7

USB_ID_REGEX = re.compile(r"^VID_[0-9A-F]{4}&PID_[0-9A-F]{4}$", re.UNICODE)


class ProtocolType(StrEnum):
	HID = "hid"
	"""HID devices"""
	SERIAL = "serial"
	"""Serial devices (COM ports)"""
	BLE = "ble"
	"""Bluetooth Low Energy devices using BLE commands and notifications"""
	CUSTOM = "custom"
	"""Devices with a manufacturer specific protocol"""


class CommunicationType(StrEnum):
	BLUETOOTH = "bluetooth"
	"""Bluetooth devices"""
	USB = "usb"
	"""USB devices"""
	BLE = "ble"
	"""Bluetooth Low Energy devices"""


class _DeviceTypeMeta(type):
	# Mapping old attributes to the new enums
	_mapping = {  # noqa: RUF012
		"HID": ProtocolType.HID,
		"SERIAL": ProtocolType.SERIAL,
		"CUSTOM": ProtocolType.CUSTOM,
		"BLUETOOTH": CommunicationType.BLUETOOTH,
	}

	def __getattr__(cls, name: str) -> ProtocolType | CommunicationType:
		repl = cls._mapping.get(name)
		if repl is not None and NVDAState._allowDeprecatedAPI():
			log.warning(
				f"{cls.__name__}.{name} is deprecated. Use {repl.__class__.__name__}.{repl} instead.",
			)
			return repl
		raise AttributeError(f"'{cls.__name__}' object has no attribute '{name}'")


class DeviceType(metaclass=_DeviceTypeMeta):
	"""This class is kept for backwards compatibility.
	Former members were split into the L{ProtocolType} and L{CommunicationType} enums."""


def __getattr__(attrName: str) -> Any:
	"""Module level `__getattr__` used to preserve backward compatibility."""
	if attrName == "DETECT_USB" and NVDAState._allowDeprecatedAPI():
		log.warning(f"{attrName} is deprecated.")
		return 1
	if attrName == "DETECT_BLUETOOTH" and NVDAState._allowDeprecatedAPI():
		log.warning(f"{attrName} is deprecated.")
		return 2
	_deprecatedConstantsMap = {
		"KEY_HID": ProtocolType.HID,
		"KEY_SERIAL": ProtocolType.SERIAL,
		"KEY_BLUETOOTH": CommunicationType.BLUETOOTH,
		"KEY_CUSTOM": ProtocolType.CUSTOM,
	}
	if attrName in _deprecatedConstantsMap and NVDAState._allowDeprecatedAPI():
		replacementSymbol = _deprecatedConstantsMap[attrName]
		log.warning(
			f"{attrName} is deprecated. "
			f"Use bdDetect.{replacementSymbol.__class__.__name__}.{replacementSymbol.value} instead. ",
		)
		return replacementSymbol.value
	raise AttributeError(f"module {__name__!r} has no attribute {attrName!r}")


class DeviceMatch(NamedTuple):
	"""Represents a detected device."""

	type: ProtocolType
	"""The protocol type of the device."""
	id: str
	"""The identifier of the device."""
	port: str
	"""The port that can be used by a driver to communicate with a device."""
	deviceInfo: dict[str, str]
	"""All known information about a device."""


type MatchFuncT = Callable[[DeviceMatch], bool]


@dataclass(frozen=True)
class _UsbDeviceRegistryEntry:
	"""An internal class that contains information specific to an USB device registration."""

	id: str
	"""The identifier of the device."""
	type: ProtocolType
	"""The protocol type of the device."""
	useAsFallback: bool = field(default=False, compare=False)
	"""
	determine how a device is associated with a driver.
	If False (default), the device is immediately available for use with the driver.
	If True, the device is added to a fallback list and is used only if the primary driver cannot use
	initial devices, serving as a backup option in case of compatibility issues.
	This provides flexibility and robustness in managing driver-device connections.
	"""
	matchFunc: MatchFuncT | None = field(default=None, compare=False)
	"""
	An optional function which determines whether a given device matches.
	It takes a L{DeviceMatch} as its only argument
	and returns a C{bool} indicating whether it matched."""

	def matches(self, deviceMatch: DeviceMatch) -> bool:
		"""Returns whether this registry entry matches a specific device."""
		if deviceMatch.type != self.type or deviceMatch.id != self.id:
			return False
		if self.matchFunc is None:
			return True
		return self.matchFunc(deviceMatch)


DriverDictT = defaultdict[CommunicationType, set[_UsbDeviceRegistryEntry] | MatchFuncT]
_driverDevices = OrderedDict[str, DriverDictT]()
type DriverAndDeviceMatch = tuple[str, DeviceMatch]

scanForDevices = extensionPoints.Chain[DriverAndDeviceMatch]()
"""
A Chain that can be iterated to scan for devices.
Registered handlers should yield a tuple containing a driver name as str and DeviceMatch
Handlers are called with these keyword arguments:

:param usb: Whether the handler is expected to yield USB devices.
:type usb: bool
:param bluetooth: Whether the handler is expected to yield Bluetooth devices.
:type bluetooth: bool
:param ble: Whether the handler is expected to yield BLE devices.
:type ble: bool
:param limitToDevices: Drivers to which detection should be limited.
	``None`` if no driver filtering should occur.
:type limitToDevices: list[str] | None
"""


def _isDebug() -> bool:
	return config.conf["debugLog"]["bdDetect"]


def _stopBleScanner() -> None:
	"""Stop the shared BLE scanner if BLE is initialized and a scan is running.

	The scanner is created by ``hwIo.ble.initialize()`` at startup and is ``None``
	in contexts where BLE is unavailable (e.g. unit tests), in which case there is
	nothing to stop.
	"""
	scanner = hwIo.ble.scanner
	if scanner is not None and scanner.isScanning:
		if _isDebug():
			log.debug("Stopping BLE scanner")
		try:
			scanner.stop()
		except (BleakError, OSError):
			# Detection has to carry on regardless of what the Bluetooth stack is doing.
			log.debugWarning("Failed to stop BLE scanner", exc_info=True)


def _getBleMatchers(limitToDevices: list[str] | None = None) -> list[tuple[str, MatchFuncT]]:
	"""Get the BLE match functions of the drivers in scope.

	Resolving these once keeps the work out of the loop over discovered devices,
	which would otherwise repeat it for every device.

	:param limitToDevices: Drivers to which detection should be limited.
		``None`` if no driver filtering should occur.
	:return: Pairs of driver name and the function deciding whether a device is theirs.
	"""
	matchers: list[tuple[str, MatchFuncT]] = []
	for driver, devs in _driverDevices.items():
		if limitToDevices and driver not in limitToDevices:
			continue
		# The driver dict is a defaultdict, so subscripting would add an empty entry
		# for every driver without BLE support.
		matchFunc = devs.get(CommunicationType.BLE)
		if callable(matchFunc):
			matchers.append((driver, matchFunc))
	return matchers


def _hasBleDrivers(limitToDevices: list[str] | None = None) -> bool:
	"""Determine whether any driver in scope has registered BLE devices.

	:param limitToDevices: Drivers to which detection should be limited.
		``None`` if no driver filtering should occur.
	:return: ``True`` if at least one driver in scope can match BLE devices.
	"""
	return bool(_getBleMatchers(limitToDevices))


def _bleDeviceToMatch(device: BLEDevice) -> DeviceMatch:
	"""Convert a discovered BLE device into a :class:`DeviceMatch`.

	The ``id`` is the display name used in the UI (the device name if available,
	otherwise its address), while ``port`` is the address, which uniquely
	identifies the device and is used to connect to it.

	:param device: The BLE device to convert.
	:return: The device match describing the given device.
	"""
	return DeviceMatch(
		type=ProtocolType.BLE,
		id=device.name or device.address,
		port=device.address,
		deviceInfo={
			"name": device.name or "",
			"address": device.address,
			"provider": CommunicationType.BLE,
		},
	)


def getDriversForConnectedUsbDevices(
	limitToDevices: list[str] | None = None,
) -> Iterator[DriverAndDeviceMatch]:
	"""Get any matching drivers for connected USB devices.
	Looks for (and yields) custom drivers first, then considers if the device is may be compatible with the
	Standard HID Braille spec.
	:param limitToDevices: Drivers to which detection should be limited.
		``None`` if no driver filtering should occur.
	:return: Generator of pairs of drivers and device information.
	"""
	if limitToDevices and _isDebug():
		log.debug("Limiting connected USB device detection to drivers: %r", limitToDevices)
	usbCustomDeviceMatches = (
		DeviceMatch(ProtocolType.CUSTOM, port["usbID"], port["devicePath"], port)
		for port in deviceInfoFetcher.usbDevices
	)
	usbComDeviceMatches = (
		DeviceMatch(ProtocolType.SERIAL, port["usbID"], port["port"], port)
		for port in deviceInfoFetcher.usbComPorts
	)
	# Tee is used to ensure that the DeviceMatches aren't created multiple times.
	# The processing of these HID device matches, looking for a custom driver, means that all
	# HID device matches are created, and by teeing the output the matches don't need to be created again.
	# The corollary is that clients of this method don't have to process all devices (and create all
	# device matches), if one is found early the iteration can stop.
	usbHidDeviceMatches, usbHidDeviceMatchesForCustom = itertools.tee(
		DeviceMatch(ProtocolType.HID, port["usbID"], port["devicePath"], port)
		for port in deviceInfoFetcher.hidDevices
		if port["provider"] == CommunicationType.USB
	)

	fallbackDriversAndMatches: list[DriverAndDeviceMatch] = []
	for match in itertools.chain(usbCustomDeviceMatches, usbHidDeviceMatchesForCustom, usbComDeviceMatches):
		for driver, devs in _driverDevices.items():
			if limitToDevices and driver not in limitToDevices:
				if _isDebug():
					log.debug("Skipping excluded driver %r for USB device match: %r", driver, match)
				continue
			usbDefinitions = devs[CommunicationType.USB]
			for definition in usbDefinitions:
				if definition.matches(match):
					if definition.useAsFallback:
						if _isDebug():
							log.debug("Using USB device match %r as fallback for driver %r", match, driver)
						fallbackDriversAndMatches.append((driver, match))
					else:
						yield (driver, match)

	hidName = _getStandardHidDriverName()
	if limitToDevices and hidName not in limitToDevices:
		return
	for match in usbHidDeviceMatches:
		# Check for the Braille HID protocol after any other device matching.
		# This ensures that a vendor specific driver is preferred over the braille HID protocol.
		# This preference may change in the future.
		if _isHIDBrailleMatch(match):
			yield (hidName, match)

	for driver, match in fallbackDriversAndMatches:
		yield (driver, match)


def _getStandardHidDriverName() -> str:
	"""Return the name of the standard HID Braille device driver"""
	import brailleDisplayDrivers.hidBrailleStandard

	return brailleDisplayDrivers.hidBrailleStandard.HidBrailleDriver.name


def _isHIDUsagePageMatch(match: DeviceMatch, usagePage: int) -> bool:
	return match.type == ProtocolType.HID and match.deviceInfo.get("HIDUsagePage") == usagePage


def _isHIDBrailleMatch(match: DeviceMatch) -> bool:
	return _isHIDUsagePageMatch(match, HID_USAGE_PAGE_BRAILLE)


def HIDUsagePageMatchFuncFactory(usagePage: int) -> MatchFuncT:
	"""
	Creates a match function that checks if a given HID usage page matches the specified usage page.
	:param usagePage: The HID usage page to match against.
	:returns: A partial function that takes an HID usage page and returns True if it matches the specified usage page, False otherwise.
	"""
	return partial(_isHIDUsagePageMatch, usagePage=usagePage)


def getDriversForPossibleBluetoothDevices(
	limitToDevices: list[str] | None = None,
) -> Iterator[DriverAndDeviceMatch]:
	"""Get any matching drivers for possible Bluetooth devices.
	Looks for (and yields) custom drivers first, then considers if the device is may be compatible with the
	Standard HID Braille spec.
	:param limitToDevices: Drivers to which detection should be limited.
		``None`` if no driver filtering should occur.
	:return: Generator of pairs of drivers and port information.
	"""
	if limitToDevices and _isDebug():
		log.debug("Limiting possible Bluetooth device detection to drivers: %r", limitToDevices)
	btSerialMatchesForCustom = (
		DeviceMatch(ProtocolType.SERIAL, port["bluetoothName"], port["port"], port)
		for port in deviceInfoFetcher.comPorts
		if "bluetoothName" in port
	)
	# Tee is used to ensure that the DeviceMatches aren't created multiple times.
	# The processing of these HID device matches, looking for a custom driver, means that all
	# HID device matches are created, and by teeing the output the matches don't need to be created again.
	# The corollary is that clients of this method don't have to process all devices (and create all
	# device matches), if one is found early the iteration can stop.
	btHidDevMatchesForHid, btHidDevMatchesForCustom = itertools.tee(
		DeviceMatch(ProtocolType.HID, port["hardwareID"], port["devicePath"], port)
		for port in deviceInfoFetcher.hidDevices
		if port["provider"] == CommunicationType.BLUETOOTH
	)
	for match in itertools.chain(btSerialMatchesForCustom, btHidDevMatchesForCustom):
		for driver, devs in _driverDevices.items():
			if limitToDevices and driver not in limitToDevices:
				continue
			matchFunc = devs[CommunicationType.BLUETOOTH]
			if not callable(matchFunc):
				if _isDebug():
					log.debugWarning(
						"Skipping non-callable matchFunc %r for Bluetooth device match: %r",
						matchFunc,
						match,
					)
				continue
			if matchFunc(match):
				yield (driver, match)

	hidName = _getStandardHidDriverName()
	if limitToDevices and hidName not in limitToDevices:
		return
	for match in btHidDevMatchesForHid:
		# Check for the Braille HID protocol after any other device matching.
		# This ensures that a vendor specific driver is preferred over the braille HID protocol.
		# This preference may change in the future.
		if _isHIDBrailleMatch(match):
			yield (hidName, match)


type btDevsCacheT = list[DriverAndDeviceMatch] | None  # noqa: PYI042


class _DeviceInfoFetcher(AutoPropertyObject):
	"""Utility class that caches fetched info for available devices for the duration of one core pump cycle."""

	cachePropertiesByDefault = True

	def __init__(self):
		self._btDevsLock = threading.Lock()
		self._btDevsCache: btDevsCacheT = None

	#: Type info for auto property: _get_btDevsCache
	btDevsCache: btDevsCacheT

	def _get_btDevsCache(self) -> btDevsCacheT:
		with self._btDevsLock:
			if _isDebug():
				log.debug("Fetching Bluetooth device cache")
			return self._btDevsCache.copy() if self._btDevsCache else None

	def _set_btDevsCache(
		self,
		cache: btDevsCacheT,
	):
		with self._btDevsLock:
			if _isDebug():
				log.debug("Setting Bluetooth device cache")
			self._btDevsCache = cache.copy() if cache else None

	#: Type info for auto property: _get_comPorts
	comPorts: list[dict[str, str]]

	def _get_comPorts(self) -> list[dict[str, str]]:
		return list(hwPortUtils.listComPorts(onlyAvailable=True))

	#: Type info for auto property: _get_usbDevices
	usbDevices: list[dict]

	def _get_usbDevices(self) -> list[dict]:
		return list(hwPortUtils.listUsbDevices(onlyAvailable=True))

	#: Type info for auto property: _get_usbComPorts
	usbComPorts: list[dict[str, str]]

	def _get_usbComPorts(self) -> list[dict[str, str]]:
		comPorts = []
		for port in self.comPorts:
			if (usbId := port.get("usbID")) is None:
				continue
			if (
				usbDict := next(
					(d for d in self.usbDevices if d.get("usbID") == usbId),
					None,
				)
			) is not None:
				comPorts.append(port | usbDict)
		return comPorts

	#: Type info for auto property: _get_hidDevices
	hidDevices: list[dict]

	def _get_hidDevices(self) -> list[dict]:
		return list(hwPortUtils.listHidDevices(onlyAvailable=True))


deviceInfoFetcher: _DeviceInfoFetcher | None = None


class _Detector:
	"""Detector class used to automatically detect braille displays.
	This should only be used by the L{braille} module.
	"""

	def __init__(self):
		"""Constructor.
		After construction, a scan should be queued with L{queueBgScan}.
		"""
		self._executor = ThreadPoolExecutor(1)
		self._queuedFuture: Future | None = None
		messageWindow.pre_handleWindowMessage.register(self.handleWindowMessage)
		appModuleHandler.post_appSwitch.register(self.pollBluetoothDevices)
		self._stopEvent = threading.Event()
		self._detectUsb = True
		self._detectBluetooth = True
		self._detectBle = True
		self._limitToDevices: list[str] | None = None
		# Unit tests reach detection without initialising hwIo, leaving no scanner.
		if hwIo.ble.scanner is not None:
			hwIo.ble.scanner.deviceDiscovered.register(self._onBleDeviceDiscovered)

	def _queueBgScan(
		self,
		usb: bool = False,
		bluetooth: bool = False,
		ble: bool = False,
		limitToDevices: list[str] | None = None,
		preferredDevice: DriverAndDeviceMatch | None = None,
	):
		"""Queues a scan for devices.
		If a scan is already in progress, a new scan will be queued after the current scan.
		To explicitely cancel a scan in progress, use L{rescan}.
		:param usb: Whether USB devices should be detected for this and subsequent scans.
		:param bluetooth: Whether Bluetooth devices should be detected for this and subsequent scans.
		:param ble: Whether BLE devices should be detected for this and subsequent scans.
		:param limitToDevices: Drivers to which detection should be limited for this and subsequent scans.
			``None`` if default driver filtering according to config should occur.
		:param preferredDevice: An optional preferred device to use for detection before scanning.
			``None`` if no preferred device should be used.
		"""
		if _isDebug():
			log.debug(
				"Queuing background scan: usb=%r, bluetooth=%r, ble=%r, limitToDevices=%r, preferredDevice=%r",
				usb,
				bluetooth,
				ble,
				limitToDevices,
				preferredDevice,
			)

		self._detectUsb = usb
		self._detectBluetooth = bluetooth
		self._detectBle = ble
		if limitToDevices is None and config.conf["braille"]["auto"]["excludedDisplays"]:
			limitToDevices = list(getBrailleDisplayDriversEnabledForDetection())
			if limitToDevices and _isDebug():
				log.debug(
					"Limiting device detection to drivers enabled for auto detection: %r",
					limitToDevices,
				)
		self._limitToDevices = limitToDevices

		if self._queuedFuture:
			# This will cancel a queued scan (i.e. not the currently running scan, if any)
			# If this future belongs to a scan that is currently running or finished, this does nothing.
			if _isDebug():
				log.debug("Cancelling queued future for next background scan")
			self._queuedFuture.cancel()
		self._queuedFuture = self._executor.submit(
			self._bgScan,
			usb,
			bluetooth,
			ble,
			limitToDevices,
			preferredDevice,
		)

	def _stopBgScan(self):
		"""Stops the current scan as soon as possible and prevents a queued scan to start."""
		if _isDebug():
			log.debug("Stopping background scan")
		self._stopEvent.set()
		if self._queuedFuture:
			# This will cancel a queued scan (i.e. not the currently running scan, if any)
			# If this future belongs to a scan that is currently running or finished, this does nothing.
			if _isDebug():
				log.debug("Cancelling queued future for next background scan")
			self._queuedFuture.cancel()
		_stopBleScanner()

	@staticmethod
	def _bgScanUsb(
		usb: bool = True,
		limitToDevices: list[str] | None = None,
	):
		"""Handler for L{scanForDevices} that yields USB devices.
		See the L{scanForDevices} documentation for information about the parameters.
		"""
		if not usb:
			return
		yield from getDriversForConnectedUsbDevices(limitToDevices)

	@staticmethod
	def _bgScanBluetooth(
		bluetooth: bool = True,
		limitToDevices: list[str] | None = None,
	):
		"""Handler for L{scanForDevices} that yields Bluetooth devices and keeps an internal cache of devices.
		See the L{scanForDevices} documentation for information about the parameters.
		"""
		if not bluetooth:
			return
		btDevs: Iterable[DriverAndDeviceMatch] | None = deviceInfoFetcher.btDevsCache
		if btDevs is None:
			btDevs = getDriversForPossibleBluetoothDevices(limitToDevices)
			# Cache Bluetooth devices for next time.
			btDevsCache = []
		else:
			btDevsCache = btDevs
		for driver, match in btDevs:
			if btDevsCache is not btDevs:
				btDevsCache.append((driver, match))
			yield (driver, match)
		if btDevsCache is not btDevs:
			deviceInfoFetcher.btDevsCache = btDevsCache

	@staticmethod
	def _bgScanBle(
		ble: bool = True,
		limitToDevices: list[str] | None = None,
	):
		"""Handler for :data:`scanForDevices` that yields BLE devices.
		See the :data:`scanForDevices` documentation for information about the parameters.
		"""
		if not ble:
			return
		yield from getDriversForBleDevices(limitToDevices)

	def _bgScan(
		self,
		usb: bool,
		bluetooth: bool,
		ble: bool,
		limitToDevices: list[str] | None,
		preferredDevice: DriverAndDeviceMatch | None,
	):
		"""Performs the actual background scan.
		this function should be run on a background thread.
		:param usb: Whether USB devices should be detected for this particular scan.
		:param bluetooth: Whether Bluetooth devices should be detected for this particular scan.
		:param ble: Whether BLE devices should be detected for this particular scan.
		:param limitToDevices: Drivers to which detection should be limited for this scan.
			``None`` if no driver filtering should occur.
		:param preferredDevice: An optional preferred device to use for detection before scanning.
			``None`` if no preferred device should be used.
		"""
		if _isDebug():
			log.debug(
				"Starting background scan: usb=%r, bluetooth=%r, ble=%r, limitToDevices=%r, preferredDevice=%r",
				usb,
				bluetooth,
				ble,
				limitToDevices,
				preferredDevice,
			)
		# Clear the stop event before a scan is started.
		# Since a scan can take some time to complete, another thread can set the stop event to cancel it.
		self._stopEvent.clear()

		# Scanning occupies the Bluetooth radio continuously,
		# so only do so when a driver in scope can actually match a BLE device.
		if (
			ble
			and _hasBleDrivers(limitToDevices)
			and hwIo.ble.scanner is not None
			and not hwIo.ble.scanner.isScanning
		):
			if _isDebug():
				log.debug("Starting BLE scanner for background scan")
			try:
				hwIo.ble.scanner.start()
			except (BleakError, OSError):
				# Bleak refuses to scan without a usable adapter. Only BLE is lost here,
				# so the USB and Bluetooth parts of this scan must still run.
				log.debugWarning("Could not start BLE scanner", exc_info=True)
			# A scanner that was just started has no results yet, so the BLE part of the
			# scan below finds nothing. Devices that advertise afterwards reach us through
			# the scanner's deviceDiscovered action, which queues a scan for them.
		if preferredDevice:
			if _isDebug():
				log.debug("Trying preferred device first: %r", preferredDevice)
			if braille.handler.setDisplayByName(preferredDevice[0], detected=preferredDevice[1]):
				if _isDebug():
					log.debug("Switched to preferred device: %r", preferredDevice[0])
				# Connected, so the scanner is no longer needed.
				_stopBleScanner()
				return
			elif _isDebug():
				log.debug("Failed to switch to preferred device, continuing scan: %r", preferredDevice)

		if self._stopEvent.is_set():
			return

		iterator = scanForDevices.iter(
			usb=usb,
			bluetooth=bluetooth,
			ble=ble,
			limitToDevices=limitToDevices,
		)
		for driver, match in iterator:
			if self._stopEvent.is_set():
				return
			if _isDebug():
				log.debug("Processing driver %r, match %r", driver, match)
			if braille.handler.setDisplayByName(driver, detected=match):
				if _isDebug():
					log.debug("Switched to driver %r, match %r", driver, match)
				# Connected, so the scanner is no longer needed.
				_stopBleScanner()
				return
			elif _isDebug():
				log.debug("Failed to switch to driver %r, match %r. Continuing", driver, match)
			if self._stopEvent.is_set():
				return

	def rescan(
		self,
		usb: bool = True,
		bluetooth: bool = True,
		ble: bool = True,
		limitToDevices: list[str] | None = None,
		preferredDevice: DriverAndDeviceMatch | None = None,
	):
		"""Stop a current scan when in progress, and start scanning from scratch.
		:param usb: Whether USB devices should be detected for this and subsequent scans.
		:param bluetooth: Whether Bluetooth devices should be detected for this and subsequent scans.
		:param ble: Whether BLE devices should be detected for this and subsequent scans.
		:param limitToDevices: Drivers to which detection should be limited for this and subsequent scans.
			``None`` if default driver filtering according to config should occur.
		:param preferredDevice: An optional preferred device to use for detection before scanning.
			``None`` if no preferred device should be used.
		"""
		self._stopBgScan()
		# Clear the cache of bluetooth devices so new devices can be picked up.
		deviceInfoFetcher.btDevsCache = None
		self._queueBgScan(
			usb=usb,
			bluetooth=bluetooth,
			ble=ble,
			limitToDevices=limitToDevices,
			preferredDevice=preferredDevice,
		)

	def handleWindowMessage(self, msg=None, wParam=None):
		if msg == winUser.WM_DEVICECHANGE and wParam == DBT_DEVNODES_CHANGED:
			self.rescan(
				bluetooth=self._detectBluetooth,
				ble=self._detectBle,
				limitToDevices=self._limitToDevices,
			)

	def pollBluetoothDevices(self):
		"""Poll bluetooth devices that might be in range.
		This does not cancel the current scan."""
		if not self._detectBluetooth:
			# Do not poll bluetooth devices at all when bluetooth is disabled.
			return
		if not deviceInfoFetcher.btDevsCache:
			return
		self._queueBgScan(
			bluetooth=self._detectBluetooth,
			ble=self._detectBle,
			limitToDevices=self._limitToDevices,
		)

	def _getBleDeviceMatch(self, device: BLEDevice) -> DriverAndDeviceMatch | None:
		"""Check if BLE device matches any registered driver.

		:param device: The BLE device to check
		:return: Tuple of (driver_name, DeviceMatch) if match found, None otherwise
		"""
		match = _bleDeviceToMatch(device)

		driversToCheck = (
			((driver, devs) for driver, devs in _driverDevices.items() if driver in self._limitToDevices)
			if self._limitToDevices
			else _driverDevices.items()
		)

		for driver, devs in driversToCheck:
			matchFunc = devs.get(CommunicationType.BLE)
			if callable(matchFunc) and matchFunc(match):
				return (driver, match)

		return None

	def _onBleDeviceDiscovered(
		self,
		device: BLEDevice,
		advertisementData: AdvertisementData,
		isNew: bool,
	) -> None:
		"""Handler for real-time BLE device discoveries.

		Immediately attempts to connect when a new BLE device matching
		a registered driver is discovered, providing much faster connection
		than waiting for periodic app-switch polling.

		Bleak reports advertisements on the asyncio event loop thread, so this runs
		there rather than on the main thread. Every BLE operation shares that thread,
		which is why the work is handed to the detector's executor rather than done
		here.

		:param device: The BLE device that was discovered
		:param advertisementData: Advertisement data from the device
		:param isNew: True if this is the first time seeing this device
		"""
		if not isNew:
			return

		if not self._detectBle:
			return

		match = self._getBleDeviceMatch(device)
		if not match:
			return

		driver, deviceMatch = match
		if _isDebug():
			log.debug(
				f"New BLE device {device.name or device.address} matches driver {driver}, "
				f"queueing connection attempt",
			)

		# _queueBgScan stores its arguments as the state for subsequent scans,
		# so omitting these would permanently disable USB and Bluetooth detection.
		self._queueBgScan(
			usb=self._detectUsb,
			bluetooth=self._detectBluetooth,
			ble=self._detectBle,
			limitToDevices=self._limitToDevices,
			preferredDevice=(driver, deviceMatch),
		)

	def terminate(self):
		appModuleHandler.post_appSwitch.unregister(self.pollBluetoothDevices)
		messageWindow.pre_handleWindowMessage.unregister(self.handleWindowMessage)
		if hwIo.ble.scanner is not None:
			hwIo.ble.scanner.deviceDiscovered.unregister(self._onBleDeviceDiscovered)
		self._stopBgScan()
		# Clear the cache of bluetooth devices so new devices can be picked up with a new instance.
		deviceInfoFetcher.btDevsCache = None
		self._executor.shutdown(wait=False)


def getConnectedUsbDevicesForDriver(driver: str) -> Iterator[DeviceMatch]:
	"""Get any connected USB devices associated with a particular driver.
	@param driver: The name of the driver.
	@return: Device information for each device.
	@raise LookupError: If there is no detection data for this driver.
	"""
	usbDevs = itertools.chain(
		(
			DeviceMatch(ProtocolType.CUSTOM, port["usbID"], port["devicePath"], port)
			for port in deviceInfoFetcher.usbDevices
		),
		(
			DeviceMatch(ProtocolType.HID, port["usbID"], port["devicePath"], port)
			for port in deviceInfoFetcher.hidDevices
			if port["provider"] == CommunicationType.USB
		),
		(
			DeviceMatch(ProtocolType.SERIAL, port["usbID"], port["port"], port)
			for port in deviceInfoFetcher.usbComPorts
		),
	)

	fallbackMatches: list[DeviceMatch] = []

	for match in usbDevs:
		if driver == _getStandardHidDriverName():
			if _isHIDBrailleMatch(match):
				yield match
		else:
			usbDefinitions = _driverDevices[driver][CommunicationType.USB]
			for definition in usbDefinitions:
				if definition.matches(match):
					if definition.useAsFallback:
						fallbackMatches.append(match)
					else:
						yield match

	for match in fallbackMatches:
		yield match


def getDriversForBleDevices(
	limitToDevices: list[str] | None = None,
) -> Iterator[DriverAndDeviceMatch]:
	"""Get any matching drivers for BLE devices.
	:param limitToDevices: Drivers to which detection should be limited.
		``None`` if no driver filtering should occur.
	:return: Generator of pairs of drivers and device information.
	"""
	if limitToDevices and _isDebug():
		log.debug("Limiting BLE device detection to drivers: %r", limitToDevices)

	matchers = _getBleMatchers(limitToDevices)
	if not matchers:
		if _isDebug():
			log.debug("No drivers with BLE support registered, skipping BLE scan")
		return

	scanner = hwIo.ble.scanner
	if scanner is None:
		# BLE is not initialized outside a running NVDA, such as in unit tests.
		return
	if not scanner.isScanning:
		if _isDebug():
			log.debugWarning("BLE scanner not running, results may be incomplete")

	# Devices are the outer loop, as in the USB and Bluetooth equivalents above, so that
	# the device discovered first is offered first rather than whichever driver registered first.
	for device in scanner.results():
		match = _bleDeviceToMatch(device)
		for driver, matchFunc in matchers:
			if matchFunc(match):
				if _isDebug():
					log.debug("Found BLE device match: %r for driver %r", match, driver)
				yield (driver, match)


def getBleDevicesForDriver(driver: str) -> Iterator[DeviceMatch]:
	"""Get any BLE devices associated with a particular driver.
	:param driver: The name of the driver.
	:return: Generator of device information for matching BLE devices.
	"""
	for _driverName, match in getDriversForBleDevices(limitToDevices=[driver]):
		yield match


def getPossibleBluetoothDevicesForDriver(driver: str) -> Iterator[DeviceMatch]:
	"""Get any possible Bluetooth devices associated with a particular driver.
	@param driver: The name of the driver.
	@return: Port information for each port.
	@raise LookupError: If there is no detection data for this driver.
	"""
	if driver == _getStandardHidDriverName():
		matchFunc = _isHIDBrailleMatch
	else:
		matchFunc = _driverDevices[driver][CommunicationType.BLUETOOTH]
		if not callable(matchFunc):
			return
	btDevs = itertools.chain(
		(
			DeviceMatch(ProtocolType.SERIAL, port["bluetoothName"], port["port"], port)
			for port in deviceInfoFetcher.comPorts
			if "bluetoothName" in port
		),
		(
			DeviceMatch(ProtocolType.HID, port["hardwareID"], port["devicePath"], port)
			for port in deviceInfoFetcher.hidDevices
			if port["provider"] == CommunicationType.BLUETOOTH
		),
	)
	for match in btDevs:
		if matchFunc(match):
			yield match


def driverHasPossibleDevices(driver: str) -> bool:
	"""Determine whether there are any possible devices associated with a given driver.
	@param driver: The name of the driver.
	@return: C{True} if there are possible devices, C{False} otherwise.
	@raise LookupError: If there is no detection data for this driver.
	"""
	return bool(
		next(
			itertools.chain(
				getConnectedUsbDevicesForDriver(driver),
				getPossibleBluetoothDevicesForDriver(driver),
				getBleDevicesForDriver(driver),
			),
			None,
		),
	)


def driverSupportsAutoDetection(driver: str) -> bool:
	"""Returns whether the provided driver supports automatic detection of displays.
	@param driver: The name of the driver.
	@return: C{True} if de driver supports auto detection, C{False} otherwise.
	"""
	try:
		driverCls = braille.display._getDisplayDriver(driver)
	except ImportError:
		return False
	return driverCls.isThreadSafe and driverCls.supportsAutomaticDetection


def driverIsEnabledForAutoDetection(driver: str) -> bool:
	"""Returns whether the provided driver is enabled for automatic detection of displays.
	@param driver: The name of the driver.
	@return: C{True} if de driver is enabled for auto detection, C{False} otherwise.
	"""
	return driver in getBrailleDisplayDriversEnabledForDetection()


def getSupportedBrailleDisplayDrivers(
	onlyEnabled: bool = False,
) -> Generator[type["braille.display.driver.BrailleDisplayDriver"], Any, Any]:
	return braille.display.getDisplayDrivers(
		lambda d: (
			d.isThreadSafe
			and d.supportsAutomaticDetection
			and (not onlyEnabled or d.name not in config.conf["braille"]["auto"]["excludedDisplays"])
		),
	)


def getBrailleDisplayDriversEnabledForDetection() -> Generator[str, Any, Any]:
	return (d.name for d in getSupportedBrailleDisplayDrivers(onlyEnabled=True))


def initialize():
	"""Initializes bdDetect, such as detection data.
	Calls to addUsbDevice, addUsbDevices, and addBluetoothDevices.
	Specify the requirements for a detected device to be considered a
	match for a specific driver.
	"""
	global deviceInfoFetcher
	deviceInfoFetcher = _DeviceInfoFetcher()

	scanForDevices.register(_Detector._bgScanUsb)
	scanForDevices.register(_Detector._bgScanBluetooth)
	scanForDevices.register(_Detector._bgScanBle)

	# Add devices
	for display in getSupportedBrailleDisplayDrivers():
		display.registerAutomaticDetection(DriverRegistrar(display.name))
	# Hack, Caiku Albatross detection conflicts with other drivers
	# when it isn't the last driver in the detection logic.
	_driverDevices.move_to_end("albatross")


def terminate():
	global deviceInfoFetcher
	_driverDevices.clear()
	scanForDevices.unregister(_Detector._bgScanBle)
	scanForDevices.unregister(_Detector._bgScanBluetooth)
	scanForDevices.unregister(_Detector._bgScanUsb)
	_stopBleScanner()
	deviceInfoFetcher = None


class DriverRegistrar:
	"""An object to facilitate registration of drivers in the bdDetect system.
	It is instanciated for a specific driver and
	passed to L{braille.display.driver.BrailleDisplayDriver.registerAutomaticDetection}.
	"""

	_driver: str

	def __init__(self, driver: str):
		self._driver = driver

	def _getDriverDict(self) -> DriverDictT:
		try:
			return _driverDevices[self._driver]
		except KeyError:
			ret = _driverDevices[self._driver] = DriverDictT(set)
			return ret

	def addUsbDevice(
		self,
		type: ProtocolType,
		id: str,
		useAsFallback: bool = False,
		matchFunc: MatchFuncT | None = None,
	):
		"""Associate an USB device with the driver on this instance.
		:param type: The type of the driver.
		:param id: A USB ID in the form C{"VID_xxxx&PID_XXXX"}.
			Note that alphabetical characters in hexadecimal numbers should be uppercase.
		:param useAsFallback: A boolean flag to determine how this USB device is associated with the driver.
			If False (default), the device is added directly to the primary driver list for the specified type,
			meaning it is immediately available for use with the driver.
			If True, the device is used only if the primary driver cannot use
			the initial devices, serving as a backup option in case of compatibility issues.
			This provides flexibility and robustness in managing driver-device connections.
		@param matchFunc: An optional function which determines whether a given device matches.
			It takes a L{DeviceMatch} as its only argument
			and returns a C{bool} indicating whether it matched.
			It can be used to further constrain a device registration, such as for a specific HID usage page.
		:raise ValueError: When the provided ID is malformed.
		"""
		if not isinstance(id, str) or not USB_ID_REGEX.match(id):
			raise ValueError(
				f"Invalid ID provided for driver {self._driver!r}, type {type!r}: {id!r}",
			)
		devs = self._getDriverDict()
		driverUsb = devs[CommunicationType.USB]
		driverUsb.add(
			_UsbDeviceRegistryEntry(id=id, type=type, useAsFallback=useAsFallback, matchFunc=matchFunc),
		)

	def addUsbDevices(
		self,
		type: DeviceType,
		ids: set[str],
		useAsFallback: bool = False,
		matchFunc: MatchFuncT = None,
	):
		"""Associate USB devices with the driver on this instance.
		:param type: The type of the driver.
		:param ids: A set of USB IDs in the form C{"VID_xxxx&PID_XXXX"}.
			Note that alphabetical characters in hexadecimal numbers should be uppercase.
		:param useAsFallback: A boolean flag to determine how USB devices are associated with the driver.
			If False (default), the devices are added directly to the primary driver list for the specified type,
			meaning they are immediately available for use with the driver.
			If True, the devices are added to a fallback list and are used only if the primary driver cannot use
			the initial devices, serving as a backup option in case of compatibility issues.
			This provides flexibility and robustness in managing driver-device connections.
		@param matchFunc: An optional function which determines whether a given device matches.
			It takes a L{DeviceMatch} as its only argument
			and returns a C{bool} indicating whether it matched.
			It can be used to further constrain device registrations, such as for a specific HID usage page.
		:raise ValueError: When one of the provided IDs is malformed.
		"""
		malformedIds = [id for id in ids if not isinstance(id, str) or not USB_ID_REGEX.match(id)]
		if malformedIds:
			raise ValueError(
				f"Invalid IDs provided for driver {self._driver!r}, type {type!r}: {', '.join(malformedIds)}",
			)
		devs = self._getDriverDict()
		driverUsb = devs[CommunicationType.USB]
		driverUsb.update(
			_UsbDeviceRegistryEntry(id=id, type=type, useAsFallback=useAsFallback, matchFunc=matchFunc)
			for id in ids
		)

	def addBluetoothDevices(self, matchFunc: MatchFuncT):
		"""Associate Bluetooth HID or COM ports with the driver on this instance.
		@param matchFunc: A function which determines whether a given Bluetooth device matches.
			It takes a L{DeviceMatch} as its only argument
			and returns a C{bool} indicating whether it matched.
		"""
		devs = self._getDriverDict()
		devs[CommunicationType.BLUETOOTH] = matchFunc

	def addBleDevices(self, matchFunc: MatchFuncT):
		"""Associate BLE devices with the driver on this instance.

		:param matchFunc: A function which determines whether a given BLE device matches.
			It takes a :class:`DeviceMatch` as its only argument
			and returns a ``bool`` indicating whether it matched.
		"""
		devs = self._getDriverDict()
		devs[CommunicationType.BLE] = matchFunc

	def addDeviceScanner(
		self,
		scanFunc: Callable[..., Iterable[DriverAndDeviceMatch]],
		moveToStart: bool = False,
	):
		"""Register a callable to scan devices.
		This adds a handler to :data:`scanForDevices`.

		:param scanFunc: Callable that should yield a tuple containing a driver name as str and DeviceMatch.
			The callable is called with the same keyword arguments as the handlers of
			:data:`scanForDevices`, which documents them.
		:param moveToStart: If ``True``, the registered callable will be moved to the start
			of the list of registered handlers.
			Note that subsequent callback registrations may also request to be moved to the start.
			You should never rely on the registered callable being the first in order.
		"""
		scanForDevices.register(scanFunc)
		if moveToStart:
			scanForDevices.moveToEnd(scanFunc, last=False)
