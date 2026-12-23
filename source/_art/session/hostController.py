# A part of NonVisual Desktop Access (NVDA)
# Copyright (C) 2026 NV Access Limited
# This file may be used under the terms of the GNU General Public License, version 2 or later, as modified by the NVDA license.
# For full terms and any additional permissions, see the NVDA license file: https://github.com/nvaccess/nvda/blob/master/copying.txt

"""
The seam at which ART's dependency on a real process is injected.

A :class:`HostController` starts a host, manufactures its wire ends, reports on its liveness, and
tears it down.
It controls the host process, not the add-on running inside it.

The abstraction is provided primarily to facilitate testing;
a live copy of NVDA should use :class:`SubprocessHostController`.

A thread-backed version for testing is provided at ``tests/unit/test_art/threadHostController.py``.
"""

import contextlib
import msvcrt
import os
import subprocess
import sys
import threading
from ctypes import WinError, byref
from ctypes.wintypes import HANDLE
from typing import IO, TYPE_CHECKING, Final, Protocol

import globalVars
import NVDAState
from winBindings.kernel32 import (
	DUPLICATE,
	GENERIC,
	PROCESS,
	CloseHandle,
	CreatePipe,
	DuplicateHandle,
	OpenProcess,
)

from .._winHandles import duplicateHandleForSelf, duplicateHandleIntoProcess
from ..transport import PipeStream
from .loggerAdapter import getLogger

if TYPE_CHECKING:
	from collections.abc import Sequence

	from rpyc.core.stream import Stream

	from .loggerAdapter import ArtLoggerAdapter

#: The module run to boot a host process.
_HOST_ENTRYPOINT_MODULE: Final[str] = "_art.host.entrypoint"

#: Buffer size in bytes for each pipe in a dependent connection, matching RPyC's default.
_PIPE_BUFFER_SIZE: Final[int] = 130000

#: CPython's Windows launcher sets this to its own path so the base interpreter can locate the venv.
_VENV_LAUNCHER_ENV: Final[str] = "__PYVENV_LAUNCHER__"


def interpreterCommand(*arguments: str) -> list[str]:
	"""Build a command that runs the host as a direct child of NVDA.

	In a Windows virtual environment, :data:`sys.executable` points to a launcher that starts the base interpreter in another process.
	NVDA would hold the launcher's process ID, and the launcher would keep copies of the host's pipe handles open.
	Starting the base interpreter directly lets NVDA duplicate handles into the host itself and detect when the host closes its pipes.

	:param arguments: Arguments to pass to the interpreter, in command line order.
	:returns: The path to the base interpreter followed by the supplied arguments.
		Use :func:`_interpreterEnvironment` to preserve the virtual environment when starting a process with this command.
	"""
	# CPython exposes the interpreter behind the Windows venv launcher via this private attribute.
	# It seems to be widely used and the only (good) way of getting what we want.
	return [sys._base_executable, *arguments]  # ty: ignore[missing-attribute]


def _interpreterEnvironment() -> dict[str, str] | None:
	"""Give the base interpreter the virtual environment information normally supplied by the launcher.

	:returns: A copy of the environment with the launcher path set, or ``None`` to inherit
		NVDA's environment unchanged when running outside a virtual environment.
	"""
	if sys.prefix == sys.base_prefix:
		return None
	return {**os.environ, _VENV_LAUNCHER_ENV: sys.executable}


class HostController[HostPipeEnd](Protocol):
	"""Manage an ART add-on's host.

	Generic over ``HostPipeEnd``, the type of the host's end of connections.
	"""

	@property
	def name(self) -> str:
		"""A stable name identifying the hosted workload, such as an add-on ID."""
		...

	def start(self) -> Stream:
		"""Start the host and return core's end of the control connection.

		A controller can only be started once.

		:returns: A stream for the caller to wrap in a :class:`~_art.transport.Connection`.
		:raises RuntimeError: If the host has already been started.
		:raises OSError: If starting the host or setting up its pipes fails.
		"""
		...

	@property
	def started(self) -> bool:
		"""Whether the host has been started, even if it has since exited."""
		...

	def poll(self) -> int | None:
		"""Check whether the host has finished, without blocking.

		:returns: The exit status, or ``None`` if the host is still running.
		:raises RuntimeError: If the host has not been started.
		"""
		...

	def wait(self, timeout: float | None = None) -> int | None:
		"""Wait for the host to finish.

		:param timeout: Seconds to wait, or ``None`` to wait indefinitely.
		:returns: The exit status, or ``None`` if the host was still running when ``timeout`` elapsed.
		:raises RuntimeError: If the host has not been started.
		"""
		...

	def terminate(self) -> None:
		"""Stop the host without relying on it to process a shutdown request.

		Safe to call before startup or after the host has exited.
		"""
		...

	def createPipePair(self) -> tuple[Stream, HostPipeEnd]:
		"""Create a pair of one-way pipes for a dependent connection to a running host.

		:returns: Core's stream and the corresponding pipe ends for the caller to pass to the host.
		:raises RuntimeError: If the host has not yet been started.
		:raises OSError: If the pipes or the host's handles cannot be created.
		"""
		...


class SubprocessHostController:
	"""Runs the host entry point in a real child process.

	The control connection is carried on the child's standard input and output,
	and its standard error is drained into NVDA's log.

	Selecting a pre-built host executable and sandboxing the host are future steps.
	For now, this runs the host via the interpreter,
	which requires NVDA to be running from source.
	"""

	def __init__(self, name: str, command: Sequence[str] | None = None) -> None:
		"""Initialize the host controller.

		The host is not started until :meth:`start` is called.

		:param name: A stable name for the hosted workload, usually the add-on ID.
			It identifies the host in log messages and thread names.
		:param command: The command line to launch, or ``None`` to run :mod:`_art.host.entrypoint`.
			Use :func:`interpreterCommand` for a custom Python host so it runs as a direct child of NVDA.
		"""
		self._name = name
		self._log = getLogger(name)
		self._command: list[str] = (
			list(command) if command is not None else interpreterCommand("-m", _HOST_ENTRYPOINT_MODULE)
		)
		self._process: subprocess.Popen[bytes] | None = None
		self._stderrThread: threading.Thread | None = None

	@property
	def name(self) -> str:
		"""The name identifying this host in the session's log messages and thread names."""
		return self._name

	def start(self) -> Stream:
		"""Launch the host process and return core's end of the control stream.

		NVDA must be running from source and this controller must be unused.

		:returns: A stream that reads from the host's standard output and writes to its standard input.
		:raises RuntimeError: If the host has already started, NVDA isn't running from source,
			the standard error reader cannot start or a control pipe is missing.
		:raises OSError: If launching the process or claiming the control pipes fails.
		"""
		if self._process is not None:
			raise RuntimeError("Host has already been started")
		if not NVDAState.isRunningAsSource():
			raise RuntimeError("The ART host can only be launched on the interpreter path")
		self._log.debug(f"Launching ART host: {subprocess.list2cmdline(self._command)}")
		self._process = subprocess.Popen(
			self._command,
			stdin=subprocess.PIPE,
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			# Running with the source directory as the working directory puts the _art package on
			# the host's import path, which is what makes ``-m`` resolve.
			cwd=globalVars.appDir,
			env=_interpreterEnvironment(),
			creationflags=subprocess.CREATE_NO_WINDOW,
		)
		# Start reading before waiting for any control traffic. Even a startup traceback
		# could fill the standard error pipe and prevent the host from reporting readiness.
		self._startStderrDrain()
		return claimProcessControlStream(self._process)

	def _startStderrDrain(self) -> None:
		"""Start a background thread to forward the host's standard error to NVDA's log.

		:raises AssertionError: If the process or its standard error pipe is missing.
		:raises RuntimeError: If the reader thread cannot start.
		"""
		assert self._process is not None and self._process.stderr is not None
		self._stderrThread = threading.Thread(
			target=self._drainStderr,
			args=(self._log, self._process.stderr),
			name=f"ART host stderr drain [{self._name}]",
			daemon=True,
		)
		self._stderrThread.start()

	@staticmethod
	def _drainStderr(logger: ArtLoggerAdapter, stderr: IO[bytes]) -> None:
		"""Log each non-blank line from the host's standard error as a warning.

		Runs until end-of-file.

		:param logger: The logger identifying the host that produced the output.
		:param stderr: Core's read end of the host's standard error pipe. Closed on exit.
		:raises OSError: If reading from the pipe fails.
		"""
		try:
			for line in stderr:
				text = line.decode("utf-8", errors="replace").rstrip()
				if text:
					logger.warning(text)
		finally:
			# We must close our end of the pipe, as an open but undrained pipe will hang the host if it fills the buffer.
			# After this, the host attempting to write to the pipe will fail, but not block.
			with contextlib.suppress(Exception):
				stderr.close()

	@property
	def started(self) -> bool:
		"""Whether the host process was created.

		Use :meth:`poll` to check whether the host process has exited.
		"""
		return self._process is not None

	def poll(self) -> int | None:
		"""Check whether the host process has exited, without blocking.

		:returns: The exit code of the process, or ``None`` if it is still alive.
		:raises RuntimeError: If the host has not been started.
		:raises OSError: If Windows cannot determine the process's exit status.
		"""
		if self._process is None:
			raise RuntimeError("Cannot poll a host that has not been started")
		return self._process.poll()

	def wait(self, timeout: float | None = None) -> int | None:
		"""Wait for the host process to exit.

		:param timeout: How long to wait, in seconds, or ``None`` to wait indefinitely.
		:returns: The exit code of the process, or ``None`` if the wait timed out.
		:raises RuntimeError: If the host has not been started.
		:raises OSError: If Windows cannot wait for the process or retrieve its exit code.
		"""
		if self._process is None:
			raise RuntimeError("Cannot wait on a host that has not been started")
		try:
			return self._process.wait(timeout)
		except subprocess.TimeoutExpired:
			return None

	def terminate(self) -> None:
		"""Forcibly terminate the host process and wait for it to exit.

		:raises OSError: If Windows cannot terminate the process or confirm its exit.
		"""
		if self._process is None or self._process.poll() is not None:
			return
		self._log.debug("Terminating ART host process")
		self._process.terminate()
		self._process.wait()

	def createPipePair(self) -> tuple[Stream, tuple[int, int]]:
		"""Create the pipes for a dependent connection to the running host.

		Windows handle values are local to a process. Create both pipes in core,
		then duplicate the host's ends into the host process so it can construct its own stream.
		The local copies of the host's ends are closed after duplication.

		:returns: Core's stream and a ``(read, write)`` pair of pipe handle values, valid in the host,
			for the caller to pass along.
		:raises RuntimeError: If the host process has never been started.
		:raises OSError: If opening the host process, creating a pipe or duplicating a handle fails.
		"""
		if self._process is None:
			raise RuntimeError("Cannot create a pipe pair before the host has started")
		targetProcess = OpenProcess(PROCESS.DUP_HANDLE, False, self._process.pid)
		if not targetProcess:
			raise WinError()
		hostRead: HANDLE | None = None
		try:
			# One pipe per direction, since an anonymous pipe is one-way.
			hostReadLocal, coreWrite, coreRead, hostWriteLocal = HANDLE(), HANDLE(), HANDLE(), HANDLE()
			openHandles: list[HANDLE] = []
			try:
				if not CreatePipe(byref(hostReadLocal), byref(coreWrite), None, _PIPE_BUFFER_SIZE):
					raise WinError()
				openHandles += hostReadLocal, coreWrite
				if not CreatePipe(byref(coreRead), byref(hostWriteLocal), None, _PIPE_BUFFER_SIZE):
					raise WinError()
				openHandles += coreRead, hostWriteLocal
				hostRead = duplicateHandleIntoProcess(hostReadLocal, GENERIC.READ, targetProcess)
				hostWrite = duplicateHandleIntoProcess(hostWriteLocal, GENERIC.WRITE, targetProcess)
			except Exception:
				for handle in openHandles:
					CloseHandle(handle)
				if hostRead is not None:
					# The host's read and write handles are not valid in this process, so we can't close them with ``CloseHandle``.
					# The ``DUPLICATE_CLOSE_SOURCE`` option to ``DuplicateHandle`` allows us to close another process's handle.
					#
					# Safety: we haven't passed ``hostRead`` to the host yet, so it can't be using it.
					# Failure to duplicate ``hostWriteLocal`` into the host process most likely means that the host process died,
					# in which case the call will fail since kernel handle values are process-specific,
					# and a dead process can't have a claim on any handles, so there's no risk of closing somebody else's handle.
					DuplicateHandle(
						targetProcess,
						hostRead,
						None,
						None,
						0,
						False,
						DUPLICATE.CLOSE_SOURCE,
					)
				raise
			# The host has its own copies now; ours would otherwise hold the pipes open,
			# so we would never see end-of-file when the host goes away.
			CloseHandle(hostReadLocal)
			CloseHandle(hostWriteLocal)
			# For type checking; part of the contract of CreatePipe.
			assert coreRead.value is not None
			assert coreWrite.value is not None
			# For type checking; part of the contract of DuplicateHandle.
			assert hostRead.value is not None
			assert hostWrite.value is not None
			return (
				# PipeStream takes ownership of the handles it's constructed with,
				# so closing them when done is its responsibility.
				PipeStream(coreRead.value, coreWrite.value),
				(hostRead.value, hostWrite.value),
			)
		finally:
			CloseHandle(targetProcess)


def claimProcessControlStream[T: str | bytes](process: subprocess.Popen[T]) -> PipeStream:
	"""Take sole ownership of a child's standard input and output as a control stream.

	Using ``PipeStream(process.stdout, process.stdin)`` sets up a double free:
	When closed, the file objects and the ``PipeStream`` both close the underlying handles, but neither is aware of the other's actions.
	Since handles are reused, this may result in an entirely unrelated handle being closed.
	Duplicating the handles for the stream and closing the file objects immediately leaves one owner of each.

	:param process: A child with both standard input and standard output piped and open.
		On success, the caller must use the returned stream for all further control traffic.
	:returns: Core's stream, which reads from the child's standard output and writes to its standard input.
	:raises RuntimeError: If either standard input or standard output was not piped.
	:raises ValueError: If either file object has already been closed.
	:raises OSError: If obtaining or duplicating a handle or closing a file object fails.
	"""
	stdout = process.stdout
	stdin = process.stdin
	if stdout is None or stdin is None:
		raise RuntimeError("The host process was not created with its standard streams piped")
	readHandle = duplicateHandleForSelf(msvcrt.get_osfhandle(stdout.fileno()))
	writeHandle = duplicateHandleForSelf(msvcrt.get_osfhandle(stdin.fileno()))
	stdout.close()
	stdin.close()
	return PipeStream(readHandle, writeHandle)
