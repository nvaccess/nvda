# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""Child program checking that inadvertant writes to stdout don't disrupt RPyC.

The control connection is carried on the host's standard input and output,
so a stray ``print`` could disrupt the RPyC protocol.
This program does so intentionally to check that the entry point's defence
of the control connection is sufficient to avoid accidental protocol breakage.

Run as a process by ``TestHostStandardStreams``.
Must run in its own process because ``ThreadHostController``
uses in-process streams to carry the control connection.
"""

import sys

from _art.host import entrypoint

runHost = entrypoint.run


def run(stream):
	assert "logHandler" not in sys.modules
	print("stray stdout that would otherwise corrupt the wire")
	runHost(stream)


entrypoint.run = run
sys.exit(entrypoint.main())
