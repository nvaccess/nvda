# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for the ``_art.transport`` package (the rpyc-over-pipes transport core)."""

import unittest
from typing import TYPE_CHECKING, override

import rpyc
from _art.transport import Connection, PipeStream, Service

if TYPE_CHECKING:
	from collections.abc import Callable


@rpyc.service
class _ChildService(Service):
	@Service.exposed
	def ping(self) -> str:
		return "pong"


@rpyc.service
class _EchoService(Service):
	def __init__(self) -> None:
		super().__init__()
		self.children: list[_ChildService] = []
		self.notExposedValue = "secret"

	@Service.exposed
	def echo[T](self, value: T) -> T:
		return value

	@Service.exposed
	def applyCallback[V, R](self, callback: Callable[[V], R], value: V) -> R:
		# The callback lives in the peer; invoking it round-trips back over the connection.
		return callback(value)

	@Service.exposed
	def makeChild(self) -> _ChildService:
		child = _ChildService()
		self.children.append(child)
		return child

	def notExposedMethod(self) -> str:
		return "should not be reachable"


class TestArtTransport(unittest.TestCase):
	"""Exercise the transport over an in-process duplex pipe pair."""

	@override
	def setUp(self) -> None:
		serverStream, clientStream = PipeStream.create_pair()
		self.serverService = _EchoService()
		self.serverConn = Connection(serverStream, self.serverService, name="test server")
		self.clientConn = Connection(clientStream, None, name="test client")
		self.serverConn.bgEventLoop(daemon=True)
		self.clientConn.bgEventLoop(daemon=True)
		self.remote = self.clientConn.remoteService

	@override
	def tearDown(self) -> None:
		self.clientConn.close()
		self.serverConn.close()

	def test_roundTrip(self) -> None:
		"""An exposed method called across the boundary returns its result."""
		self.assertEqual(self.remote.echo("hello"), "hello")
		self.assertEqual(self.remote.echo(42), 42)

	def test_bidirectionalCallback(self) -> None:
		"""A callable passed to the peer can be invoked back across the connection."""
		result = self.remote.applyCallback(lambda x: x * 2, 21)
		self.assertEqual(result, 42)

	def test_nonExposedAttributesAreBlocked(self) -> None:
		"""Only ``@Service.exposed`` members are reachable from the peer."""
		with self.assertRaises(AttributeError):
			self.remote.notExposedMethod()
		with self.assertRaises(AttributeError):
			_ = self.remote.notExposedValue

	def test_terminatedServiceRefusesCalls(self) -> None:
		"""Calls on a terminated service raise (and the exception deserializes)."""
		self.assertEqual(self.remote.echo("alive"), "alive")
		self.serverService.terminate()
		with self.assertRaises(RuntimeError):
			self.remote.echo("dead")

	def test_dependantServiceSharesLifetime(self) -> None:
		"""A service returned over the boundary is terminated with its parent."""
		childRef = self.remote.makeChild()
		self.assertEqual(childRef.ping(), "pong")
		child = self.serverService.children[0]
		self.assertFalse(child.terminated)
		self.serverService.terminate()
		self.assertTrue(child.terminated)
