# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""First-launch code of the ART host process.

Run as ``python -m _art.host.entrypoint``
with the control connection wired to the process's standard input and output.

The work is split in two so that the same boot path can be exercised without a process:

* :func:`run` is process-agnostic and takes a ready-made stream.
  Tests can run a host in a thread by passing it a control stream directly.
* :func:`main` is the process half, and does the standard stream manipulation that only makes sense when running in our own process.
  It takes over the process's standard streams and configures logging.
"""

import logging
import os
import sys
import traceback
from typing import TYPE_CHECKING, Final

import rpyc
from winBindings.kernel32 import CloseHandle

from .. import _HOST_MARKER_ENV
from .._winHandles import claimHandleFromDescriptor

if TYPE_CHECKING:
	from rpyc.core.stream import Stream

	from ..session.rootService import CoreRootService
	from ..transport import Connection
	from .rootService import HostRootService

#: Name of the host's end of the control connection, used in logging.
CONTROL_CONNECTION_NAME: Final[str] = "ART host control"
#: File descriptor of this process's standard input.
_STDIN_FD: Final[int] = 0
#: File descriptor of this process's standard output.
_STDOUT_FD: Final[int] = 1
#: File descriptor of this process's standard error.
_STDERR_FD: Final[int] = 2


def run(stream: Stream) -> None:
	"""Expose the host's root service, signal readiness, and serve core's requests.

	The event loop blocks the calling thread until shutdown or loss of the connection.
	Once the connection is established, this function initiates control stream closure on exit,
	even if signalling readiness fails.

	:param stream: The open stream to core, for the exclusive use of the control connection.
	:raises AttributeError: If core does not expose its readiness handler.
	:raises TimeoutError: If looking up core's root service or readiness handler times out.
	:raises EOFError: If the connection is lost while reporting readiness.
	:raises RuntimeError: If the connection needs a worker thread to close and it cannot start.
	"""
	# Import late to allow ``main`` to set the host marker first.
	from .._log import log
	from ..transport import Connection
	from .rootService import HostRootService

	service = HostRootService()
	conn = Connection(stream, service, name=CONTROL_CONNECTION_NAME)
	try:
		# Once the host loads add-on components, report any load failure here.
		_signalReadiness(conn)
		log.debug("ART host serving control connection")
		conn.eventLoop()
	finally:
		log.debug("ART host control connection closed")
		conn.close()
	shutdownError, service._shutdownError = service._shutdownError, None
	if shutdownError is not None:
		raise shutdownError


def _signalReadiness(conn: Connection[HostRootService, CoreRootService], failure: str | None = None) -> None:
	"""Tell core whether the host is ready to serve requests.

	This is a one-way, one-shot signal: core acts on the first valid signal only, and does not acknowledge receipt.
	Remote method lookup may block, but the call is made asynchronously, and this function does not wait for RPyC to signal receipt.

	:param conn: The open control connection to core.
	:param failure: A plain string explaining why core should abort launch, or ``None`` on success.
	:raises RuntimeError: If ``conn`` has already been closed.
	:raises AttributeError: If core does not expose its readiness handler.
	:raises TimeoutError: If looking up core's root service or readiness handler times out.
	:raises EOFError: If the connection is lost during lookup or delivery.
	"""
	rpyc.async_(conn.remoteService._ready)(failure)


def _redirectToDevNull(targetFd: int) -> None:
	"""Redirect an open descriptor to the null device.

	:param targetFd: Descriptor to redirect.
		Left open, but pointing at the null device.
	:raises OSError: If the null device cannot be opened, or ``targetFd`` cannot be redirected.
	"""
	devNullFd = os.open(os.devnull, os.O_RDWR)
	try:
		os.dup2(devNullFd, targetFd)
	finally:
		os.close(devNullFd)


def _redirectStandardStreams() -> None:
	"""Move this process's standard input and output off the descriptors carrying the control connection.

	The caller must first duplicate the descriptors for the control connection.

	Redirect both the descriptors and Python's streams so neither native nor Python code
	can consume or corrupt RPyC traffic. Standard input reads from the null device.
	Standard output goes to standard error, which NVDA logs, or to the null device
	if standard error is unavailable.

	:raises OSError: If the null device cannot be opened, or a descriptor cannot be redirected.
	"""
	# Make stdin point to the null device
	_redirectToDevNull(_STDIN_FD)
	sys.stdin = open(os.devnull)  # noqa: SIM115
	# make stdout point to stderr
	# The standard error descriptor and sys.stderr can be unavailable independently.
	try:
		os.dup2(_STDERR_FD, _STDOUT_FD)
	except OSError:
		# No usable standard error, so redirect to the null device instead
		_redirectToDevNull(_STDOUT_FD)
	sys.stdout = sys.stderr if sys.stderr is not None else open(os.devnull, "w")  # noqa: SIM115


def _claimControlStream() -> Stream:
	"""Create the control stream with exclusive use of standard input and output.

	The host marker must be set when this function is called.

	The control stream consists of a pair of anonymous pipes that the host process inherits as standard input and output.
	They carry framed rpyc traffic rather than text, and writing anything else to them will corrupt the connection.
	To avoid this, it must be the only user of the pipes from which it is created.

	To give the wire exclusive use of the pipes, we duplicate the original descriptors, then redirect the standard streams.
	We then obtain independent Windows handles to the duplicates, with which we construct the control stream.
	This lets it close the handles without the C runtime trying to close them again.

	:returns: The host's end of the control connection, which owns both pipe handles.
	:raises OSError: If the descriptors cannot be duplicated, redirected, or claimed.
		The host releases any private copies it acquired. Redirection of standard streams is not undone.
	"""
	# Import late: even transport.stream initializes the transport package and its logger.
	from ..transport import PipeStream

	readFd = -1
	writeFd = -1
	readHandle: int | None = None
	try:
		readFd = os.dup(_STDIN_FD)
		writeFd = os.dup(_STDOUT_FD)
		_redirectStandardStreams()
		# ``PipeStream`` closes the handles it is built from, so it has to be their sole owner:
		# leaving the descriptors open would hand the C runtime a second claim on them.
		readHandle = claimHandleFromDescriptor(readFd)
		readFd = -1
		writeHandle = claimHandleFromDescriptor(writeFd)
		writeFd = -1
	# Deliberately not ``except BaseException``:
	# a signal-delivered exception can land between a successful claim and resetting the variable to its sentinel,
	# at which point the descriptor has been closed, unbeknownst to us.
	# Closing it again could land on a recycled descriptor,
	# so leaking it is the safest option.
	except Exception:
		if readFd >= 0:
			os.close(readFd)
		if writeFd >= 0:
			os.close(writeFd)
		if readHandle is not None:
			CloseHandle(readHandle)
		raise
	return PipeStream(readHandle, writeHandle)


def _initializeLogging() -> None:
	"""Send this process's log output to standard error.

	Call once during startup. NVDA collects messages from the ``_art`` logger at ``DEBUG``
	and above by draining the host's standard error.

	:raises OSError: If standard error is unavailable and the null device cannot be opened.
	"""
	artLog = logging.getLogger("_art")
	artLog.setLevel(logging.DEBUG)
	handler = logging.StreamHandler(sys.stderr if sys.stderr is not None else open(os.devnull))  # noqa: SIM115
	handler.setFormatter(logging.Formatter("ART host: %(levelname)s - %(name)s - %(message)s"))
	artLog.addHandler(handler)


def main(argv: list[str] | None = None) -> int:
	"""Set up and run a dedicated ART host process.

	Core must supply the control pipes as standard input and output.
	This permanently redirects both streams and selects host logging for the process.

	:param argv: Command line arguments after the module name. Currently unused.
	:returns: Exit status ``0`` if :func:`run` returns normally, or ``1`` if claiming the control
		stream fails with an OS error or :func:`run` raises an exception.
	:raises OSError: If setting the host marker or initialising logging fails.
	"""
	# Mark this process as the host before any shared module is imported,
	# so shared code doesn't attempt to pull in core.
	os.environ[_HOST_MARKER_ENV] = "1"
	try:
		stream = _claimControlStream()
	except OSError as exc:
		# We don't have logging yet, so output directly to stderr, if it exists.
		if sys.stderr is not None:
			print("ART host could not claim its control stream", file=sys.stderr)
			traceback.print_exception(exc, file=sys.stderr)
		return 1
	_initializeLogging()
	# Import late because we needed to add the host marker first.
	from .._log import log

	try:
		run(stream)
	except Exception:  # noqa: BLE001
		log.exception("Unhandled exception in ART host")
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
