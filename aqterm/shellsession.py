import fcntl
import logging
import os
import pty
import signal
import struct
import subprocess
import termios
import time
from typing import Callable, ClassVar, Mapping, Optional, Sequence, Union

from qtpy import QtCore

logger = logging.getLogger(__name__)


def _set_size(fd: int, width: int, height: int, pixwidth: int = 0,
              pixheight: int = 0) -> None:
    size = struct.pack('HHHH', height, width, pixwidth, pixheight)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, size)


def _enable_utf8(fd: int) -> None:
    """Let Backspace remove whole characters in programs that do not edit their input."""
    attributes = termios.tcgetattr(fd)
    # Older Python versions lack the name. Linux and macOS use the same value.
    attributes[0] |= getattr(termios, 'IUTF8', 0x4000)
    termios.tcsetattr(fd, termios.TCSANOW, attributes)


def _prepare_child() -> None:
    # This runs in a forked process of an application that can have several threads. Do not
    # log or use locks here, because another thread may have held them during the fork.
    #
    # An ignored signal stays ignored in new programs, for example if the application was
    # started with nohup. Ctrl+C or closing the terminal would then have no effect.
    for number in (signal.SIGINT, signal.SIGQUIT, signal.SIGHUP):
        signal.signal(number, signal.SIG_DFL)
    # Without a controlling terminal, a program gets no signals from Ctrl+C
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class ShellClientSession(QtCore.QObject):
    """Run a shell, or any other program, in a terminal on this computer.

    It needs a running Qt event loop, and an operating system with POSIX terminals.
    """

    dataReceived = QtCore.Signal(object)
    sessionClosed = QtCore.Signal(object)

    READ_SIZE = 64 * 1024
    # After the shell has exited, a background program can still print. Read only this much.
    REST_SIZE = 64 * 1024
    # How often to check whether the shell has exited, in milliseconds, if the system cannot
    # report it. This matters only if a background program keeps the terminal open.
    # Otherwise, reading reports the end.
    CHECK_INTERVAL = 250
    CLOSING_CHECK_INTERVAL = 50
    # A shell that still runs this long after its terminal was closed is killed
    KILL_SECONDS = 2.0
    # A new program waits for its size at most this long, in milliseconds
    HOLD_INTERVAL = 300

    # Closing sessions, which must exist until their shells have ended. Their widgets can be
    # deleted earlier.
    _closing: ClassVar[set["ShellClientSession"]] = set()

    def __init__(self, fd: int, process: subprocess.Popen) -> None:
        super().__init__()
        self._fd: Optional[int] = fd   # None after the terminal has been closed
        self._process = process
        self._rest_size = self.REST_SIZE
        self._reading_paused = False
        self._kill_time = 0.0
        self._input = bytearray()   # not written yet

        self._read_notifier = self._create_notifier(
            fd, QtCore.QSocketNotifier.Type.Read, self._on_readable)
        # A terminal is writable most of the time, so this would fire constantly
        self._write_notifier = self._create_notifier(
            fd, QtCore.QSocketNotifier.Type.Write, self._write_input)
        self._write_notifier.setEnabled(False)

        self._hold_timer = QtCore.QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._release)

        self._check_timer = QtCore.QTimer(self)
        self._check_timer.timeout.connect(self._check_exit)

        self._exit_fd = self._open_exit_fd()
        self._exit_notifier: Optional[QtCore.QSocketNotifier] = None
        if self._exit_fd is None:
            self._check_timer.start(self.CHECK_INTERVAL)
        else:
            self._exit_notifier = self._create_notifier(
                self._exit_fd, QtCore.QSocketNotifier.Type.Read, self._check_exit)


    @classmethod
    async def create_session(cls, program: Union[str, os.PathLike, Sequence[str], None] = None,
                             term_type: Optional[str] = None,
                             term_size: Optional[tuple[int, int]] = None,
                             cwd: Union[str, os.PathLike, None] = None,
                             env: Optional[Mapping[str, str]] = None) -> "ShellClientSession":
        """Start a program, by default bash.

        program is a name or path, or a list with the program and its arguments. env
        replaces the environment of the application.

        COLORTERM is set to truecolor, so that programs use 24-bit colors. To change this,
        set COLORTERM in env.

        Without term_size, the program is held until the first call of resize(), but only for
        a short time. A TerminalWidget calls it when it is shown.

        Connect to the signals before the next await, for example by creating the
        TerminalWidget. Output that arrives earlier is lost.
        """
        if isinstance(program, (str, os.PathLike)):
            args = [os.fspath(program)]
        else:
            args = [os.fspath(arg) for arg in program or ['bash']]
        term_type = term_type or 'xterm-256color'
        child_env = dict(os.environ if env is None else env)
        child_env['TERM'] = term_type
        if env is None or 'COLORTERM' not in env:
            # An inherited value describes the terminal that started the application
            child_env['COLORTERM'] = 'truecolor'
        # Programs would prefer these to the real size
        child_env.pop('LINES', None)
        child_env.pop('COLUMNS', None)
        width, height = term_size or (80, 24)

        fd, child_fd = pty.openpty()
        try:
            _set_size(fd, width, height)
            _enable_utf8(child_fd)
            os.set_blocking(fd, False)
            process = subprocess.Popen(
                args, stdin=child_fd, stdout=child_fd, stderr=child_fd, cwd=cwd,
                env=child_env, start_new_session=True, preexec_fn=_prepare_child)
        except Exception as exc:
            logger.error('Shell %s failed to start: %s', args[0], exc)
            os.close(fd)
            raise
        finally:
            os.close(child_fd)
        logger.debug('Shell %s started, process %d, size %dx%d, terminal type %s, '
                     'COLORTERM %s', args[0], process.pid, width, height, term_type,
                     child_env['COLORTERM'])
        session = cls(fd, process)
        if term_size is None:
            session._hold()
        return session


    def _hold(self) -> None:
        """Stop the new program until its size is known.

        Otherwise, it can read the default size, and prepare the screen for it after the
        widget has its real size. vi then scrolls only the upper part of the screen.
        """
        logger.debug('Holding shell process %d until its size is known', self._process.pid)
        self._process.send_signal(signal.SIGSTOP)
        self._hold_timer.start(self.HOLD_INTERVAL)

    def _release(self) -> None:
        logger.debug('Continuing shell process %d', self._process.pid)
        self._process.send_signal(signal.SIGCONT)


    def _create_notifier(self, fd: int, event_type: QtCore.QSocketNotifier.Type,
                         slot: Callable[..., None]) -> QtCore.QSocketNotifier:
        # The type hints of PyQt6 do not include file descriptors
        notifier = QtCore.QSocketNotifier(fd, event_type, self)  # type: ignore[call-overload]
        notifier.activated.connect(slot)
        return notifier


    def _open_exit_fd(self) -> Optional[int]:
        """Return a file that becomes readable when the shell exits, or None."""
        # Only Linux has this
        if not hasattr(os, 'pidfd_open'):
            return None
        try:
            return os.pidfd_open(self._process.pid)
        except OSError as exc:
            # An old kernel or a sandbox can refuse it
            logger.debug('No exit notification, checking regularly: %s', exc)
            return None


    def _close_exit_fd(self) -> None:
        # The notifier would fire constantly after the exit
        if self._exit_notifier is not None:
            self._exit_notifier.setEnabled(False)
            self._exit_notifier = None
        if self._exit_fd is not None:
            os.close(self._exit_fd)
            self._exit_fd = None


    def _read(self, size: int) -> Optional[bytes]:
        """Return output, None if there is none now, or b'' if the terminal has ended."""
        assert self._fd is not None
        try:
            return os.read(self._fd, size)
        except BlockingIOError:
            return None
        except OSError:
            # Linux reports an error if no program uses the terminal any more
            return b''


    def _on_readable(self, *args) -> None:
        # An event can still arrive after the notifier was disabled
        if self._fd is None or self._reading_paused:
            return
        data = self._read(self.READ_SIZE)
        if data:
            self.dataReceived.emit(data)
        elif data is not None:
            self._close_terminal()


    def _read_rest(self) -> None:
        """Read what is left after the shell has exited, then close the terminal."""
        # A slot can close the session or pause reading
        while self._fd is not None and not self._reading_paused:
            size = min(self.READ_SIZE, self._rest_size)
            data = self._read(size) if size > 0 else None
            if not data:
                self._close_terminal()
                return
            self._rest_size -= len(data)
            self.dataReceived.emit(data)


    def _check_exit(self, *args) -> None:
        if self._process.poll() is None:
            if self._fd is None and time.monotonic() >= self._kill_time:
                logger.debug('Killing shell process %d', self._process.pid)
                self._process.kill()
            return
        self._close_exit_fd()
        self._read_rest()
        if self._fd is None:
            self._report_closed()


    def _close_terminal(self) -> None:
        """Close the terminal, which sends SIGHUP to the shell if it still runs."""
        if self._fd is None:
            return
        logger.debug('Closing the terminal of shell process %d, dropped %d bytes of input',
                     self._process.pid, len(self._input))
        self._closing.add(self)
        self._input.clear()
        self._read_notifier.setEnabled(False)
        self._write_notifier.setEnabled(False)
        # The system can use the same number for another file from now on
        os.close(self._fd)
        self._fd = None
        # A held program could not react to the hangup
        if self._hold_timer.isActive():
            self._hold_timer.stop()
            self._release()
        self._kill_time = time.monotonic() + self.KILL_SECONDS
        # The signal is sent from the timer, because it can remove the caller of close()
        self._check_timer.start(self.CLOSING_CHECK_INTERVAL)


    def _report_closed(self) -> None:
        self._check_timer.stop()
        self._closing.discard(self)
        logger.debug('Shell process %d ended, status %d', self._process.pid,
                     self._process.returncode)
        self.sessionClosed.emit(None)


    def write(self, data: bytes) -> None:
        if self._fd is None:
            logger.debug('Terminal is closed, dropped %d bytes', len(data))
            return
        self._input += data
        if not self._write_notifier.isEnabled():
            self._write_input()

    def _write_input(self, *args) -> None:
        """Write as much as the terminal takes, and the rest when it is ready again."""
        if self._fd is None:
            return
        try:
            del self._input[:os.write(self._fd, self._input)]
        except BlockingIOError:
            # The program does not read its input now
            pass
        except OSError as exc:
            logger.debug('Terminal is closing, dropped %d bytes: %s', len(self._input), exc)
            self._input.clear()
        self._write_notifier.setEnabled(bool(self._input))

    def resize(self, width: int, height: int, pixwidth: int = 0, pixheight: int = 0) -> None:
        if self._fd is not None:
            _set_size(self._fd, width, height, pixwidth, pixheight)
            if self._hold_timer.isActive():
                logger.debug('The first size of shell process %d is %dx%d', self._process.pid,
                             width, height)
                # Not now, because a new window can change its size several times at once
                self._hold_timer.start(0)

    def pause_reading(self) -> None:
        """Stop sending dataReceived until resume_reading() is called."""
        if self._fd is None:
            return
        logger.debug('Pausing shell process %d', self._process.pid)
        self._reading_paused = True
        self._read_notifier.setEnabled(False)

    def resume_reading(self) -> None:
        """Send dataReceived again."""
        if self._fd is None:
            return
        logger.debug('Resuming shell process %d', self._process.pid)
        self._reading_paused = False
        if self._process.returncode is None:
            self._read_notifier.setEnabled(True)
        else:
            # The notifier would ignore the limit for output after the exit. A background
            # program that prints constantly could then delay the end for a long time.
            logger.debug('Shell process %d has exited, reading the rest',
                         self._process.pid)
            self._read_rest()

    def close(self) -> None:
        """Close the terminal. sessionClosed is sent when the shell has ended."""
        self._close_terminal()
