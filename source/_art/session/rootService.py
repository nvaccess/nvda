# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""The root service core exposes to the host over the control connection."""

import threading
from typing import TYPE_CHECKING, Literal

import rpyc
from logHandler import log

from ..exceptions import PermissionNotGrantedError
from ..transport import Service

if TYPE_CHECKING:
	from collections.abc import Callable

	from .loggerAdapter import ArtLoggerAdapter


@rpyc.service
class CoreRootService(Service):
	"""The irreducible API core hands down to an add-on.

	This is the host's entry point into core, which it uses to report the outcome of launch,
	and the object through which an add-on asks for the capabilities it wants.
	"""

	def __init__(
		self,
		onReady: Callable[[str | None], None] | None = None,
		*,
		logger: ArtLoggerAdapter | None = None,
	) -> None:
		"""Create the service for one host's control connection.

		:param onReady: Optional callback to handle the first valid readiness signal.
			Receives ``None`` on success, or the host's explanation of a failed launch as a string.
			Called at most once, on the connection's serving thread, so it must not block.
		:param logger: The session's logger, or ``None`` to use NVDA's logger directly.
		"""
		super().__init__()
		self._log = logger if logger is not None else log
		self._onReady = onReady
		self._readinessLock = threading.Lock()
		self._readinessReported = False

	@Service.exposed
	def ping(self) -> Literal["pong"]:
		"""Report that core is serving requests.

		:returns: ``"pong"``.
		:raises RuntimeError: If the service has already been terminated.
		"""
		return "pong"

	@Service.exposed
	def _ready(self, failure: str | None = None) -> None:
		"""Report the host's first valid readiness signal to the session.

		The leading underscore marks this as part of ART's launch protocol.
		The add-on shares the host process and can also send this signal,
		so later signals must never change the outcome.

		:param failure: Why launch failed, or ``None`` if the host is ready to serve requests.
		:raises RuntimeError: If the service has already been terminated.
		:raises TypeError: If ``failure`` is neither ``None`` nor a plain string.
			A malformed signal does not count as the first signal.
		:raises Exception: If the callback raises. The signal still counts as received.
		"""
		# A str subclass would arrive as a remote reference. Keep only locally held text
		# so reporting the failure never requires a call back into a failing host.
		if failure is not None and type(failure) is not str:
			raise TypeError(f"Readiness failure must be a str or None, not {type(failure).__name__}")
		# Record receipt under the lock, then release it before calling into the session.
		# A concurrent signal must be ignored even while the first callback is still running.
		with self._readinessLock:
			if self._readinessReported:
				self._log.debugWarning("Ignoring repeated readiness signal from ART host")
				return
			self._readinessReported = True
		if self._onReady is not None:
			self._onReady(failure)

	@Service.exposed
	def requestCapability(self, name: str) -> Service:
		"""Request a capability, returning a handle to it if the permission is granted.

		:param name: Name of the capability being requested.
		:raises RuntimeError: If the service has already been terminated.
		:raises PermissionNotGrantedError: All requests are denied until the capability broker is available.
		"""
		self._log.debug(f"Capability requested before the broker exists: {name!r}")
		raise PermissionNotGrantedError(f"No capability named {name!r} has been granted")
