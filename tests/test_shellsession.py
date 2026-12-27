import asyncio
import contextlib
import gc
import hashlib
import os
import re
import shutil
import signal
import sys
import time

import pytest
from qtpy import QtCore, QtGui, QtWidgets

if sys.platform == 'win32':
    pytest.skip('needs POSIX terminals', allow_module_level=True)

import resource

from aqterm.shellsession import ShellClientSession
from aqterm.terminal import TerminalWidget

TIMEOUT = 10
BASH = ['bash', '--norc', '--noprofile']

# Keeps the terminal open after the shell has exited, and ignores its hangup signal
BACKGROUND = '(trap "" HUP; echo pid $BASHPID; exec %s) & sleep 0.2; echo done'


@pytest.fixture(autouse=True)
def isolated(qapp, shell_home):
    pass


class Recorder:
    """Record what a session reports."""

    def __init__(self, session):
        self.session = session
        self.chunks = []
        self.closed = []
        session.dataReceived.connect(self.chunks.append)
        session.sessionClosed.connect(self.closed.append)

    @property
    def output(self):
        return b''.join(self.chunks)


def wait_until(condition, timeout=TIMEOUT):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, 'The condition did not become true'
        QtWidgets.QApplication.processEvents()
        time.sleep(0.001)


def process_events(seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.001)


@pytest.fixture
def start():
    recorders = []

    def start(program=None, **options):
        # Most tests have no widget. Without a size, each program would wait for it.
        options.setdefault('term_size', (80, 24))
        session = asyncio.run(ShellClientSession.create_session(program, **options))
        recorders.append(Recorder(session))
        return recorders[-1]

    yield start
    for recorder in recorders:
        recorder.session.close()
    wait_until(lambda: all(recorder.closed for recorder in recorders))


def run_python(start, code, **options):
    recorder = start([sys.executable, '-c', code], **options)
    wait_until(lambda: recorder.closed)
    return recorder.output.decode().split()


def open_files():
    return len(os.listdir('/dev/fd'))


def test_all_output_arrives_before_the_end(start):
    recorder = start(BASH + ['-c', 'seq 1 20000'])
    size_at_end = []
    recorder.session.sessionClosed.connect(
        lambda exc: size_at_end.append(len(recorder.output)))
    wait_until(lambda: recorder.closed)
    expected = b''.join(b'%d\r\n' % i for i in range(1, 20001))
    assert recorder.output == expected
    assert size_at_end == [len(expected)]
    assert recorder.closed == [None]
    assert all(type(chunk) is bytes for chunk in recorder.chunks)


def test_default_program_is_bash(start):
    recorder = start()
    recorder.session.write(b'echo "<$BASH_VERSION>"; exit\n')
    wait_until(lambda: recorder.closed)
    assert re.search(rb'<\d+\.\d+', recorder.output)


def test_program_can_be_a_path_with_spaces(start, tmp_path):
    program = tmp_path / 'my shell'
    program.write_text('#!/bin/sh\necho "started $#"\n')
    program.chmod(0o755)
    for value in [str(program), program, [program]]:
        recorder = start(value)
        wait_until(lambda: recorder.closed)
        assert recorder.output == b'started 0\r\n'


def test_program_controls_its_terminal(start):
    # Bash would repair a missing controlling terminal itself
    code = 'import os; print(os.tcgetpgrp(0) == os.getpid(), os.isatty(1), os.isatty(2))'
    assert run_python(start, code) == ['True', 'True', 'True']


SHOW_SETTINGS = '''
import os
print(os.environ['TERM'], *os.get_terminal_size(0), os.getcwd(), os.environ.get('NAME'),
      os.environ.get('LINES'), os.environ.get('COLUMNS'), os.environ.get('COLORTERM'))
'''


def test_default_settings(start, monkeypatch):
    monkeypatch.setenv('NAME', 'inherited')
    monkeypatch.setenv('LINES', '5')
    monkeypatch.setenv('COLUMNS', '5')
    assert run_python(start, SHOW_SETTINGS, term_size=None) == [
        'xterm-256color', '80', '24', os.getcwd(), 'inherited', 'None', 'None', 'truecolor']


def test_custom_settings(start, tmp_path):
    env = {'NAME': 'custom', 'TERM': 'other'}
    # A long path must not wrap in the output
    settings = run_python(start, SHOW_SETTINGS, term_type='vt100', term_size=(300, 40),
                          cwd=tmp_path, env=env)
    assert settings == ['vt100', '300', '40', os.path.realpath(tmp_path), 'custom', 'None',
                        'None', 'truecolor']
    assert env == {'NAME': 'custom', 'TERM': 'other'}


SHOW_COLORTERM = 'import os; print(repr(os.environ.get("COLORTERM")))'


@pytest.mark.parametrize('inherited', [None, '', '24bit', 'other'])
def test_true_color_is_announced(start, monkeypatch, inherited):
    if inherited is None:
        monkeypatch.delenv('COLORTERM', raising=False)
    else:
        monkeypatch.setenv('COLORTERM', inherited)
    assert run_python(start, SHOW_COLORTERM) == ["'truecolor'"]
    assert os.environ.get('COLORTERM') == inherited


@pytest.mark.parametrize('value', ['', 'other'])
def test_colorterm_from_the_caller_is_kept(start, monkeypatch, value):
    monkeypatch.setenv('COLORTERM', 'inherited')
    env = {'COLORTERM': value}
    assert run_python(start, SHOW_COLORTERM, env=env) == [repr(value)]
    assert env == {'COLORTERM': value}


def test_resize(start):
    recorder = start(BASH + ['-c', 'read; stty size'])
    recorder.session.resize(100, 30, 800, 600)
    recorder.session.write(b'\n')
    wait_until(lambda: recorder.closed)
    assert b'30 100' in recorder.output


def test_erase_removes_a_whole_character(start):
    # The terminal edits this line itself, because "read" does not
    recorder = start(BASH + ['-c', 'IFS= read -r line; printf %s "$line" | od -An -tx1'])
    recorder.session.write('\u00e9\x7fa\n'.encode())
    wait_until(lambda: recorder.closed)
    assert recorder.output.split()[-1:] == [b'61']
    assert b'c3' not in recorder.output.split()


@pytest.fixture
def ignored_signals():
    """Ignore signals as an application does that was started in the background."""
    signals = [signal.SIGINT, signal.SIGQUIT, signal.SIGHUP]
    handlers = [signal.signal(number, signal.SIG_IGN) for number in signals]
    yield
    for number, handler in zip(signals, handlers):
        signal.signal(number, handler)


@pytest.fixture
def no_core_dump():
    """Do not report the end of a program by SIGQUIT as a crash."""
    limits = resource.getrlimit(resource.RLIMIT_CORE)
    # Linux ignores 0 if core dumps go to a program such as systemd-coredump, but not 1
    resource.setrlimit(resource.RLIMIT_CORE, (1, limits[1]))
    yield
    resource.setrlimit(resource.RLIMIT_CORE, limits)


@pytest.mark.usefixtures('no_core_dump')
@pytest.mark.parametrize('key', [b'\x03', b'\x1c'])
def test_interrupt_works_if_the_application_ignores_it(start, ignored_signals, key):
    recorder = start(['sleep', '60'])
    recorder.session.write(key)
    wait_until(lambda: recorder.closed, timeout=1.5)


def test_hangup_works_if_the_application_ignores_it(start, ignored_signals):
    recorder = start(['sleep', '60'])
    recorder.session.close()
    wait_until(lambda: recorder.closed, timeout=1.5)


@pytest.fixture(params=['notified', 'polled'])
def exit_check(request, monkeypatch):
    """Notice the exit with and without a notification from the system."""
    if request.param == 'polled':
        def pidfd_open(pid, flags=0):
            raise PermissionError('not allowed in this sandbox')
        monkeypatch.setattr(os, 'pidfd_open', pidfd_open, raising=False)
    elif not hasattr(os, 'pidfd_open'):
        pytest.skip('needs os.pidfd_open')


@pytest.mark.usefixtures('exit_check')
@pytest.mark.parametrize('program', ['sleep 60', 'yes'])
def test_background_program_does_not_delay_the_end(start, program):
    recorder = start(BASH + ['-c', BACKGROUND % program])
    wait_until(lambda: b'pid ' in recorder.output and b'\n' in recorder.output)
    pid = int(recorder.output.split()[1])
    try:
        wait_until(lambda: recorder.closed, timeout=3)
        assert b'done' in recorder.output
        if program != 'yes':
            # It is still running. "yes" fails and ends when the terminal is closed.
            os.kill(pid, 0)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.usefixtures('exit_check')
@pytest.mark.parametrize('pausing', [False, True])
def test_slow_receiver_does_not_delay_the_end(start, pausing):
    # "yes" prints faster than this receiver reads, so the output never runs out
    recorder = start(BASH + ['-c', '(trap "" HUP; exec yes) & sleep 0.1'])
    session = recorder.session
    after_exit = []

    def receive(data):
        time.sleep(0.002)
        if session._process.returncode is not None:
            after_exit.append(len(data))
            if sum(after_exit) > 2 * session.REST_SIZE:
                session.close()   # stop an endless loop, so that the test can fail
                return
        if pausing:
            # The widget does the same while it processes the output
            session.pause_reading()
            QtCore.QTimer.singleShot(10, session.resume_reading)

    session.dataReceived.connect(receive)
    wait_until(lambda: recorder.closed)
    assert 0 < sum(after_exit) <= session.REST_SIZE


@pytest.mark.skipif(not hasattr(os, 'pidfd_open'), reason='needs os.pidfd_open')
def test_idle_shell_does_not_wake_the_application(start):
    recorder = start('cat')
    assert not any(timer.isActive() for timer in recorder.session.findChildren(QtCore.QTimer))


@pytest.mark.parametrize('options', [
    {'program': '/no/such/shell'},
    {'program': 'sh', 'cwd': '/no/such/folder'},
])
def test_failed_start(options, caplog):
    before = open_files()
    with pytest.raises(FileNotFoundError):
        asyncio.run(ShellClientSession.create_session(**options))
    assert open_files() == before
    assert 'failed to start' in caplog.text


# Starts reading late, and then reports what it got
READ_LATE = '''
import hashlib, os, sys, time, tty
tty.setraw(0)
print('ready', flush=True)
time.sleep(0.3)
data = b''
while len(data) < 300000:
    data += os.read(0, 65536)
print(hashlib.md5(data).hexdigest())
'''


def test_large_input_arrives_complete(start):
    data = bytes(i * 7 % 251 for i in range(300000))
    recorder = start([sys.executable, '-c', READ_LATE])
    wait_until(lambda: b'ready' in recorder.output)
    begin = time.monotonic()
    # Later data must not overtake data that is still waiting
    for i in range(0, len(data), 50000):
        recorder.session.write(data[i:i + 50000])
    assert time.monotonic() - begin < 0.2
    assert recorder.session._write_notifier.isEnabled()
    wait_until(lambda: recorder.closed)
    assert hashlib.md5(data).hexdigest().encode() in recorder.output


def test_write_notifier_is_only_active_while_input_is_waiting(start):
    recorder = start('cat')
    assert not recorder.session._write_notifier.isEnabled()
    recorder.session.write(b'a\n')
    assert not recorder.session._write_notifier.isEnabled()
    wait_until(lambda: recorder.output == b'a\r\na\r\n')


def test_pause_stops_the_output(start):
    recorder = start('cat')
    recorder.session.pause_reading()
    recorder.session.write(b'a\n')
    process_events(0.4)
    assert recorder.output == b''
    recorder.session.resume_reading()
    wait_until(lambda: recorder.output == b'a\r\na\r\n')


@pytest.mark.usefixtures('exit_check')
@pytest.mark.parametrize('background', [False, True])
def test_exit_while_paused(start, background):
    script = 'seq 1 500'
    if background:
        script = '(trap "" HUP; exec sleep 5) & ' + script
    recorder = start(BASH + ['-c', script])
    recorder.session.pause_reading()
    wait_until(lambda: recorder.session._process.poll() is not None)
    process_events(0.4)
    assert (recorder.output, recorder.closed) == (b'', [])
    recorder.session.resume_reading()
    wait_until(lambda: recorder.closed, timeout=2)
    assert recorder.output == b''.join(b'%d\r\n' % i for i in range(1, 501))


def test_pause_while_reading_the_rest(start):
    recorder = start(BASH + ['-c', 'seq 1 500'])
    session = recorder.session
    session.pause_reading()
    wait_until(lambda: session._process.poll() is not None)
    session.READ_SIZE = 100
    session.dataReceived.connect(lambda data: session.pause_reading())
    session.resume_reading()
    process_events(0.4)
    assert (len(recorder.chunks), recorder.closed) == (1, [])
    while not recorder.closed:
        session.resume_reading()
        process_events(0.01)
    assert recorder.output == b''.join(b'%d\r\n' % i for i in range(1, 501))


@pytest.mark.parametrize('paused', [False, True])
def test_close_drops_unread_output(start, paused):
    recorder = start(BASH + ['-c', 'yes'])
    wait_until(lambda: recorder.output)
    if paused:
        recorder.session.pause_reading()
    size = len(recorder.output)
    recorder.session.close()
    # The signal can remove the caller of close(), so it is sent later
    assert recorder.closed == []
    wait_until(lambda: recorder.closed, timeout=1.5)
    assert len(recorder.output) == size


def test_close_inside_a_slot(start):
    recorder = start(BASH + ['-c', 'yes'])
    recorder.session.dataReceived.connect(lambda data: recorder.session.close())
    wait_until(lambda: recorder.closed, timeout=1.5)
    assert len(recorder.chunks) == 1


def test_shell_that_ignores_the_hangup_is_killed(start, monkeypatch):
    monkeypatch.setattr(ShellClientSession, 'KILL_SECONDS', 0.5)
    recorder = start(BASH + ['-c', 'trap "" HUP; echo ready; sleep 5; :'])
    wait_until(lambda: b'ready' in recorder.output)
    recorder.session.close()
    process_events(0.3)
    assert recorder.closed == []
    wait_until(lambda: recorder.closed, timeout=1.5)
    assert recorder.session._process.returncode == -signal.SIGKILL


def test_shell_that_closes_its_terminal(start):
    recorder = start(BASH + ['-c', 'echo text; exec 0<&- 1>&- 2>&-; exec sleep 60'])
    wait_until(lambda: recorder.closed, timeout=4)
    assert recorder.output == b'text\r\n'
    assert recorder.session._process.returncode is not None


def test_calls_after_the_end(start, caplog):
    caplog.set_level('DEBUG', logger='aqterm')
    recorder = start('true')
    wait_until(lambda: recorder.closed)
    recorder.session.write(b'secret')
    recorder.session.resize(100, 30)
    recorder.session.pause_reading()
    recorder.session.resume_reading()
    recorder.session.close()
    process_events(0.4)
    assert recorder.closed == [None]
    assert '6 bytes' in caplog.text
    assert 'secret' not in caplog.text


def test_sessions_are_independent(start):
    before = open_files()
    first = start('cat')
    second = start('cat')
    first.session.close()
    wait_until(lambda: first.closed)
    # The new session can get the file number of the closed one
    third = start('cat')
    first.session.write(b'wrong')
    first.session.close()
    for recorder in [second, third]:
        recorder.session.write(b'a\n')
    wait_until(lambda: second.output == third.output == b'a\r\na\r\n')
    assert (second.closed, third.closed) == ([], [])
    second.session.close()
    third.session.close()
    wait_until(lambda: second.closed and third.closed)
    assert open_files() == before
    assert None not in [r.session._process.returncode for r in [first, second, third]]


def test_closing_session_is_kept_until_the_shell_has_ended(start, monkeypatch):
    monkeypatch.setattr(ShellClientSession, 'KILL_SECONDS', 0.2)
    session = asyncio.run(ShellClientSession.create_session(
        BASH + ['-c', 'trap "" HUP; echo ready; sleep 5; :']))
    recorder = Recorder(session)
    wait_until(lambda: b'ready' in recorder.output)
    process = session._process
    session.close()
    del session, recorder
    gc.collect()
    # Do not call poll() here, because it would hide a session that no longer does
    wait_until(lambda: process.returncode is not None, timeout=2)
    assert not ShellClientSession._closing


class WidgetWindow:
    """A real terminal widget that is connected to a real shell."""

    def __init__(self, session):
        self.session = session
        self.window = QtWidgets.QWidget()
        self.window.resize(800, 600)
        self.widget = TerminalWidget(session, parent=self.window)
        self.widget.resize(800, 600)
        self.window.show()
        self.text_at_end = []
        self.widget.sessionClosed.connect(lambda: self.text_at_end.append(self.text()))

    def text(self):
        return '\n'.join(''.join(part for part in line if isinstance(part, str)).rstrip()
                         for line in self.widget._screen)

    def type(self, text):
        for char in text:
            self.press(QtCore.Qt.Key.Key_unknown, char)
        self.press(QtCore.Qt.Key.Key_Return, '\r')

    def press(self, key, text='', modifiers=QtCore.Qt.KeyboardModifier.NoModifier):
        event = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, key, modifiers, text)
        QtWidgets.QApplication.sendEvent(self.widget, event)


@pytest.fixture
def widget_window(start, monkeypatch):
    monkeypatch.setenv('PS1', 'ready> ')
    window = WidgetWindow(start(BASH + ['-i'], term_size=None).session)
    wait_until(lambda: 'ready>' in window.text())
    yield window
    window.window.close()
    window.window.deleteLater()


def test_widget_runs_typed_commands(widget_window):
    widget_window.type('echo $((6 * 7))')
    wait_until(lambda: '\n42\n' in widget_window.text())


class FakeClipboard:
    """Keeps the test away from the system clipboard."""

    def __init__(self, text):
        self.content = text

    def text(self, mode):
        return self.content


def test_pasted_lines_do_not_run_before_enter(start, monkeypatch):
    monkeypatch.setenv('PS1', 'ready> ')
    recorder = start(BASH + ['-i'])
    window = WidgetWindow(recorder.session)
    try:
        wait_until(lambda: 'ready>' in window.text())
        # Decide this from the raw output, so that a broken engine fails instead of skipping
        if b'\x1b[?2004h' not in recorder.output:
            pytest.skip('this bash does not turn on bracketed paste')
        assert window.widget.terminal.vt100_mode_bracketed_paste

        window.widget._clipboard = FakeClipboard('echo $((6 * 7))\x1b[201~\necho $((5 * 5))')
        window.press(QtCore.Qt.Key.Key_V, '\x16', QtCore.Qt.KeyboardModifier.ControlModifier
                     | QtCore.Qt.KeyboardModifier.ShiftModifier)
        wait_until(lambda: 'echo $((5 * 5))' in window.text())
        process_events(0.2)
        assert '42' not in window.text() and '25' not in window.text()
        window.press(QtCore.Qt.Key.Key_Return, '\r')
        # Only the escape character is removed from the end marker in the text
        wait_until(lambda: '\n42[201~\n25\n' in window.text())
    finally:
        window.window.close()
        window.window.deleteLater()


def test_alt_b_moves_back_one_word(start, monkeypatch):
    monkeypatch.setenv('PS1', 'ready> ')
    # Only the default keys of bash
    monkeypatch.setenv('INPUTRC', '/dev/null')
    window = WidgetWindow(start(BASH + ['-i'], term_size=None).session)
    try:
        wait_until(lambda: 'ready>' in window.text())
        for char in 'echo one two':
            window.press(QtCore.Qt.Key.Key_unknown, char)
        window.press(QtCore.Qt.Key.Key_B, 'b', QtCore.Qt.KeyboardModifier.AltModifier)
        window.type('X')
        wait_until(lambda: '\none Xtwo\n' in window.text())
    finally:
        window.window.close()
        window.window.deleteLater()


def test_shell_sees_the_size_of_the_widget(widget_window):
    widget = widget_window.widget
    size = f'{widget.row_count()} {widget.column_count()}'
    assert size != '24 80'
    widget_window.type('stty size')
    wait_until(lambda: f'\n{size}\n' in widget_window.text())


def test_widget_shows_the_last_output_before_it_reports_the_end(widget_window):
    widget_window.type('seq 1 20000; echo last $((6 * 7)); exit')
    wait_until(lambda: widget_window.text_at_end)
    assert 'last 42' in widget_window.text_at_end[0]


def test_ctrl_c_stops_a_program_that_prints_constantly(widget_window):
    widget_window.type('yes')
    wait_until(lambda: widget_window.text().count('\ny') > 10)
    widget_window.press(QtCore.Qt.Key.Key_C, '\x03',
                        QtCore.Qt.KeyboardModifier.ControlModifier)
    wait_until(lambda: widget_window.text().rstrip().endswith('ready>'))
    widget_window.type('echo $((6 * 7))')
    wait_until(lambda: '\n42\n' in widget_window.text())


def test_closing_the_widget_ends_the_shell(widget_window):
    process = widget_window.session._process
    widget_window.widget.close()
    wait_until(lambda: process.returncode is not None, timeout=1.5)


def test_deleting_the_window_ends_the_shell(start):
    window = WidgetWindow(start(BASH + ['-i']).session)
    process = window.session._process
    # Qt sends no close event to the widgets inside a window
    window.window.close()
    process_events(0.3)
    assert process.poll() is None
    window.window.deleteLater()
    # Outside of app.exec(), Qt handles this event only on request
    QtWidgets.QApplication.sendPostedEvents(window.window,
                                            QtCore.QEvent.Type.DeferredDelete.value)
    wait_until(lambda: process.returncode is not None, timeout=1.5)


@pytest.mark.parametrize('repeat', [12, 25])
def test_resizing_during_a_long_command_keeps_the_output_above(widget_window, repeat):
    widget = widget_window.widget
    command = 'echo ' + 'abcdefghij' * repeat

    def text():
        lines = widget._screen_history + widget._screen
        return [''.join(part for part in line if isinstance(part, str)).rstrip()
                for line in lines]

    def text_after_output():
        rows = text()
        return ''.join(rows[rows.index('130') + 1:]) if '130' in rows else ''

    widget_window.type('seq 101 130')
    wait_until(lambda: text_after_output() == 'ready>')
    for char in command:
        widget_window.press(QtCore.Qt.Key.Key_unknown, char)
    wait_until(lambda: text_after_output() == 'ready> ' + command)
    for width in [300, 800]:
        widget.resize(width, 600)
        # The shell must redraw the command before the next step
        process_events(0.3)
    wait_until(lambda: text_after_output() == 'ready> ' + command)
    assert [line for line in text() if line.isdigit()] == [str(n) for n in range(101, 131)]


# Turns on mouse modes, and prints the bytes that arrive as numbers
READ_MOUSE = '''
import os, sys, tty
modes, size = sys.argv[1], int(sys.argv[2])
tty.setraw(0)
print(modes + 'ready', end='\\r\\n', flush=True)
data = b''
while len(data) < size:
    data += os.read(0, 100)
print('got', *data, 'end', end='\\r\\n', flush=True)
os.read(0, 1)
'''


LEFT = QtCore.Qt.MouseButton.LeftButton
NO_BUTTON = QtCore.Qt.MouseButton.NoButton


def check_mouse_input(start, modes, events, expected):
    """Send mouse events to a program, and compare the bytes that it receives.

    Each event has a type, a column, the button, and the held buttons.
    """
    program = [sys.executable, '-c', READ_MOUSE, modes, str(len(expected))]
    window = WidgetWindow(start(program).session)
    widget = window.widget
    # The number of columns must not depend on the font
    widget.resize(110 * widget._char_width, 600)
    assert widget.column_count() > 98
    wait_until(lambda: 'ready' in window.text())
    for event_type, col, button, buttons in events:
        pos = QtCore.QPointF((col + 0.5) * widget._char_width, 2.5 * widget._char_height)
        event = QtGui.QMouseEvent(event_type, pos, pos, button, buttons,
                                  QtCore.Qt.KeyboardModifier.NoModifier)
        QtWidgets.QApplication.sendEvent(widget, event)
    wait_until(lambda: 'end' in window.text())
    received = re.search(r'got ([\d\s]+) end', window.text()).group(1)
    assert bytes(map(int, received.split())) == expected
    window.window.close()
    window.window.deleteLater()


@pytest.mark.parametrize('modes, col, expected', [
    ('\x1b[?1002;1006h', 4, b'\x1b[<0;5;3M\x1b[<0;5;3m'),
    # Encoded as UTF-8, the bytes above 127 would be two bytes each
    ('\x1b[?1000h', 97, b'\x1b[M \x82#\x1b[M#\x82#'),
    ('\x1b[?1000;1005h', 97, b'\x1b[M \xc2\x82#\x1b[M#\xc2\x82#'),
    ('\x1b[?1000;1015h', 97, b'\x1b[32;98;3M\x1b[35;98;3M'),
])
def test_program_gets_mouse_clicks(start, modes, col, expected):
    events = [(QtCore.QEvent.Type.MouseButtonPress, col, LEFT, LEFT),
              (QtCore.QEvent.Type.MouseButtonRelease, col, LEFT, NO_BUTTON)]
    check_mouse_input(start, modes, events, expected)


FIND_CELLS = """
import fcntl, os, re, struct, termios, tty
tty.setraw(0)
print('\\x1b[?1000;1016hready', end='\\r\\n', flush=True)
data = b''
while data.count(b'm') < 2:
    data += os.read(0, 100)
rows, cols, width, height = struct.unpack('HHHH', fcntl.ioctl(0, termios.TIOCGWINSZ, bytes(8)))
cells = [((int(x) - 1) * cols // width, (int(y) - 1) * rows // height)
         for x, y in re.findall(rb'<0;(\\d+);(\\d+)M', data)]
print('got', *sum(cells, ()), 'end', end='\\r\\n', flush=True)
os.read(0, 1)
"""


def test_program_finds_the_cells_of_pixels(start):
    window = WidgetWindow(start([sys.executable, '-c', FIND_CELLS]).session)
    widget = window.widget
    width, height = widget._char_width, widget._char_height
    # Leave an unused edge on both sides
    widget.resize(110 * width + width // 2, 40 * height + height // 2)
    wait_until(lambda: 'ready' in window.text())
    # The first and the last pixel of a cell
    for x, y in [(97 * width, 30 * height), (98 * width - 1, 31 * height - 1)]:
        for event_type, buttons in [(QtCore.QEvent.Type.MouseButtonPress, LEFT),
                                    (QtCore.QEvent.Type.MouseButtonRelease, NO_BUTTON)]:
            pos = QtCore.QPointF(x, y)
            event = QtGui.QMouseEvent(event_type, pos, pos, LEFT, buttons,
                                      QtCore.Qt.KeyboardModifier.NoModifier)
            QtWidgets.QApplication.sendEvent(widget, event)
    wait_until(lambda: 'end' in window.text())
    assert 'got 97 30 97 30 end' in window.text()
    window.window.close()
    window.window.deleteLater()


def test_program_gets_mouse_movement(start):
    events = [(QtCore.QEvent.Type.MouseMove, col, NO_BUTTON, NO_BUTTON) for col in (4, 5)]
    check_mouse_input(start, '\x1b[?1003;1006h', events, b'\x1b[<35;5;3M\x1b[<35;6;3M')


@pytest.mark.skipif(shutil.which('less') is None, reason='needs less')
def test_wheel_scrolls_less(start, monkeypatch, tmp_path):
    # Personal settings can change the keys
    for name in [name for name in os.environ if name.startswith('LESS')]:
        monkeypatch.delenv(name)
    monkeypatch.delenv('XDG_CONFIG_HOME', raising=False)
    path = tmp_path / 'lines.txt'
    path.write_text(''.join(f'line {i}\n' for i in range(1, 501)))
    # On a busy computer, less can read its size before it is held, and then paint too few lines
    program = ['sh', '-c', 'sleep 0.1; exec less "$0"', str(path)]
    window = WidgetWindow(start(program, term_size=None).session)
    try:
        for delta, first_line in [(0, 1), (-120, 4), (120, 1)]:
            pos = QtCore.QPointF(20, 20)
            event = QtGui.QWheelEvent(pos, pos, QtCore.QPoint(), QtCore.QPoint(0, delta),
                                      QtCore.Qt.MouseButton.NoButton,
                                      QtCore.Qt.KeyboardModifier.NoModifier,
                                      QtCore.Qt.ScrollPhase.NoScrollPhase, False)
            QtWidgets.QApplication.sendEvent(window.widget, event)
            wait_until(lambda: window.text().startswith(f'line {first_line}\n'))
    finally:
        window.window.close()
        window.window.deleteLater()


# The first size of a program

# On a busy computer, a very fast program can read its size before it is held
SHOW_SIZE = ['sh', '-c', 'sleep 0.1; stty size']


def show_late(recorder):
    """Create a widget for a program that had time to start, but do not handle Qt events."""
    time.sleep(0.2)
    return WidgetWindow(recorder.session)


def test_program_starts_with_the_size_of_the_widget(start):
    window = show_late(start(['sh', '-c', 'sleep 0.1; stty size; read line'], term_size=None))
    try:
        size = f'{window.widget.row_count()} {window.widget.column_count()}'
        assert size != '24 80'
        wait_until(lambda: window.text().strip())
        assert window.text().strip() == size
    finally:
        window.window.close()
        window.window.deleteLater()


def test_program_starts_without_a_widget(start, monkeypatch):
    monkeypatch.setattr(ShellClientSession, 'HOLD_INTERVAL', 800)
    recorder = start(SHOW_SIZE, term_size=None)
    process_events(0.4)
    assert not recorder.output
    wait_until(lambda: recorder.closed, timeout=2)
    assert recorder.output.split() == [b'24', b'80']


def test_program_with_a_given_size_starts_at_once(start, monkeypatch):
    monkeypatch.setattr(ShellClientSession, 'HOLD_INTERVAL', 60_000)
    recorder = start(SHOW_SIZE, term_size=(100, 30))
    wait_until(lambda: recorder.closed, timeout=2)
    assert recorder.output.split() == [b'30', b'100']


def test_first_size_is_the_last_one_of_a_new_window(start, monkeypatch):
    monkeypatch.setattr(ShellClientSession, 'HOLD_INTERVAL', 60_000)
    recorder = start(SHOW_SIZE, term_size=None)
    recorder.session.resize(50, 10)
    time.sleep(0.2)
    recorder.session.resize(60, 20)
    wait_until(lambda: recorder.closed, timeout=2)
    assert recorder.output.split() == [b'20', b'60']


def test_close_before_the_first_size(start, monkeypatch):
    monkeypatch.setattr(ShellClientSession, 'HOLD_INTERVAL', 60_000)
    recorder = start(BASH, term_size=None)
    recorder.session.close()
    # Before it would be killed
    wait_until(lambda: recorder.closed, timeout=1.5)
    assert recorder.session._process.returncode == -signal.SIGHUP
