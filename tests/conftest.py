import os
import sys

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from qtpy import QtCore, QtWidgets


class FakeSession(QtCore.QObject):
    """Record the calls that the widget makes to its session."""

    dataReceived = QtCore.Signal(object)
    sessionClosed = QtCore.Signal(object)

    def __init__(self):
        super().__init__()
        self.written = []
        self.sizes = []
        self.pixel_sizes = []
        self.close_count = 0

    def write(self, data):
        self.written.append(data)

    def resize(self, width, height, pixwidth=0, pixheight=0):
        self.sizes.append((width, height))
        self.pixel_sizes.append((pixwidth, pixheight))

    def close(self):
        self.close_count += 1


class PausableSession(FakeSession):
    """A session that keeps its output while the widget has paused reading."""

    def __init__(self):
        super().__init__()
        self.paused = False
        self.calls = []
        self.unsent = []

    def pause_reading(self):
        self.calls.append('pause')
        self.paused = True

    def resume_reading(self):
        self.calls.append('resume')
        self.paused = False
        while self.unsent and not self.paused:
            self.dataReceived.emit(self.unsent.pop(0))

    def output(self, data):
        if self.paused:
            self.unsent.append(data)
        else:
            self.dataReceived.emit(data)


@pytest.fixture(autouse=True)
def fail_on_unhandled_exception(monkeypatch):
    # PyQt6 aborts on an exception in a Qt handler unless a hook is installed, and
    # PySide6 only prints an exception raised in a slot.
    errors = []
    monkeypatch.setattr(sys, 'excepthook', lambda *exc_info: errors.append(exc_info))
    yield
    if errors:
        pytest.fail('Unhandled exceptions: %r' % [exc for _, exc, _ in errors])


@pytest.fixture(scope='session')
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def session(qapp):
    return FakeSession()


@pytest.fixture
def pausable_session(qapp):
    return PausableSession()


@pytest.fixture
def shell_home(monkeypatch, tmp_path):
    """Keep test shells away from the developer's startup files and history."""
    monkeypatch.setenv('HOME', str(tmp_path))
    for name in ['HISTFILE', 'ENV', 'BASH_ENV']:
        monkeypatch.delenv(name, raising=False)
    return tmp_path
