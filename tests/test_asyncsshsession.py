import asyncio
import contextlib

import asyncssh
import pytest

from aqterm.asyncsshsession import SSHClientSession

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
