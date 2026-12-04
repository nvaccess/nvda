# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2025-2026 NV Access Limited, Dot Incorporated, Bram Duvigneau
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Raw I/O for Bluetooth Low Energy (BLE) devices

This module provides classes for scanning for BLE devices and communicating with them.
It uses the Bleak library for BLE communication.

Only use this if you need access to a device that only implements BLE and not Bluetooth Classic.
Bluetooth Classic devices should be paired through Windows' Bluetooth settings and accessed through the related serial/HID device.
"""

import time  # noqa: I001
from typing import Final
from bleak.exc import BleakError
from bleak.backends.device import BLEDevice
from winrt.windows.devices.bluetooth import BluetoothAdapter
from winrt.windows.devices.radios import RadioState

from _asyncioEventLoop.utils import isRunning, runCoroutineSync
from logHandler import log

from ._scanner import Scanner
from ._io import Ble
from ..base import requiresBackgroundThread

__all__ = ["Ble", "Scanner", "findDeviceByAddress", "getDiscoveredDevice", "isAvailable", "scanner"]

#: Module-level singleton scanner shared by all BLE consumers.
#: Using a single scanner avoids contention over the Windows BLE stack and
#: lets multiple callers share the set of already-discovered devices.
#: None until initialize() is called.
scanner: Scanner | None = None


def initialize() -> None:
	"""Initialize the hwIo.ble module, creating the shared BLE scanner singleton."""
	log.debug("Initializing BLE I/O")
	global scanner
	scanner = Scanner()


def terminate() -> None:
	"""Terminate the hwIo.ble module, stopping any active BLE scan and releasing the scanner."""
	log.debug("Terminating BLE I/O")
	global scanner
	if scanner is not None:
		if scanner.isScanning:
			try:
				scanner.stop()
			except (BleakError, OSError):
				# We're terminating, so there is nothing to salvage.
				log.debugWarning("Failed to stop BLE scanner", exc_info=True)
		scanner = None


AVAILABILITY_TIMEOUT_SECONDS: Final[int] = 5
"""How long to wait for Windows to report on the Bluetooth hardware."""


async def _isBluetoothUsable() -> bool:
	"""Ask Windows whether this machine has Bluetooth hardware able to act as a central."""
	adapter = await BluetoothAdapter.get_default_async()
	if adapter is None or not adapter.is_central_role_supported:
		return False
	radio = await adapter.get_radio_async()
	return radio.state == RadioState.ON


def isAvailable() -> bool:
	"""Determine whether this machine can reach BLE devices.

	Answering takes up to :const:`AVAILABILITY_TIMEOUT_SECONDS`, as the Bluetooth stack is queried
	on every call rather than read from a cache, so the answer also reflects the radio being switched off.

	:return: ``False`` only when Windows reports there is no usable Bluetooth hardware.
		Anything that prevents asking reports ``True``: hiding a driver on a machine
		that may well support it is worse than offering one that cannot connect.
	"""
	if not isRunning():
		# There is nothing to ask on, such as in unit tests.
		return True
	try:
		return runCoroutineSync(_isBluetoothUsable(), AVAILABILITY_TIMEOUT_SECONDS)
	except (BleakError, OSError, TimeoutError, RuntimeError):
		log.debugWarning("Could not determine whether Bluetooth is available", exc_info=True)
		return True


def getDiscoveredDevice(address: str) -> BLEDevice | None:
	"""Get an already discovered BLE device by its address.

	Unlike :func:`findDeviceByAddress` this never starts a scan and never blocks,
	so it is safe to call on the main thread.

	:param address: The BLE device address (MAC address)
	:return: The BLE device object if the scanner has seen it, None otherwise
	"""
	if scanner is None:
		return None
	return next((device for device in scanner.results() if device.address == address), None)


@requiresBackgroundThread
def findDeviceByAddress(address: str, timeout: float = 5.0, pollInterval: float = 0.1) -> BLEDevice | None:
	"""Find a BLE device by its address.

	Checks already-discovered devices first, then scans if needed.

	:param address: The BLE device address (MAC address)
	:param timeout: Maximum time to scan in seconds (default 5.0)
	:param pollInterval: How often to check results in seconds (default 0.1)
	:return: The BLE device object if found, None otherwise
	"""
	if scanner is None:
		raise RuntimeError("hwIo.ble.initialize() must be called before using findDeviceByAddress")
	log.debug(f"Searching for BLE device with address {address}")

	device = getDiscoveredDevice(address)
	if device is not None:
		log.debug(f"Found BLE device {address} in existing results")
		return device

	# Not found - start scanning if not already running
	if not scanner.isScanning:
		try:
			scanner.start()  # Start in background mode
		except (BleakError, OSError):
			log.error(f"Failed to start BLE scanner while searching for device {address}", exc_info=True)  # noqa: G201
			return None

	startTime = time.time()
	while time.time() - startTime < timeout:
		time.sleep(pollInterval)

		device = getDiscoveredDevice(address)
		if device is not None:
			log.debug(f"Found BLE device {address} after {time.time() - startTime:.2f}s")
			return device

	# Timeout - device not found
	log.debug(f"BLE device {address} not found after {timeout}s timeout")
	return None
