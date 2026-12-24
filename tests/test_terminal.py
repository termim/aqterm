import pytest
from qtpy import QtWidgets

from aqterm.terminal import TerminalWidget


@pytest.fixture
def window(qapp):
    window = QtWidgets.QWidget()
    window.resize(1000, 800)
    window.show()
    yield window
    window.close()
    window.deleteLater()


@pytest.fixture
def widget(window, session):
    """An 800x600 terminal that has been laid out and painted."""
    widget = TerminalWidget(session, parent=window)
    widget.resize(800, 600)
    widget.show()
    QtWidgets.QApplication.processEvents()
    return widget


# Replies

def test_reply_is_sent_to_session_once(widget, session):
    session.dataReceived.emit(b'\x1b[6n')
    session.dataReceived.emit(b'text')
    assert session.written == [b'\x1b[1;1R']


@pytest.mark.parametrize('data', [b'plain output', b'\x1b[7n', b'\x1b[8n'])
def test_nothing_is_sent_without_a_reply(widget, session, data):
    session.dataReceived.emit(data)
    assert session.written == []
