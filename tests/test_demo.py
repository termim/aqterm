import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import FakeSession

ROOT = Path(__file__).parent.parent

# Run the demo with a fake session, so that it needs no SSH server
SCRIPT = '''
import asyncio
import signal
import sys

state, *paths = sys.argv[1:]
sys.path[:0] = paths
# The parent process may ignore Ctrl+C, and child processes inherit that
signal.signal(signal.SIGINT, signal.default_int_handler)

import demo
from conftest import FakeSession


async def create_session(**kw):
    print("ready", flush=True)
    if state == "connecting":
        # The server never answers
        await asyncio.Event().wait()
    return FakeSession()

demo.SSHClientSession.create_session = create_session
demo.main()
'''


@pytest.mark.skipif(sys.platform == 'win32', reason='needs POSIX signals')
@pytest.mark.parametrize('state', ['connected', 'connecting'])
def test_interrupt_closes_an_idle_demo(state):
    process = subprocess.Popen(
        [sys.executable, '-c', SCRIPT, state, str(ROOT), str(ROOT / 'tests')],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'})
    try:
        assert process.stdout.readline() == 'ready\n'
        # Let the demo become idle. While it is busy, Python handles signals anyway.
        time.sleep(0.5)
        process.send_signal(signal.SIGINT)
        errors = process.communicate(timeout=5)[1]
    finally:
        process.kill()
        process.communicate()
    assert 'Traceback' not in errors
    assert process.returncode == 0


class ClosingSession(FakeSession):
    """A session that ends as soon as it is closed."""

    def close(self):
        super().close()
        self.sessionClosed.emit(None)


@pytest.fixture
def tabs(qapp, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    import demo

    async def create_session(**kw):
        return ClosingSession()

    async def open_tabs(tabs):
        for _ in range(3):
            await tabs.createNewTerminal()

    monkeypatch.setattr(demo.SSHClientSession, 'create_session', create_session)
    window = demo.MainWindow()
    window.show()
    asyncio.run(open_tabs(window.terminals))
    yield window.terminals
    window.close()
    window.deleteLater()


def open_terminals(tabs):
    return [tabs.widget(i) for i in range(tabs.count())]


def test_closing_tabs_in_order_removes_the_right_ones(tabs):
    first, second, third = open_terminals(tabs)
    tabs.tabCloseRequested.emit(tabs.indexOf(first))
    assert open_terminals(tabs) == [second, third]
    tabs.tabCloseRequested.emit(tabs.indexOf(second))
    assert open_terminals(tabs) == [third]
    tabs.tabCloseRequested.emit(tabs.indexOf(third))
    assert open_terminals(tabs) == []


def test_closing_a_moved_tab_removes_the_right_one(tabs):
    first, second, third = open_terminals(tabs)
    tabs.tabBar().moveTab(0, 2)
    assert open_terminals(tabs) == [second, third, first]
    tabs.tabCloseRequested.emit(tabs.indexOf(first))
    assert open_terminals(tabs) == [second, third]


def test_shell_exit_in_a_background_tab_keeps_the_current_tab(tabs):
    first, second, third = open_terminals(tabs)
    tabs.setCurrentWidget(second)
    first.session.sessionClosed.emit(None)
    assert open_terminals(tabs) == [second, third]
    assert tabs.currentWidget() is second
    third.session.sessionClosed.emit(None)
    assert open_terminals(tabs) == [second]
    assert tabs.currentWidget() is second
