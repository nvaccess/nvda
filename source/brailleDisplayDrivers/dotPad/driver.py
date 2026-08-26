# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2024-2026 NV Access Limited, Dot Incorporated, Bram Duvigneau
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt


import struct  # noqa: I001
import functools
import operator
import enum
from dataclasses import dataclass
import serial
import inputCore
import braille
import braille.display
import braille.display.driver
import braille.display.gesture
import winBindings.kernel32
import hwIo.ble
import bdDetect
from logHandler import log
from autoSettingsUtils.driverSetting import DriverSetting
from autoSettingsUtils.utils import StringParameterInfo
from tactile import TactileGraphicsBuffer
from tactile.braille import drawBrailleCells
from .defs import (
	DP_Command,
	DP_DisplayResponse,
	DP_Features,
	DP_MAX_PACKET_SIZE,
	DP_MIN_PACKET_SIZE,
	DP_PacketSeqFlag,
	DP_PacketSyncByte,
	DP_PerkinsKey,
	DP_BoardInformation,
	DP_CHECKSUM_BASE,
	DP_KeyGroup,
	BLE_SERVICE_UUID,
	BLE_READ_CHARACTERISTIC_UUID,
	BLE_WRITE_CHARACTERISTIC_UUID,
)


class DpTactileGraphicsBuffer(TactileGraphicsBuffer):
	cellWidth = 2
	cellHeight = 4

	def __init__(self, hCellCount: int, vCellCount: int):
		self.hCellCount = hCellCount
		self.vCellCount = vCellCount
		self._cellBuffer = bytearray(hCellCount * vCellCount)
		hPixelCount = hCellCount * self.cellWidth
		vPixelCount = vCellCount * self.cellHeight
		super().__init__(hPixelCount, vPixelCount)

	def setDot(self, x: int, y: int):
		if not (0 <= x < self.width) or not (0 <= y < self.height):
			return
		vCellIndex = int(y / self.cellHeight)
		hCellIndex = int(x / self.cellWidth)
		cellIndex = (vCellIndex * self.hCellCount) + hCellIndex
		bit = (y % self.cellHeight) + ((x % self.cellWidth) * self.cellHeight)
		self._cellBuffer[cellIndex] |= 2**bit

	def getRowCells(self, row: int):
		startIndex = row * self.hCellCount
		return self._cellBuffer[startIndex : startIndex + self.hCellCount]


@dataclass
class CommandResponse:
	cmd: DP_Command
	data: bytes
	dest: int
	seqNum: int


class BrailleDestination(enum.StrEnum):
	TEXT = "text"
	GRAPHIC = "graphic"


class BrailleDisplayDriver(braille.display.driver.BrailleDisplayDriver):
	"""
	Driver for DotPad Braille / Tactile Graphic display.
	"""

	name = "dotPad"
	isThreadSafe = True
	# Translators: Description of the DotPad Braille / Tactile Graphic display.
	description = _("DotPad Braille / Tactile Graphic display")
	supportsAutomaticDetection = True
	receivesAckPackets = False
	timeout = 0.2
	_boardInformation: DP_BoardInformation | None = None
	cellWidth = 2
	cellHeight = 4
	hCellPadding = 1
	vCellPadding = 1
	_brailleDestination: BrailleDestination
	SERIAL_BAUD_RATE = 115200
	SERIAL_PARITY = serial.PARITY_NONE

	@classmethod
	def getManualPorts(cls):
		return braille.display.getSerialPorts()

	@classmethod
	def check(cls) -> bool:
		"""Determine whether a Dot Pad could be connected.

		A BLE device is only known once a scan has run, and the braille display
		selection dialog is what starts one, so the driver cannot wait for a device
		to be detected before offering itself. Reporting on the Bluetooth hardware
		instead keeps it off machines that could never reach a device, without
		hiding it on those that simply have nothing switched on yet.

		:return: ``True`` if this machine has usable Bluetooth, or a Dot Pad is
			otherwise reachable.
		"""
		# Asking about the hardware is cheaper than enumerating ports, and on a machine
		# with Bluetooth it settles the question on its own.
		return hwIo.ble.isAvailable() or super().check()

	@classmethod
	def registerAutomaticDetection(cls, driverRegistrar: bdDetect.DriverRegistrar):
		driverRegistrar.addUsbDevices(
			bdDetect.ProtocolType.SERIAL,
			{
				"VID_0403&PID_6010",  # FTDI Dual RS232 as used in DotPad320A
			},
		)
		driverRegistrar.addBleDevices(cls._isBleDotPad)

	@staticmethod
	def _isBleDotPad(match: bdDetect.DeviceMatch) -> bool:
		"""Check if a BLE device is a DotPad display.

		:param match: DeviceMatch object containing BLE device information.
		:return: True if device ID (name or address) starts with "DotPad".
		"""
		return match.id.startswith("DotPad")

	supportedSettings = [  # noqa: RUF012
		DriverSetting(
			"brailleDestination",
			# Translators: Label for a setting that allows the user to choose the destination for braille output.
			_("Braille destination"),
			useConfig=True,
		),
	]

	_lastResponse: dict[int, CommandResponse] = {}  # noqa: RUF012

	def _sendCommand(
		self,
		cmd: DP_Command,
		data: bytes = b"",
		dest: int = 0,
		seqNum: int = 0,
		rspCmd: DP_Command | None = None,
	) -> bytes:
		log.debug(f"Sending command  {cmd.name}, {dest=}, {seqNum=}, data={bytes(data)}")
		packetBody = bytearray(
			[
				dest,
				*struct.pack(">H", cmd.value),
				seqNum,
				*data,
			],
		)
		checksum = functools.reduce(operator.xor, packetBody, DP_CHECKSUM_BASE)
		packetBody.append(checksum)
		packet = bytearray(
			[
				DP_PacketSyncByte.SYNC1,
				DP_PacketSyncByte.SYNC2,  # header
				# Length of packet body
				*struct.pack(">H", len(packetBody)),
				*packetBody,
			],
		)
		self._dev.write(packet)
		if rspCmd is not None:
			for x in range(20, -1, -1):
				response = self._lastResponse.pop(dest, None)
				if response is not None and response.cmd == rspCmd and response.dest == dest:
					break
				if x > 0:
					winBindings.kernel32.SleepEx(50, True)
			else:
				raise RuntimeError(f"No response to {cmd.name}")
			return response.data
		return b""

	def _onReceive(self, data: bytes) -> None:
		"""Handle received data from either Serial (1 byte) or BLE (full packets).

		Buffers incoming data and extracts complete packets as they arrive.
		Works with both byte-at-a-time delivery (Serial) and packet-based
		delivery (BLE).

		:param data: Received data (1 byte for Serial, variable length for BLE).
		"""
		self._receiveBuffer.extend(data)

		while len(self._receiveBuffer) >= 4:
			if self._receiveBuffer[0] != DP_PacketSyncByte.SYNC1:
				log.debug(f"Bad first sync byte: 0x{self._receiveBuffer[0]:02x}, discarding")
				self._receiveBuffer.pop(0)
				continue

			if self._receiveBuffer[1] != DP_PacketSyncByte.SYNC2:
				log.debug(f"Bad second sync byte: 0x{self._receiveBuffer[1]:02x}, discarding")
				self._receiveBuffer.pop(0)
				continue

			packetLength = struct.unpack(">H", bytes(self._receiveBuffer[2:4]))[0]
			totalLength = 4 + packetLength

			# Real DotPad packets fall within a narrow size range. A declared length
			# outside the plausible bounds means we locked onto a false header (line
			# noise or desync): discard one byte and resync rather than stalling on a
			# huge bogus length or trying to unpack a runt packet.
			if not DP_MIN_PACKET_SIZE <= totalLength <= DP_MAX_PACKET_SIZE:
				log.debug(f"Implausible length {packetLength}, resyncing")
				self._receiveBuffer.pop(0)
				continue

			if len(self._receiveBuffer) < totalLength:
				break

			packet = bytes(self._receiveBuffer[:totalLength])
			self._receiveBuffer = self._receiveBuffer[totalLength:]

			try:
				self._processPacket(packet[4:])
			except (RuntimeError, ValueError, struct.error):
				log.exception("Error processing packet")

	def _processPacket(self, packetBody: bytes) -> None:
		"""Process a complete packet body (after sync bytes and length header).

		:param packetBody: The packet body containing dest, command, sequence,
			data, and checksum.
		"""
		dest, cmdFirstByte, cmdSecondByte, seqNum, *data, checksum = packetBody
		data = bytes(data)
		if checksum != functools.reduce(operator.xor, packetBody[:-1], DP_CHECKSUM_BASE):
			raise RuntimeError("bad checksum")
		cmd = DP_Command(struct.unpack(">H", bytes([cmdFirstByte, cmdSecondByte]))[0])
		log.debug(f"Received response {cmd.name}, {dest=}, {seqNum=}, data={bytes(data)}")
		if cmd.name.startswith("RSP_"):
			self._recordCommandResponse(cmd, data, dest, seqNum)
		elif cmd.name.startswith("NTF_"):
			self._handleNotification(cmd, data, dest, seqNum)

	def _recordCommandResponse(self, cmd: DP_Command, data: bytes, dest: int = 0, seqNum: int = 0):
		self._lastResponse[dest] = CommandResponse(cmd, data, dest, seqNum)

	def _requestDeviceName(self) -> str:
		data = self._sendCommand(DP_Command.REQ_DEVICE_NAME, rspCmd=DP_Command.RSP_DEVICE_NAME)
		return data.decode("ascii")

	def _requestBoardInformation(self) -> DP_BoardInformation:
		data = self._sendCommand(DP_Command.REQ_BOARD_INFORMATION, rspCmd=DP_Command.RSP_BOARD_INFORMATION)
		return DP_BoardInformation.from_buffer_copy(data)

	_displayLineCache: dict[int, bytes] = {}  # noqa: RUF012

	def _requestDisplayLine(self, dest: int, data: bytes, seqNum: int = 0):
		oldData = self._displayLineCache.get(dest)
		if oldData == data:
			return
		code = self._sendCommand(
			DP_Command.REQ_DISPLAY_LINE,
			data,
			dest,
			seqNum,
			rspCmd=DP_Command.RSP_DISPLAY_LINE,
		)
		code = DP_DisplayResponse(ord(code))
		if code == DP_DisplayResponse.ACK:
			self._displayLineCache[dest] = data
			return
		elif code == DP_DisplayResponse.NACK:
			log.debug("Request not acknowledged")
		elif code == DP_DisplayResponse.CHECKSUM:
			raise RuntimeError("Bad checksum")

	def _handleNotification(self, cmd: DP_Command, data: bytes, dest: int = 0, seqNum: int = 0):
		if cmd == DP_Command.NTF_KEYS_PERKINS:
			log.debug(f"Perkins keys {data}")
		if cmd in (DP_Command.NTF_KEYS_FUNCTION, DP_Command.NTF_KEYS_PERKINS):
			# Extract key group from second byte of command
			self._handleKeyPress(cmd.secondByte, data)

	def _handleKeyPress(self, groupNum: int, data: bytes):
		"""Handle a key press notification from the display.

		Tracks keys across multiple groups and fires gesture only when all keys released.
		Supports multi-button combinations.

		The bit order is reversed (LSB to MSB) to match BRLTTY key numbering scheme.

		:param groupNum: The key group ID (second byte of notification command)
		:param data: The key press data as bytes
		"""
		try:
			group = DP_KeyGroup(groupNum)
		except ValueError:
			log.debugWarning(f"Unknown key group: {groupNum}")
			return

		# Check if any key in this group is pressed
		anyKeyPressed = any(byte != 0 for byte in data)

		if anyKeyPressed:
			# Extract which keys are pressed
			for byteIndex, byte in enumerate(data):
				for bitPos in range(8):
					# Reverse bit order (check bit 7-bitPos) to match BRLTTY key numbering
					if byte & (1 << (7 - bitPos)):
						keyNumber = byteIndex * 8 + bitPos
						self._keysPressed.add((group, keyNumber))

			# Mark this group as having pressed keys
			self._keyGroupsReleased[group] = False
		else:
			# All keys in this group have been released
			self._keyGroupsReleased[group] = True

			# Check if all groups are now released
			if self._keysPressed and all(self._keyGroupsReleased.values()):
				try:
					gesture = DPInputGesture(self.model, self._keysPressed.copy())
					if inputCore.manager is not None:
						inputCore.manager.executeGesture(gesture)
				except (ValueError, inputCore.NoInputGestureAction):
					pass

				# Reset state for next gesture
				self._keysPressed.clear()

	def __init__(self, port: str = "auto"):
		self._receiveBuffer: bytearray = bytearray()
		for match in self._getTryPorts(port):
			if self._tryConnect(match.port, match.type, match.deviceInfo):
				break
		else:
			raise RuntimeError(f"No DotPad device found for port {port!r}")

		super().__init__()

		# Key press tracking for multi-button combinations
		self._keysPressed: set[tuple[DP_KeyGroup, int]] = set()
		self._keyGroupsReleased: dict[DP_KeyGroup, bool] = {}

		# Initialize all key groups as released
		for group in DP_KeyGroup:
			self._keyGroupsReleased[group] = True

	def _tryConnect(self, port: str, portType: str, portInfo: dict) -> bool:
		"""Try to connect to a DotPad device on the given port.

		Attempts to open a serial or BLE connection and verifies that the connected
		device is a DotPad. Updates internal state with device model, board
		information, and braille destination if successful.

		Side effects:
			- Sets self._dev to the opened device on success.
			- Sets self.model and self._boardInformation based on the connected device.
			- Sets self._brailleDestination depending on device features.
			- Closes self._dev and resets related attributes on failure.

		:param port: The port to connect to (COM port or BLE address).
		:param portType: The protocol type (from bdDetect.ProtocolType).
		:param portInfo: Additional port information dictionary.
		:return: True if connection successful, False otherwise.
		"""
		# Start each probe with a clean buffer so stray bytes from a previously
		# probed (non-DotPad) port can't corrupt this device's first response.
		self._receiveBuffer.clear()
		try:
			if portType == bdDetect.ProtocolType.BLE:
				address = portInfo.get("address") or port
				# A device from the scanner can be connected to without implicit discovery.
				# The lookup must not block: a display picked in the settings dialog is
				# connected on the main thread.
				device = hwIo.ble.getDiscoveredDevice(address)
				if device is None:
					log.debug(f"BLE device {address} not in scan results, using address for connection")
					device = address
				self._dev = hwIo.ble.Ble(
					device=device,
					writeServiceUuid=BLE_SERVICE_UUID,
					writeCharacteristicUuid=BLE_WRITE_CHARACTERISTIC_UUID,
					readServiceUuid=BLE_SERVICE_UUID,
					readCharacteristicUuid=BLE_READ_CHARACTERISTIC_UUID,
					onReceive=self._onReceive,
				)
			else:
				self._dev = hwIo.Serial(
					port=port,
					baudrate=self.SERIAL_BAUD_RATE,
					parity=self.SERIAL_PARITY,
					timeout=self.timeout,
					writeTimeout=self.timeout,
					onReceive=self._onReceive,
				)
			# Verify this is actually a DotPad device
			self.model = self._requestDeviceName()
			self._boardInformation = self._requestBoardInformation()
			if self._boardInformation.features & DP_Features.HAS_TEXT_DISPLAY:
				self._brailleDestination = BrailleDestination.TEXT
			elif self._boardInformation.features & DP_Features.HAS_GRAPHIC_DISPLAY:
				self._brailleDestination = BrailleDestination.GRAPHIC
			else:
				raise RuntimeError("No text or graphics displays")
			return True
		except Exception:  # noqa: BLE001
			# Clean up on failure
			log.debugWarning("Failed to connect", exc_info=True)
			try:
				self._dev.close()
			except Exception:  # noqa: BLE001, S110
				pass
			return False

	def terminate(self):
		try:
			super().terminate()
		finally:
			# Make sure the device gets closed.
			# If it doesn't, we may not be able to re-open it later.
			self._dev.close()

	def _get_availableBrailledestinations(self):
		if self._boardInformation is None:
			return {}
		dests = {}
		if self._boardInformation.features & DP_Features.HAS_TEXT_DISPLAY:
			dests[BrailleDestination.TEXT.value] = StringParameterInfo(
				BrailleDestination.TEXT.value,
				# Translators: A destination for braille output.
				_("Text"),
			)
		if self._boardInformation.features & DP_Features.HAS_GRAPHIC_DISPLAY:
			dests[BrailleDestination.GRAPHIC.value] = StringParameterInfo(
				BrailleDestination.GRAPHIC.value,
				# Translators: A destination for braille output.
				_("Graphic"),
			)
		return dests

	def _get_brailleDestination(self) -> str:
		return self._brailleDestination.value

	def _set_brailleDestination(self, value: str):
		value = BrailleDestination(value)
		if self._boardInformation is None:
			raise RuntimeError("No board information")
		if value != self._brailleDestination:
			self.display([0] * self.numRows * self.numCols)
		if (
			value == BrailleDestination.TEXT
			and self._boardInformation.features & DP_Features.HAS_TEXT_DISPLAY
		) or (
			value == BrailleDestination.GRAPHIC
			and self._boardInformation.features & DP_Features.HAS_GRAPHIC_DISPLAY
		):
			self._brailleDestination = value
		else:
			raise ValueError(f"Unsupported destination {value}")

	def _get_numRows(self) -> int:
		if self._boardInformation is None:
			return 0
		if self._brailleDestination == BrailleDestination.GRAPHIC:
			return (self._boardInformation.graphic.rowCount * self.cellHeight) // (
				self.cellHeight + self.vCellPadding
			)
		else:
			return self._boardInformation.text.rowCount

	def _get_numCols(self) -> int:
		if self._boardInformation is None:
			return 0
		if self._brailleDestination == BrailleDestination.GRAPHIC:
			return (self._boardInformation.graphic.columnCount * self.cellWidth) // (
				self.cellWidth + self.hCellPadding
			)
		else:
			return self._boardInformation.text.columnCount

	_inDisplay = False
	_pendingCells: list[int] | None = None

	def display(self, cells: list[int]):
		if self._boardInformation is None:
			return
		self._pendingCells = cells
		if self._inDisplay:
			return
		self._inDisplay = True
		try:
			while self._pendingCells is not None:
				cells = self._pendingCells
				self._pendingCells = None
				if self._brailleDestination == BrailleDestination.GRAPHIC:
					tgBuf = DpTactileGraphicsBuffer(
						hCellCount=self._boardInformation.graphic.columnCount,
						vCellCount=self._boardInformation.graphic.rowCount,
					)
					for y in range(self.numRows):
						cellOffset = y * self.numCols
						lineCells = cells[cellOffset : cellOffset + self.numCols]
						drawBrailleCells(
							tgBuf,
							0,
							y * (self.cellHeight + self.vCellPadding),
							lineCells,
							hCellPadding=self.hCellPadding,
						)
					firstGraphicRow = 0
					if self._boardInformation.features & DP_Features.HAS_TEXT_DISPLAY:
						firstGraphicRow = self._boardInformation.text.rowCount
					for y in range(tgBuf.vCellCount):
						self._requestDisplayLine(
							dest=firstGraphicRow + y,
							data=b"\x00" + bytes(tgBuf.getRowCells(y)),
						)
				else:  # text destination
					for y in range(self.numRows):
						self._requestDisplayLine(
							dest=y,
							data=b"\x00" + bytes(cells[y * self.numCols : (y + 1) * self.numCols]),
							seqNum=DP_PacketSeqFlag.SEQ_TEXT,
						)
		finally:
			self._inDisplay = False

	gestureMap = inputCore.GlobalGestureMap(
		{
			"globalCommands.GlobalCommands": {
				"braille_scrollBack": ("br(dotPad):panLeft",),
				"braille_scrollForward": ("br(dotPad):panRight",),
			},
		},
	)


class DPInputGesture(braille.display.gesture.BrailleDisplayGesture):
	"""Input gesture for DotPad display supporting multi-button combinations."""

	source = BrailleDisplayDriver.name

	def __init__(self, model: str, keys: set[tuple[DP_KeyGroup, int]]):
		"""Initialize gesture from pressed keys.

		:param model: The device model name (e.g., "DotPad320A") for model-specific gestures
		:param keys: Set of (group, keyNumber) tuples representing pressed keys
		:raises ValueError: If no valid keys can be mapped to names
		"""
		super().__init__()
		self.model = model
		self.keys = keys
		self.keyNames = []

		# Build key names from all pressed keys
		for group, keyNumber in sorted(keys):
			if group == DP_KeyGroup.FUNCTION:
				self.keyNames.append(f"f{keyNumber + 1}")
			elif group == DP_KeyGroup.PERKINS:
				try:
					perkinsKey = DP_PerkinsKey(keyNumber)
				except ValueError:
					log.warning(f"Unknown Perkins key: {keyNumber}")
					continue
				# Convert SCREAMING_SNAKE_CASE to camelCase for gesture IDs
				keyName = self._formatPerkinsKeyName(perkinsKey.name)
				self.keyNames.append(keyName)
			# TODO: Add support for ROUTING and SCROLL groups when needed

		if not self.keyNames:
			raise ValueError("No valid key names generated from pressed keys")

		self.id = "+".join(self.keyNames)

	def _formatPerkinsKeyName(self, enumName: str) -> str:
		"""Convert DP_PerkinsKey enum name to gesture-friendly format.

		Converts SCREAMING_SNAKE_CASE like 'PAN_LEFT' to camelCase like 'panLeft'.
		Single words like 'SPACE' become lowercase like 'space'.

		:param enumName: The enum member name (e.g., 'PAN_LEFT', 'SPACE', 'DOT7')
		:return: Formatted key name for gesture ID
		"""
		parts = enumName.split("_")
		if len(parts) == 1:
			# Single word: just lowercase (e.g., SPACE -> space, DOT7 -> dot7)
			return parts[0].lower()
		# Multiple words: camelCase (e.g., PAN_LEFT -> panLeft)
		return parts[0].lower() + "".join(word.capitalize() for word in parts[1:])
