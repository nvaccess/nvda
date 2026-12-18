# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Pipe streams shared by both sides of the ART boundary."""

import threading
from typing import TYPE_CHECKING, override

from rpyc.core.stream import Win32PipeStream

if TYPE_CHECKING:
	from contextlib import AbstractContextManager

	from pywintypes import HANDLEType

	type _Handle = int | HANDLEType


class PipeStream(Win32PipeStream):
	"""An owned Windows pipe stream with serialized, idempotent closure.

	RPyC checks whether the stream is closed before closing its native handles.
	Concurrent calls can pass that check and close the same handle twice, potentially
	closing an unrelated object if Windows has already reused the handle value.
	Keep the check and both handle closures in one critical section.

	This fixes overlapping closure, not every interaction with in-flight I/O.
	Reads and writes must remain outside the lock so blocking I/O cannot prevent shutdown.
	Handle ownership and duplication requirements are unchanged.
	"""

	__slots__ = ("_closeLock",)

	def __init__(self, incoming: _Handle, outgoing: _Handle) -> None:
		self._closeLock: AbstractContextManager[object, None] = threading.Lock()
		super().__init__(incoming, outgoing)

	@override
	def close(self) -> None:
		with self._closeLock:
			super().close()
