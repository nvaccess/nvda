# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited, Cyrille Bougot
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Speech history implementation."""

from __future__ import annotations

import typing
from contextlib import contextmanager

from .commands import CallbackCommand, _CancellableSpeechCommand
from .priorities import Spri
from .speech import CHUNK_SEPARATOR
from .types import SpeechSequence

if typing.TYPE_CHECKING:
	from characterProcessing import SymbolLevel


speechHistoryBuffer: SpeechHistoryBuffer | None = None


class SpeechHistoryItem:
	def __init__(self, seq: SpeechSequence, symbLevel: SymbolLevel | None):
		if not any(isinstance(item, str) for item in seq):
			raise ValueError("The speech sequence does not contain any speech")
		self.seq = [
			item for item in seq if not isinstance(item, (CallbackCommand, _CancellableSpeechCommand))
		]
		self.symbLevel = symbLevel

	@property
	def text(self) -> str:
		return CHUNK_SEPARATOR.join(i for i in self.seq if isinstance(i, str))


class SpeechHistoryBuffer:
	"""A buffer to store speech history with a consistent review position."""

	def __init__(self):
		self._items: list[SpeechHistoryItem] = []
		self._reviewPosition: int | None = None
		self._ignoreSpeechCount: int = 0

	@contextmanager
	def ignoreSpeech(self):
		"""Context manager to temporarily ignore spoken sequences from being recorded in history."""
		self._ignoreSpeechCount += 1
		try:
			yield
		finally:
			self._ignoreSpeechCount -= 1

	@property
	def items(self) -> tuple[SpeechHistoryItem, ...]:
		"""Read-only view of stored speech history items."""
		return tuple(self._items)

	@property
	def _maxLength(self) -> int:
		import config

		if config.conf["coreSpeechHistory"]["enabled"]:
			return config.conf["coreSpeechHistory"]["maxSize"]
		return 1

	def _enforceMaxLength(self, maxSize: int | None = None) -> None:
		"""Trim oldest items to fit within maxSize and keep _reviewPosition valid."""
		limit = self._maxLength if maxSize is None else maxSize
		if limit <= 0 or not self._items:
			self._items.clear()
			self._reviewPosition = None
			return

		overflow = len(self._items) - limit
		if overflow > 0:
			del self._items[:overflow]
			if self._reviewPosition is not None:
				self._reviewPosition = max(0, self._reviewPosition - overflow)

	def addSequence(
		self,
		speechSequence: SpeechSequence,
		symbolLevel: SymbolLevel | None,
		priority: Spri,
	) -> None:
		if self._ignoreSpeechCount > 0:
			return
		try:
			item = SpeechHistoryItem(speechSequence, symbolLevel)
		except ValueError:
			# Ignore speech sequences that do not contain speech
			return

		self._items.append(item)
		self._enforceMaxLength()
		self._reviewPosition = len(self._items) - 1

	def trim(self, maxSize: int | None = None) -> None:
		"""Trim history to maxSize (or current configured limit if None)."""
		self._enforceMaxLength(maxSize)

	def clear(self, reportConfirmation: bool = False) -> None:
		import ui

		self._items.clear()
		self._reviewPosition = None
		if reportConfirmation:
			# Translators: The message reported when clearing the speech history
			ui.message(_("Speech history cleared"))

	def currentReviewItem(self) -> SpeechHistoryItem:
		if self._reviewPosition is None:
			raise LookupError("No speech history item available")
		return self._items[self._reviewPosition]

	def reviewPrevious(self) -> SpeechHistoryItem:
		if self._reviewPosition is None or self._reviewPosition <= 0:
			raise LookupError("No previous speech history item")
		self._reviewPosition -= 1
		return self.currentReviewItem()

	def reviewNext(self) -> SpeechHistoryItem:
		if self._reviewPosition is None or self._reviewPosition >= len(self._items) - 1:
			raise LookupError("No next speech history item")
		self._reviewPosition += 1
		return self.currentReviewItem()


def initialize() -> None:
	global speechHistoryBuffer
	speechHistoryBuffer = SpeechHistoryBuffer()
