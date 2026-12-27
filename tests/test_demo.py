import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import FakeSession
from qtpy import QtCore, QtWidgets

ROOT = Path(__file__).parent.parent

needs_posix = pytest.mark.skipif(sys.platform == 'win32', reason='needs POSIX')

START = '''
import signal
import sys

state, *paths = sys.argv[1:]
sys.path[:0] = paths
sys.argv = ['demo.py']
# The parent process may ignore Ctrl+C, and child processes inherit that
signal.signal(signal.SIGINT, signal.default_int_handler)

import demo
from aqterm.shellsession import ShellClientSession
'''

# Run the demo with a fake session
FAKE_SESSION = START + '''
import asyncio
from conftest import FakeSession


async def create_session(**kw):
    print("ready", flush=True)
    if state == "connecting":
        # The server never answers
        await asyncio.Event().wait()
    return FakeSession()

ShellClientSession.create_session = create_session
demo.main()
'''

# Run the demo with two real shells, and print their process ids
REAL_SHELLS = START + '''
from qtpy import QtCore, QtWidgets

create_session = ShellClientSession.create_session
pids = []


def open_second_terminal():
    for window in QtWidgets.QApplication.topLevelWidgets():
        if isinstance(window, demo.MainWindow):
            window.terminals.createNewTerminal()


async def create_and_print(**kw):
    session = await create_session(**kw)
    pids.append(session._process.pid)
    if len(pids) == 1:
        QtCore.QTimer.singleShot(0, open_second_terminal)
    else:
        print(*pids, flush=True)
        if state == "close":
            QtCore.QTimer.singleShot(500, QtWidgets.QApplication.closeAllWindows)
    return session

ShellClientSession.create_session = create_and_print
demo.main()
'''


@contextlib.contextmanager
def run_demo(script, state):
    process = subprocess.Popen(
        [sys.executable, '-c', script, state, str(ROOT), str(ROOT / 'tests')],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'})
    try:
        yield process
    finally:
        process.kill()
        process.communicate()


def interrupt(process):
    # Let the demo become idle. While it is busy, Python handles signals anyway.
    time.sleep(0.5)
    process.send_signal(signal.SIGINT)


def check_clean_exit(process):
    errors = process.communicate(timeout=5)[1]
    assert 'Traceback' not in errors
    assert process.returncode == 0


@needs_posix
@pytest.mark.parametrize('state', ['connected', 'connecting'])
def test_interrupt_closes_an_idle_demo(state):
    with run_demo(FAKE_SESSION, state) as process:
        assert process.stdout.readline() == 'ready\n'
        interrupt(process)
        check_clean_exit(process)


def is_running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@needs_posix
@pytest.mark.parametrize('state', ['close', 'interrupt'])
def test_quitting_ends_the_shells(shell_home, state):
    with run_demo(REAL_SHELLS, state) as process:
        pids = [int(pid) for pid in process.stdout.readline().split()]
        assert len(pids) == 2
        if state == 'interrupt':
            interrupt(process)
        check_clean_exit(process)
    deadline = time.monotonic() + 5
    while any(is_running(pid) for pid in pids):
        assert time.monotonic() < deadline, 'A shell is still running'
        time.sleep(0.01)


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    import demo
    return demo


@pytest.fixture
def created(monkeypatch):
    """The sessions that the demo created, as pairs of the kind and the arguments."""
    from aqterm.asyncsshsession import SSHClientSession
    from aqterm.shellsession import ShellClientSession
    created = []

    def replace(cls, kind):
        async def create_session(**kw):
            created.append((kind, kw))
            return ClosingSession()
        monkeypatch.setattr(cls, 'create_session', create_session)

    replace(ShellClientSession, 'shell')
    replace(SSHClientSession, 'ssh')
    return created


def run_main(demo, monkeypatch, created, *args):
    """Run the demo until it has opened a terminal, and return its application."""
    applications = []

    def create_application(argv):
        # The tests share one application, because Qt allows only one
        applications.append(argv)
        app = QtWidgets.QApplication.instance()
        timer.timeout.connect(lambda: created and app.quit())
        timer.start(10)
        return app

    timer = QtCore.QTimer()
    monkeypatch.setattr(sys, 'argv', ['demo.py', *args])
    monkeypatch.setattr(demo, 'create_application', create_application)
    demo.main()
    return applications[0]


@needs_posix
def test_local_shell_is_the_default(qapp, demo, created, monkeypatch):
    run_main(demo, monkeypatch, created)
    assert [kind for kind, _ in created] == ['shell']


def test_ssh_option(qapp, demo, created, monkeypatch):
    run_main(demo, monkeypatch, created, '--ssh', 'example.org')
    assert [(kind, kw['host']) for kind, kw in created] == [('ssh', 'example.org')]


def test_other_options_go_to_qt(qapp, demo, created, monkeypatch):
    argv = run_main(demo, monkeypatch, created, '-platform', 'offscreen', '--ssh', 'host',
                    '-style', 'fusion')
    assert argv == ['demo.py', '-platform', 'offscreen', '-style', 'fusion']


def test_window_icon(tabs):
    # A missing or broken file gives an empty image
    image = tabs.window().windowIcon().pixmap(64, 64).toImage()
    assert not image.isNull()
    assert image.pixelColor(32, 8).getRgb() == (0, 0, 0, 255)


def test_desktop_shows_the_window_icon():
    # Without its own ID, Qt uses the name of the executable, such as "python3". Desktops
    # then show the icon of any program that is registered with that name.
    code = '''
import sys
sys.path.insert(0, sys.argv[1])
import demo
print(demo.create_application(["demo.py"]).desktopFileName())
'''
    output = subprocess.run([sys.executable, '-c', code, str(ROOT)], capture_output=True,
                            text=True, check=True).stdout
    assert output == 'aqterm-demo\n'


def test_session_modules_are_imported_only_when_used():
    # Windows has no local shells, and a local shell needs no SSH library
    code = '''
import sys
sys.path.insert(0, sys.argv[1])
import demo
print([name for name in sys.modules if name.endswith("session") and "aqterm" in name])
'''
    output = subprocess.run([sys.executable, '-c', code, str(ROOT)], capture_output=True,
                            text=True, check=True).stdout
    assert output == '[]\n'


class ClosingSession(FakeSession):
    """A session that ends as soon as it is closed."""

    def close(self):
        super().close()
        self.sessionClosed.emit(None)


@pytest.fixture
def tabs(qapp, demo, created):
    async def open_tabs(tabs):
        for _ in range(3):
            await tabs.createNewTerminal()

    window = demo.MainWindow(ssh_host='test')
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
