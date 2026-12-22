# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Session context for NVDA's logger on the core side of ART."""

from logging import LoggerAdapter
from typing import Any, override

from logHandler import Logger, log


class ArtLoggerAdapter(LoggerAdapter[Logger]):
	"""Keep the name alone so a worker can log without keeping the session alive."""

	def __init__(self, logger: Logger, name: str) -> None:
		super().__init__(logger)
		self._prefix = f"ART[{name}]: "

	@override
	def log(self, level: int, msg: object, *args: object, stacklevel: int = 1, **kwargs: Any) -> None:
		if not self.isEnabledFor(level):
			return
		# Only the message may contain placeholders for the logger's deferred interpolation.
		prefix = self._prefix.replace("%", "%%") if args else self._prefix
		self.logger.log(level, f"{prefix}{msg}", *args, stacklevel=stacklevel + 1, **kwargs)

	def debugWarning(self, msg: object, *args: object, stacklevel: int = 1, **kwargs: object) -> None:
		"""Log at NVDA's DEBUGWARNING level."""
		self.log(self.logger.DEBUGWARNING, msg, *args, stacklevel=stacklevel + 1, **kwargs)

	@override
	def exception(self, msg: object = "", *args: object, stacklevel: int = 1, **kwargs: Any) -> None:
		# NVDA chooses the level based on the exception and takes a preformatted message.
		message = str(msg) % args if args else str(msg)
		self.logger.exception(f"{self._prefix}{message}", stacklevel=stacklevel + 1, **kwargs)


def getLogger(name: str) -> ArtLoggerAdapter:
	"""Return a logger that identifies the ART session in each message."""
	return ArtLoggerAdapter(log, name)
