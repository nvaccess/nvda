# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Dot Incorporated, Bram Duvigneau
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the DotPad braille display driver.

Tests cover the buffered-receive logic that handles both byte-at-a-time
delivery (Serial) and packet-based delivery (BLE).
"""

import functools  # noqa: I001
import operator
import struct
import unittest
from unittest.mock import MagicMock, patch

import bdDetect
from brailleDisplayDrivers.dotPad.driver import BrailleDisplayDriver
from brailleDisplayDrivers.dotPad.defs import (
	DP_CHECKSUM_BASE,
	DP_Command,
	DP_Features,
	DP_MAX_PACKET_SIZE,
	DP_MIN_PACKET_SIZE,
	DP_PacketSyncByte,
)


class TestDotPadBufferedReceive(unittest.TestCase):
	"""Tests for the DotPad buffered receive logic in _onReceive."""

	def setUp(self) -> None:
		self.driver = MagicMock(spec=BrailleDisplayDriver)
		self.driver._receiveBuffer = bytearray()
		self.driver._lastResponse = {}

		self.processedPackets: list[bytes] = []

		def mockProcessPacket(packetBody: bytes) -> None:
			self.processedPackets.append(bytes(packetBody))

		self.driver._processPacket = mockProcessPacket
		self.driver._onReceive = BrailleDisplayDriver._onReceive.__get__(self.driver, type(self.driver))

	def _createPacket(
		self,
		dest: int = 0,
		cmd: int = DP_Command.RSP_DEVICE_NAME,
		seqNum: int = 0,
		data: bytes = b"",
	) -> bytes:
		"""Create a valid DotPad packet.

		:param dest: Destination address.
		:param cmd: Command code.
		:param seqNum: Sequence number.
		:param data: Packet data payload.
		:return: Complete packet as bytes.
		"""
		packetBody = bytearray([dest])
		packetBody.extend(struct.pack(">H", cmd))
		packetBody.append(seqNum)
		packetBody.extend(data)

		checksum = functools.reduce(operator.xor, packetBody, DP_CHECKSUM_BASE)
		packetBody.append(checksum)

		packet = bytearray(
			[
				DP_PacketSyncByte.SYNC1,
				DP_PacketSyncByte.SYNC2,
			],
		)
		packet.extend(struct.pack(">H", len(packetBody)))
		packet.extend(packetBody)

		return bytes(packet)

	def test_completePacketAtOnce(self) -> None:
		"""Test receiving a complete packet in a single call (BLE behavior)."""
		packet = self._createPacket(dest=0, cmd=DP_Command.RSP_DEVICE_NAME, seqNum=1, data=b"test")

		self.driver._onReceive(packet)

		self.assertEqual(len(self.processedPackets), 1)
		# The body passed on is the packet with the 4-byte sync/length header stripped.
		self.assertEqual(self.processedPackets[0], packet[4:])
		self.assertEqual(len(self.driver._receiveBuffer), 0)

	def test_byteAtATime(self) -> None:
		"""Test receiving a packet one byte at a time (Serial behavior)."""
		packet = self._createPacket(dest=0, cmd=DP_Command.RSP_DEVICE_NAME, seqNum=1, data=b"AB")

		for byte in packet:
			self.driver._onReceive(bytes([byte]))

		self.assertEqual(len(self.processedPackets), 1)
		self.assertEqual(len(self.driver._receiveBuffer), 0)

	def test_partialPacket(self) -> None:
		"""Test receiving a packet in multiple chunks."""
		packet = self._createPacket(dest=0, cmd=DP_Command.RSP_DEVICE_NAME, seqNum=1, data=b"test data")

		chunk1 = packet[: len(packet) // 2]
		chunk2 = packet[len(packet) // 2 :]

		self.driver._onReceive(chunk1)
		self.assertEqual(len(self.processedPackets), 0)
		self.assertGreater(len(self.driver._receiveBuffer), 0)

		self.driver._onReceive(chunk2)
		self.assertEqual(len(self.processedPackets), 1)
		self.assertEqual(len(self.driver._receiveBuffer), 0)

	def test_multiplePacketsAtOnce(self) -> None:
		"""Test receiving multiple complete packets in a single call."""
		packet1 = self._createPacket(dest=0, cmd=DP_Command.RSP_DEVICE_NAME, seqNum=1, data=b"A")
		packet2 = self._createPacket(dest=0, cmd=DP_Command.REQ_DEVICE_NAME, seqNum=2, data=b"B")
		packet3 = self._createPacket(dest=0, cmd=DP_Command.REQ_BOARD_INFORMATION, seqNum=3, data=b"C")

		allPackets = packet1 + packet2 + packet3

		self.driver._onReceive(allPackets)

		self.assertEqual(len(self.processedPackets), 3)
		self.assertEqual(len(self.driver._receiveBuffer), 0)

	def test_badSyncByte_resynchronize(self) -> None:
		"""Test that bad sync bytes are discarded and driver resynchronizes."""
		badData = b"\x00\x11\x22"
		goodPacket = self._createPacket(dest=0, cmd=DP_Command.RSP_DEVICE_NAME, seqNum=1, data=b"OK")

		self.driver._onReceive(badData + goodPacket)

		self.assertEqual(len(self.processedPackets), 1)
		self.assertEqual(len(self.driver._receiveBuffer), 0)

	def test_implausibleLength_resynchronize(self) -> None:
		"""Test that a header declaring an oversized length is treated as a false header.

		Valid sync bytes followed by a length that pushes the total packet size beyond
		DP_MAX_PACKET_SIZE indicate a desync rather than a real packet, so the driver
		should discard a byte, resync, and still process a valid packet that follows.
		"""
		# A body length that makes totalLength (4-byte header + body) exceed DP_MAX_PACKET_SIZE.
		oversizedBodyLength = DP_MAX_PACKET_SIZE
		bogusHeader = bytes([DP_PacketSyncByte.SYNC1, DP_PacketSyncByte.SYNC2]) + struct.pack(
			">H",
			oversizedBodyLength,
		)
		goodPacket = self._createPacket(dest=0, cmd=DP_Command.RSP_DEVICE_NAME, seqNum=1, data=b"OK")

		self.driver._onReceive(bogusHeader + goodPacket)

		self.assertEqual(len(self.processedPackets), 1)
		self.assertEqual(self.processedPackets[0], goodPacket[4:])
		self.assertEqual(len(self.driver._receiveBuffer), 0)

	def test_tooSmallLength_resynchronize(self) -> None:
		"""Test that a header declaring a runt length is treated as a false header.

		Valid sync bytes followed by a length too small to form the minimum packet
		body indicate a desync rather than a real packet, so the driver should discard
		a byte, resync, and still process a valid packet that follows.
		"""
		# A body length that makes totalLength (4-byte header + body) fall below DP_MIN_PACKET_SIZE.
		runtBodyLength = DP_MIN_PACKET_SIZE - 4 - 1
		bogusHeader = bytes([DP_PacketSyncByte.SYNC1, DP_PacketSyncByte.SYNC2]) + struct.pack(
			">H",
			runtBodyLength,
		)
		goodPacket = self._createPacket(dest=0, cmd=DP_Command.RSP_DEVICE_NAME, seqNum=1, data=b"OK")

		self.driver._onReceive(bogusHeader + goodPacket)

		self.assertEqual(len(self.processedPackets), 1)
		self.assertEqual(self.processedPackets[0], goodPacket[4:])
		self.assertEqual(len(self.driver._receiveBuffer), 0)

	def test_incompletePacketInBuffer(self) -> None:
		"""Test that an incomplete packet stays in the buffer."""
		packet = self._createPacket(dest=0, cmd=DP_Command.RSP_DEVICE_NAME, seqNum=1, data=b"test data")
		partialPacket = packet[:6]

		self.driver._onReceive(partialPacket)

		self.assertEqual(len(self.processedPackets), 0)
		self.assertEqual(len(self.driver._receiveBuffer), 6)

	def test_emptyData(self) -> None:
		"""Test that empty data doesn't crash or produce spurious packets."""
		self.driver._onReceive(b"")

		self.assertEqual(len(self.processedPackets), 0)
		self.assertEqual(len(self.driver._receiveBuffer), 0)

	def test_partialHeaderOnly(self) -> None:
		"""Test that a partial header stays buffered without processing."""
		partialHeader = bytes([DP_PacketSyncByte.SYNC1, DP_PacketSyncByte.SYNC2, 0x00])

		self.driver._onReceive(partialHeader)

		self.assertEqual(len(self.processedPackets), 0)
		self.assertEqual(len(self.driver._receiveBuffer), 3)


class TestDotPadBle(unittest.TestCase):
	"""Tests for BLE-specific DotPad functionality."""

	def tearDown(self) -> None:
		# registerAutomaticDetection writes into the global registry; keep tests isolated.
		bdDetect._driverDevices.clear()

	@staticmethod
	def _bleMatch(deviceId: str) -> bdDetect.DeviceMatch:
		"""Build a BLE DeviceMatch with the given id (device name or address)."""
		return bdDetect.DeviceMatch(
			bdDetect.ProtocolType.BLE,
			deviceId,
			"AA:BB:CC:DD:EE:FF",
			{"name": deviceId, "address": "AA:BB:CC:DD:EE:FF"},
		)

	def test_isBleDotPad_matching(self) -> None:
		"""_isBleDotPad returns True for a device id starting with 'DotPad'."""
		self.assertTrue(BrailleDisplayDriver._isBleDotPad(self._bleMatch("DotPad320")))

	def test_isBleDotPad_nonMatching(self) -> None:
		"""_isBleDotPad returns False for an unrelated device."""
		self.assertFalse(BrailleDisplayDriver._isBleDotPad(self._bleMatch("SomeOtherDevice")))

	def test_check_bluetoothAvailable(self) -> None:
		"""Usable Bluetooth is enough on its own, as a device may be switched on later."""
		with patch("hwIo.ble.isAvailable", return_value=True):
			self.assertTrue(BrailleDisplayDriver.check())

	def test_check_noBluetoothButDeviceReachable(self) -> None:
		"""Without Bluetooth the driver still stands on its other connections."""
		with (
			patch("hwIo.ble.isAvailable", return_value=False),
			patch("bdDetect.driverHasPossibleDevices", return_value=True),
		):
			self.assertTrue(BrailleDisplayDriver.check())

	def test_check_nothingReachable(self) -> None:
		"""With no Bluetooth and nothing connected there is nothing to offer."""
		with (
			patch("hwIo.ble.isAvailable", return_value=False),
			patch("bdDetect.driverHasPossibleDevices", return_value=False),
			patch.object(BrailleDisplayDriver, "getManualPorts", classmethod(lambda cls: iter(()))),
		):
			self.assertFalse(BrailleDisplayDriver.check())

	def test_addBleDevices_registration(self) -> None:
		"""registerAutomaticDetection registers _isBleDotPad as the BLE match function."""
		registrar = bdDetect.DriverRegistrar(BrailleDisplayDriver.name)
		BrailleDisplayDriver.registerAutomaticDetection(registrar)
		matchFunc = registrar._getDriverDict().get(bdDetect.CommunicationType.BLE)
		self.assertEqual(matchFunc, BrailleDisplayDriver._isBleDotPad)

	_ADDRESS = "AA:BB:CC:DD:EE:FF"

	def _bleDriver(self) -> MagicMock:
		"""Build a driver stub whose _tryConnect is the real implementation."""
		driver = MagicMock(spec=BrailleDisplayDriver)
		driver._receiveBuffer = bytearray()
		driver._tryConnect = BrailleDisplayDriver._tryConnect.__get__(driver, type(driver))
		# Device verification: report a text-capable DotPad board.
		boardInfo = MagicMock()
		boardInfo.features = DP_Features.HAS_TEXT_DISPLAY
		driver._requestDeviceName = MagicMock(return_value="DotPad320")
		driver._requestBoardInformation = MagicMock(return_value=boardInfo)
		return driver

	def _scannerWith(self, *devices: object):
		"""Make the shared scanner report the given already-discovered devices."""
		scanner = MagicMock()
		scanner.results.return_value = list(devices)
		return patch("hwIo.ble.scanner", scanner)

	def test_tryConnect_bleDevice(self) -> None:
		"""_tryConnect with a BLE port opens an hwIo.ble.Ble device and succeeds.

		This runs on the main thread, as it does when the user picks a port in the
		braille display selection dialog, so it also covers the device lookup being
		safe to call there.
		"""
		driver = self._bleDriver()
		bleDevice = MagicMock()
		bleDevice.address = self._ADDRESS
		with self._scannerWith(bleDevice), patch("hwIo.ble.Ble") as mockBle:
			result = driver._tryConnect(
				port=self._ADDRESS,
				portType=bdDetect.ProtocolType.BLE,
				portInfo={"address": self._ADDRESS},
			)

		self.assertTrue(result)
		mockBle.assert_called_once()
		# The scanner-provided device is passed through to the Ble transport.
		self.assertEqual(mockBle.call_args.kwargs["device"], bleDevice)
		self.assertEqual(mockBle.call_args.kwargs["onReceive"], driver._onReceive)
		self.assertIs(driver._dev, mockBle.return_value)

	def test_tryConnect_bleDeviceNotDiscovered(self) -> None:
		"""_tryConnect falls back to the address when the scanner does not know the device."""
		driver = self._bleDriver()
		with self._scannerWith(), patch("hwIo.ble.Ble") as mockBle:
			result = driver._tryConnect(
				port=self._ADDRESS,
				portType=bdDetect.ProtocolType.BLE,
				portInfo={"address": self._ADDRESS},
			)

		self.assertTrue(result)
		self.assertEqual(mockBle.call_args.kwargs["device"], self._ADDRESS)
