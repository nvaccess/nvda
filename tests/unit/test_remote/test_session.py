# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Unit tests for Remote Access sessions."""

import unittest
from unittest import mock

from _remoteClient.protocol import RemoteMessageType
from _remoteClient.serializer import JSONSerializer
from _remoteClient.session import LeaderSession
from _remoteClient.transport import RelayTransport


class TestLeaderSession(unittest.TestCase):
	def test_brailleInfoFromAnotherLeaderIsNotAnswered(self) -> None:
		transport = RelayTransport(address=("localhost", 0), serializer=JSONSerializer())
		transport.send = mock.Mock()
		# Kept, as the transport only holds weak references to its handlers.
		self.session = LeaderSession(localMachine=mock.Mock(), transport=transport)
		data = transport.serializer.serialize(
			type=RemoteMessageType.SET_BRAILLE_INFO,
			name="noBraille",
			numCells=0,
			origin=2,
		)

		with mock.patch("wx.CallAfter", lambda func, *args, **kwargs: func(*args, **kwargs)):
			transport.parse(data)

		transport.send.assert_not_called()
