# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Session context for NVDA's logger on the core side of ART."""

from logging import LoggerAdapter
from typing import Any, override

from logHandler import Logger, log


class ArtLoggerAdapter(LoggerAdapter[Logger]):
	"""Automatically include a session's name in log messages."""

	def __init__(self, logger: Logger, name: str) -> None:
		"""Prepare the adapter to identify a given session.

		:param logger: The NVDA logger to which messages are forwarded.
		:param name: The session name to include in log messages, usually the add-on ID.
		"""
		super().__init__(logger)
		self._prefix = f"ART[{name}]: "

	@override
	def log(self, level: int, msg: object, *args: object, stacklevel: int = 1, **kwargs: Any) -> None:
		"""Log a message identifying the session if the requested level is enabled.

		:param level: Severity of the message.
		:param msg: The message, optionally containing ``%`` placeholders for ``args``.
		:param args: Values for the logger to substitute when it formats the message.
		:param stacklevel: Which caller to credit in the log.
			The default of 1 identifies the immediate caller.
			Increase this by one for each additional logging wrapper.
		:param kwargs: Additional logging options, such as ``exc_info`` or ``stack_info``.
		"""
		if not self.isEnabledFor(level):
			return
		# A session name can contain a literal %. Only escape it when the logger will
		# apply formatting, or both percent signs will appear in the log.
		prefix = self._prefix.replace("%", "%%") if args else self._prefix
		# NVDA skips logging's own frames when finding the caller. Each of our wrappers
		# must account for its own frame as it passes the call on.
		self.logger.log(level, f"{prefix}{msg}", *args, stacklevel=stacklevel + 1, **kwargs)

	def debugWarning(self, msg: object, *args: object, stacklevel: int = 1, **kwargs: object) -> None:
		"""Log a message identifying the session at NVDA's ``DEBUGWARNING`` level.

		:param msg: The message, optionally containing ``%`` placeholders for ``args``.
		:param args: Values for the logger to substitute when it formats the message.
		:param stacklevel: Which caller to credit, starting at 1 for the immediate caller.
		:param kwargs: Additional options forwarded to :meth:`log`.
		"""
		self.log(self.logger.DEBUGWARNING, msg, *args, stacklevel=stacklevel + 1, **kwargs)

	@override
	def exception(self, msg: object = "", *args: object, stacklevel: int = 1, **kwargs: Any) -> None:
		"""Log an exception at the severity NVDA assigns to it.

		Call from an exception handler or provide the exception via ``exc_info``.

		:param msg: Optional context for the exception, with ``%`` placeholders for ``args``.
		:param args: Values to substitute into the message before adding the session prefix.
		:param stacklevel: Which caller to credit, starting at 1 for the immediate caller.
		:param kwargs: Additional options forwarded to :meth:`logHandler.Logger.exception`.
		:raises TypeError: If the supplied arguments do not match the placeholders.
		:raises ValueError: If the message contains an invalid format specifier and arguments are supplied.
		"""
		# NVDA's exception logger expects a fully formatted message. Formatting before adding
		# the prefix also keeps any % in the session name out of the format string.
		message = str(msg) % args if args else str(msg)
		self.logger.exception(f"{self._prefix}{message}", stacklevel=stacklevel + 1, **kwargs)


def getLogger(name: str) -> ArtLoggerAdapter:
	"""Get a logger that identifies an ART session in NVDA's shared log.

	:param name: The session name, usually the add-on ID.
	:returns: A logger that includes ``name`` in each message.
	"""
	return ArtLoggerAdapter(log, name)
