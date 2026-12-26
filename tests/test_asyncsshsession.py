import asyncio
import contextlib

import asyncssh
import pytest
from qtpy import QtCore, QtGui, QtWidgets

from aqterm.asyncsshsession import SSHClientSession
from aqterm.terminal import TerminalWidget

TIMEOUT = 10


class Server(asyncssh.SSHServer):
    """Accept any user, and record when the client's connection ends."""

    def __init__(self, closed):
        self.closed = closed

    def begin_auth(self, username):
        return False

    def connection_lost(self, exc):
        self.closed.set()


async def run_until_exit(process):
    """Echo input until the client sends "exit"."""
    # An exception here would end the connection and hide a client that leaves it open
    with contextlib.suppress(BrokenPipeError):
        process.stdout.write('ready\n')
        async for line in process.stdin:
            if line.strip() == 'exit':
                break
            process.stdout.write(line)
        process.exit(0)


@contextlib.asynccontextmanager
async def ssh_server(monkeypatch, server_factory=Server, **options):
    """Run a local server, and make asyncssh.connect() use it.

    Yields an event that is set when the client's connection has ended. The user's SSH
    configuration, keys, and agent are not used.
    """
    closed = asyncio.Event()
    options.setdefault('process_factory', run_until_exit)
    server = await asyncssh.listen(
        '127.0.0.1', 0, server_host_keys=[asyncssh.generate_private_key('ssh-ed25519')],
        server_factory=lambda: server_factory(closed), **options)
    port = server.sockets[0].getsockname()[1]
    connect = asyncssh.connect

    def connect_to_server(host):
        return connect('127.0.0.1', port, username='test', known_hosts=None, config=None,
                       client_keys=None, agent_path=None)

    monkeypatch.setattr(asyncssh, 'connect', connect_to_server)
    try:
        yield closed
    finally:
        server.close()
        await server.wait_closed()


def run(coroutine):
    asyncio.run(asyncio.wait_for(coroutine, TIMEOUT))


def closed_event(session):
    event = asyncio.Event()
    session.sessionClosed.connect(lambda exc: event.set())
    return event


def test_write_and_resize_while_closing(qapp, monkeypatch, caplog):
    caplog.set_level('DEBUG', logger='aqterm')

    async def scenario():
        async with ssh_server(monkeypatch):
            session = await SSHClientSession.create_session(host='test')
            session_closed = closed_event(session)
            session.close()
            session.write(b'secret')
            session.resize(100, 30)
            await session_closed.wait()
            session.write(b'secret')
            session.resize(100, 30)
            session.close()

    run(scenario())
    assert '6 bytes' in caplog.text
    assert 'secret' not in caplog.text


def test_local_close_ends_connection(qapp, monkeypatch):
    async def scenario():
        async with ssh_server(monkeypatch) as connection_closed:
            session = await SSHClientSession.create_session(host='test')
            session_closed = closed_event(session)
            session.close()
            await session_closed.wait()
            await connection_closed.wait()

    run(scenario())


def test_remote_exit_ends_connection(qapp, monkeypatch):
    async def scenario():
        async with ssh_server(monkeypatch) as connection_closed:
            session = await SSHClientSession.create_session(host='test')
            session_closed = closed_event(session)
            session.write(b'exit\n')
            await session_closed.wait()
            await connection_closed.wait()

    run(scenario())


def test_window_limits_the_waiting_output(qapp, monkeypatch):
    async def scenario():
        async with ssh_server(monkeypatch):
            session = await SSHClientSession.create_session(host='test')
            assert session._chan.get_recv_window() == 128 * 1024
            session.close()

    run(scenario())


@pytest.mark.parametrize('options, expected', [
    ({}, 'xterm-256color'),
    ({'term_type': 'vt100'}, 'vt100'),
])
def test_terminal_type(qapp, monkeypatch, options, expected):
    received = []

    def record_terminal_type(process):
        received.append(process.get_terminal_type())
        process.exit(0)

    async def scenario():
        async with ssh_server(monkeypatch,
                              process_factory=record_terminal_type) as connection_closed:
            await SSHClientSession.create_session(host='test', **options)
            await connection_closed.wait()

    run(scenario())
    assert received == [expected]


OUTPUT = 'x' * 100000


async def print_and_exit(process):
    """Print a lot of text after a line of input, then exit."""
    await process.stdin.readline()
    process.stdout.write(OUTPUT)
    process.exit(0)


def test_output_waits_while_reading_is_paused(qapp, monkeypatch):
    events = []

    async def scenario():
        # The line editor would add its own output
        async with ssh_server(monkeypatch, process_factory=print_and_exit,
                              line_editor=False):
            session = await SSHClientSession.create_session(host='test')
            session_closed = closed_event(session)
            session.dataReceived.connect(events.append)
            session.sessionClosed.connect(events.append)
            session.pause_reading()
            session.write(b'\n')
            # The channel reports that it is closing when the shell has exited
            while not session._chan.is_closing():
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert events == []
            session.resume_reading()
            await session_closed.wait()

    run(scenario())
    assert b''.join(events[:-1]) == OUTPUT.encode()
    assert events[-1] is None


def test_paused_session_can_be_closed(qapp, monkeypatch):
    async def scenario():
        async with ssh_server(monkeypatch) as connection_closed:
            session = await SSHClientSession.create_session(host='test')
            session_closed = closed_event(session)
            session.pause_reading()
            session.close()
            await session_closed.wait()
            await connection_closed.wait()

    run(scenario())


def test_deleting_the_widget_ends_connection(qapp, monkeypatch):
    async def scenario():
        async with ssh_server(monkeypatch) as connection_closed:
            session = await SSHClientSession.create_session(host='test')
            session_closed = closed_event(session)
            window = QtWidgets.QWidget()
            TerminalWidget(session, parent=window)
            window.deleteLater()
            QtWidgets.QApplication.sendPostedEvents(
                window, QtCore.QEvent.Type.DeferredDelete.value)
            # Let the widget's timer run, because asyncio does not process Qt events here
            while not session_closed.is_set():
                qapp.processEvents()
                await asyncio.sleep(0.001)
            await connection_closed.wait()

    run(scenario())


async def write_small_chunks(process):
    """Print many short lines, then report the next key and exit."""
    while True:
        try:
            await process.stdin.readline()
            break
        except asyncssh.TerminalSizeChanged:
            pass
    for i in range(3000):
        process.stdout.write('line %d\r\n' % i)
    key = await process.stdin.read(1)
    process.stdout.write('key %r' % key)
    process.exit(0)


def test_widget_handles_keys_during_many_small_writes(qapp, monkeypatch):
    received = []
    closed = []

    async def scenario(window):
        async with ssh_server(monkeypatch, process_factory=write_small_chunks,
                              line_editor=False):
            session = await SSHClientSession.create_session(host='test')
            widget = TerminalWidget(session, parent=window)
            widget.resize(800, 600)
            widget.show()
            session.dataReceived.connect(received.append)
            widget.sessionClosed.connect(lambda: closed.append(True))
            session.write(b'\n')

            waiting_after_key = None
            while not closed:
                # Run asyncio and Qt in turns, because the test has no combined event loop
                await asyncio.sleep(0)
                if widget._waiting and waiting_after_key is None:
                    event = QtGui.QKeyEvent(
                        QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_C,
                        QtCore.Qt.KeyboardModifier.ControlModifier, '\x03')
                    QtWidgets.QApplication.postEvent(widget, event)
                    QtWidgets.QApplication.processEvents()
                    waiting_after_key = widget._waiting_size
                assert waiting_after_key is not None or len(received) < 3000
                QtWidgets.QApplication.processEvents()
            assert waiting_after_key
            return ''.join(item for line in widget._screen for item in line
                           if isinstance(item, str))

    window = QtWidgets.QWidget()
    window.resize(1000, 800)
    window.show()
    try:
        text = asyncio.run(asyncio.wait_for(scenario(window), TIMEOUT))
    finally:
        window.close()
        window.deleteLater()
    assert 'line 2999' in text
    assert "key '\\x03'" in text


class SessionRefusingServer(Server):
    def session_requested(self):
        return False


class PtyRefusingSession(asyncssh.SSHServerSession):
    def pty_requested(self, term_type, term_size, term_modes):
        return False


class PtyRefusingServer(Server):
    def session_requested(self):
        return PtyRefusingSession()


@pytest.mark.parametrize('server_factory', [SessionRefusingServer, PtyRefusingServer])
def test_refused_session_ends_connection(qapp, monkeypatch, server_factory):
    async def scenario():
        async with ssh_server(monkeypatch, server_factory,
                              process_factory=None) as connection_closed:
            with pytest.raises(asyncssh.ChannelOpenError):
                await SSHClientSession.create_session(host='test')
            await connection_closed.wait()

    run(scenario())


def test_refused_pty_reports_closed_session(qapp, monkeypatch):
    reported = []

    class Session(SSHClientSession):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.sessionClosed.connect(reported.append)

    async def scenario():
        async with ssh_server(monkeypatch, PtyRefusingServer,
                              process_factory=None) as connection_closed:
            with pytest.raises(asyncssh.ChannelOpenError):
                await Session.create_session(host='test')
            await connection_closed.wait()

    run(scenario())
    assert len(reported) == 1
