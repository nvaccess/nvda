# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""The root service the host exposes to core over the control connection."""

from typing import TYPE_CHECKING, Literal, override

import rpyc

from .._log import log
from ..transport import Service

if TYPE_CHECKING:
	from ..session.rootService import CoreRootService


@rpyc.service
class HostRootService(Service):
	"""The host's entry point, as seen from core.

	This is ART's own code, not the add-on's.
	Add-ons implement feature components; this service is the registry that hands them out.

	Each instance serves one control connection. Core can request an orderly shutdown
	through :meth:`shutdown`. Losing the connection also terminates the service.
	"""

	def __init__(self) -> None:
		"""Create the service.

		RPyC supplies the connection in :meth:`on_connect`.
		"""
		super().__init__()
		self._conn: rpyc.Connection | None = None
		self._shutdownError: Exception | None = None

	@override
	def on_connect(self, conn: rpyc.Connection) -> None:
		"""Record the connection so :attr:`coreRoot` can reach core.

		:param conn: The RPyC control connection for this host.
		"""
		super().on_connect(conn)
		self._conn = conn

	@override
	def on_disconnect(self, conn: rpyc.Connection) -> None:
		"""Release the connection and terminate the service when either end disconnects.

		After disconnection, :attr:`coreRoot` is unavailable. If :meth:`shutdown` has
		already terminated the service, calling :meth:`terminate` again has no effect.

		:param conn: The same control connection RPyC passed to :meth:`on_connect`.
		"""
		super().on_disconnect(conn)
		self._conn = None
		self.terminate()

	@property
	def coreRoot(self) -> CoreRootService:
		"""Core's root service, through which the host requests capabilities.

		If RPyC hasn't already cached the service, this makes a synchronous request to core.

		:raises RuntimeError: If the service has no control connection.
		:raises TimeoutError: If core does not return its root service in time.
		:raises EOFError: If the connection is lost during the lookup.
		"""
		if self._conn is None:
			raise RuntimeError("Host root service is not connected")
		return self._conn.root

	@Service.exposed
	def ping(self) -> Literal["pong"]:
		"""Check that the host can serve a request without invoking add-on code.

		:returns: ``"pong"``.
		:raises RuntimeError: If the service has already been terminated.
		"""
		return "pong"

	@Service.exposed
	def loadComponent(self, name: str) -> Service:
		"""Instantiate one of the add-on's feature components and expose it to core.

		:param name: Name of the feature component to load.
		:raises RuntimeError: If the service has already been terminated.
		:raises NotImplementedError: Component loading is not yet implemented.
		"""
		log.debug(f"Component load requested before components exist: {name!r}")
		raise NotImplementedError("Component loading arrives with the manifest and component registry")

	@Service.exposed
	def shutdown(self) -> None:
		"""Terminate the host's services and close the control connection to end the host event loop.

		Core sends this request asynchronously and waits for the host process to exit.
		Dependent services must finish their cleanup promptly, while the connection is still open.
		Core may forcibly terminate the host if it hasn't exited by the shutdown deadline.

		:raises RuntimeError: If the service has already been terminated.
		:raises Exception: If service termination fails, the error propagates after attempting
			to close the control connection.
		"""
		try:
			self.terminate()
		except Exception as e:
			self._shutdownError = e
			raise
		finally:
			# Closing the connection can call on_disconnect() before close() returns.
			# Clear our reference first so coreRoot cannot reuse the connection during teardown.
			conn, self._conn = self._conn, None
			if conn is not None and not conn.closed:
				conn.close()
