import itertools
import re
import sys
import time
import types

import pytest
from qtpy import QtCore, QtGui, QtTest, QtWidgets

from aqterm import constants
from aqterm.schemes import ColorScheme
from aqterm.terminal import TerminalWidget
from aqterm.vt100 import Terminal


@pytest.fixture
def window(qapp):
    window = QtWidgets.QWidget()
    window.resize(1000, 800)
    window.show()
    yield window
    window.close()
    window.deleteLater()


def create_widget(window, session, **options):
    widget = TerminalWidget(session, parent=window, **options)
    widget.resize(800, 600)
    widget.show()
    QtWidgets.QApplication.processEvents()
    return widget


@pytest.fixture
def widget(window, session):
    """An 800x600 terminal that has been laid out and painted."""
    return create_widget(window, session)


def wait_until_shown(widget):
    """Wait until the widget has processed all output and refreshed the screen.

    Always wait before checking the screen, the history, or the scroll bar. Otherwise, a
    test that expects no change could pass before the refresh.
    """
    deadline = time.monotonic() + 10
    while (widget._waiting or widget._process_timer.isActive()
           or widget._refresh_timer.isActive()):
        assert time.monotonic() < deadline, 'The widget did not process its output'
        QtWidgets.QApplication.processEvents()
        time.sleep(0.001)


def show(widget, data):
    widget.session.dataReceived.emit(data)
    wait_until_shown(widget)
    widget.repaint()


def press(widget, key, text='', modifiers=QtCore.Qt.KeyboardModifier.NoModifier):
    event = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, key, modifiers, text)
    QtWidgets.QApplication.sendEvent(widget, event)


def mouse_event(event_type, x, y, button=QtCore.Qt.MouseButton.LeftButton, buttons=None,
                modifiers=QtCore.Qt.KeyboardModifier.NoModifier):
    pos = QtCore.QPointF(x, y)
    return QtGui.QMouseEvent(event_type, pos, pos, button,
                             button if buttons is None else buttons, modifiers)


class FakeClipboard:
    """The offscreen platform has no primary selection."""

    def __init__(self, text=''):
        self.content = text

    def text(self, mode):
        return self.content

    def setText(self, text, mode):
        self.content = text


# Replies

def test_reply_is_sent_to_session_once(widget, session):
    session.dataReceived.emit(b'\x1b[6n')
    session.dataReceived.emit(b'text')
    assert session.written == [b'\x1b[1;1R']


@pytest.mark.parametrize('data', [b'plain output', b'\x1b[7n', b'\x1b[8n'])
def test_nothing_is_sent_without_a_reply(widget, session, data):
    session.dataReceived.emit(data)
    assert session.written == []


# Keyboard and paste

Key = QtCore.Qt.Key


def test_typed_text_is_sent_literally(widget, session):
    for key, text in [(Key.Key_AsciiTilde, '~'), (Key.Key_A, 'A'),
                      (Key.Key_AsciiTilde, '~'), (Key.Key_Slash, '/'), (Key.Key_X, 'x')]:
        press(widget, key, text)
    assert b''.join(session.written) == b'~A~/x'


def test_tilde_from_another_key_is_sent_literally(widget, session):
    # Some keyboard layouts report a different key code for "~"
    press(widget, Key.Key_N, '~')
    press(widget, Key.Key_A, 'A')
    assert b''.join(session.written) == b'~A'


@pytest.mark.parametrize('key, text, expected', [
    (Key.Key_Up, '', b'\x1b[A'),
    (Key.Key_Delete, '\x7f', b'\x1b[3~'),
    (Key.Key_Delete, '', b'\x1b[3~'),
    (Key.Key_Backspace, '\x08', b'\x7f'),
    (Key.Key_Return, '\r', b'\r'),
    (Key.Key_Escape, '\x1b', b'\x1b'),
])
def test_special_keys(widget, session, key, text, expected):
    press(widget, key, text)
    assert session.written == [expected]


def test_control_key(widget, session):
    press(widget, Key.Key_C, '\x03', QtCore.Qt.KeyboardModifier.ControlModifier)
    assert session.written == [b'\x03']


@pytest.mark.parametrize('send', [TerminalWidget.send, TerminalWidget.send_text])
def test_lone_surrogate_is_not_sent(widget, session, send):
    # Half of an emoji
    send(widget, 'a\ud83db')
    assert session.written == [b'ab']


def test_key_with_lone_surrogate_is_ignored(widget, session):
    # PyQt6 passes this text on, but PySide6 does not
    press(widget, Key.Key_unknown, '\ud83d')
    press(widget, Key.Key_A, 'a')
    assert b''.join(session.written) == b'a'


def paste_with_keyboard(widget):
    press(widget, Key.Key_V, '\x16', QtCore.Qt.KeyboardModifier.ControlModifier
          | QtCore.Qt.KeyboardModifier.ShiftModifier)


def paste_with_middle_click(widget):
    widget.mousePressEvent(mouse_event(QtCore.QEvent.Type.MouseButtonPress, 50, 50,
                                       QtCore.Qt.MouseButton.MiddleButton))


@pytest.mark.parametrize('paste', [paste_with_keyboard, paste_with_middle_click])
def test_paste(widget, session, paste):
    widget._clipboard = FakeClipboard('cd ~/src \u00e9')
    paste(widget)
    assert session.written == ['cd ~/src \u00e9'.encode()]


@pytest.mark.parametrize('paste', [paste_with_keyboard, paste_with_middle_click])
def test_empty_paste_sends_nothing(widget, session, paste):
    widget._clipboard = FakeClipboard()
    paste(widget)
    assert session.written == []


@pytest.mark.parametrize('paste', [paste_with_keyboard, paste_with_middle_click])
def test_bracketed_paste(widget, session, paste):
    show(widget, b'\x1b[?2004h')
    widget._clipboard = FakeClipboard('one ~A\r\ntwo\x1b[201~\n')
    paste(widget)
    assert session.written == [b'\x1b[200~one ~A\ntwo[201~\n\x1b[201~']


@pytest.mark.parametrize('paste', [paste_with_keyboard, paste_with_middle_click])
def test_paste_without_bracketed_paste(widget, session, paste):
    widget._clipboard = FakeClipboard('one\x03\r\ntwo\x1b\n')
    paste(widget)
    assert session.written == [b'one\ntwo\n']


@pytest.mark.parametrize('mode', [b'', b'\x1b[?2004h'])
@pytest.mark.parametrize('paste', [paste_with_keyboard, paste_with_middle_click])
def test_paste_with_only_control_characters_sends_nothing(widget, session, paste, mode):
    show(widget, mode)
    widget._clipboard = FakeClipboard('\x1b\x03')
    paste(widget)
    assert session.written == []


def test_sent_text_is_not_a_paste(widget, session):
    show(widget, b'\x1b[?2004h')
    widget.send_text('one\x03\r\n~\x1b')
    assert session.written == [b'one\x03\r\n~\x1b']


def test_pasted_text_is_not_logged(widget, caplog):
    caplog.set_level('DEBUG')
    widget._clipboard = FakeClipboard('secret')
    paste_with_middle_click(widget)
    assert '6 characters' in caplog.text
    assert 'secret' not in caplog.text


# Closed session

def test_actions_after_session_closed(widget, session):
    session.sessionClosed.emit(None)
    session.sizes.clear()
    widget.send('x')
    widget.send_text('x')
    widget.stop()
    widget.resize(640, 480)
    QtWidgets.QApplication.processEvents()
    widget.resize(800, 600)
    QtWidgets.QApplication.processEvents()
    columns = widget.column_count()
    widget.zoom_in()
    widget.zoom_out()
    session.dataReceived.emit(b'\x1b[6n')
    widget.close()
    assert columns > 0 and widget.row_count() > 0
    assert (session.written, session.sizes, session.close_count) == ([], [], 0)


def test_size_is_still_calculated_after_session_closed(widget, session):
    before = widget.column_count()
    session.sessionClosed.emit(None)
    widget.resize(400, 600)
    QtWidgets.QApplication.processEvents()
    assert 0 < widget.column_count() < before


def test_dropped_input_is_not_logged(widget, session, caplog):
    caplog.set_level('DEBUG')
    session.sessionClosed.emit(None)
    widget.send_text('secret')
    assert '6 bytes' in caplog.text
    assert 'secret' not in caplog.text


def delete(widget):
    widget.deleteLater()
    QtWidgets.QApplication.sendPostedEvents(widget, QtCore.QEvent.Type.DeferredDelete.value)
    process_events()


def test_deleting_the_widget_closes_the_session(widget, session):
    delete(widget)
    assert session.close_count == 1
    # The deleted widget must not receive these
    session.dataReceived.emit(b'text')
    session.sessionClosed.emit(None)


def test_deleting_a_stopped_widget_does_not_close_the_session_again(widget, session):
    widget.stop()
    delete(widget)
    assert session.close_count == 1


def test_deleting_the_widget_after_the_session_closed(widget, session):
    session.sessionClosed.emit(None)
    delete(widget)
    assert session.close_count == 0


def test_close_closes_open_session_once(widget, session):
    widget.close()
    assert session.close_count == 1


# Mouse selection

def double_click(widget, x, y):
    # QTest.mouseDClick() crashes the interpreter with PySide6 if the handler raises
    widget.mouseDoubleClickEvent(mouse_event(QtCore.QEvent.Type.MouseButtonDblClick, x, y))


def cell_center(widget, col, row):
    return (col * widget._char_width + widget._char_width // 2,
            row * widget._char_height + widget._char_height // 2)


def drag(widget, start, end):
    widget.mousePressEvent(mouse_event(QtCore.QEvent.Type.MouseButtonPress, *start))
    widget.mouseMoveEvent(mouse_event(QtCore.QEvent.Type.MouseMove, *end))


@pytest.fixture
def clipboard(widget):
    widget._clipboard = FakeClipboard()
    return widget._clipboard


def test_double_click_selects_word(widget, clipboard):
    show(widget, b'one two_2 three')
    double_click(widget, *cell_center(widget, 5, 0))
    assert clipboard.content == 'two_2'


@pytest.mark.parametrize('right', [False, True])
@pytest.mark.parametrize('bottom', [False, True])
@pytest.mark.parametrize('col, row, word', [
    (0, 0, 'top_a'), (4, 0, 'top_a'), (6, 0, 'top_b'), (10, 0, 'top_b'),
    (0, 1, 'low_a'), (4, 1, 'low_a'), (6, 1, 'low_b'), (10, 1, 'low_b'),
])
def test_double_click_in_cell_corners(widget, clipboard, col, row, word, right, bottom):
    show(widget, b'top_a top_b\r\nlow_a low_b')
    x = col * widget._char_width + (widget._char_width - 1 if right else 0)
    y = row * widget._char_height + (widget._char_height - 1 if bottom else 0)
    double_click(widget, x, y)
    assert clipboard.content == word


@pytest.mark.parametrize('x, y', [(799, 5), (799, 599), (5, 599), (783, 300)])
def test_double_click_at_edge(widget, clipboard, x, y):
    show(widget, b'x' * widget.column_count())
    double_click(widget, x, y)
    for start_col, start_row, end_col, end_row in widget._selection:
        assert end_col <= widget.column_count() and end_row <= widget.row_count()


def test_double_click_selects_word_at_right_edge(widget, clipboard):
    show(widget, b'x' * widget.column_count())
    double_click(widget, 799, 2)
    assert clipboard.content == 'x' * widget.column_count()


@pytest.mark.parametrize('col', [5, 58, 70, 90])
def test_double_click_on_wide_characters(widget, clipboard, col):
    # The number of columns must not depend on the font. An odd number would leave an empty
    # cell at the end.
    resize(widget, 100 * widget._char_width + widget.scrollBar.width(), 600)
    assert widget.column_count() == 100
    show(widget, ('\u4e2d' * 50).encode())
    double_click(widget, *cell_center(widget, col, 0))
    assert '\u4e2d' in clipboard.content


@pytest.mark.parametrize('col, word, columns', [
    (1, 'one', (0, 3)), (4, '\u4e2d\u6587\u5b57', (4, 10)), (5, '\u4e2d\u6587\u5b57', (4, 10)),
    (9, '\u4e2d\u6587\u5b57', (4, 10)), (11, 'two', (11, 14)),
])
def test_double_click_next_to_wide_characters(widget, clipboard, col, word, columns):
    show(widget, 'one \u4e2d\u6587\u5b57 two'.encode())
    double_click(widget, *cell_center(widget, col, 0))
    assert clipboard.content == word
    assert widget._selection == [(columns[0], 0, columns[1], 1)]


@pytest.mark.parametrize('start, end, text, columns', [
    (2, 4, '\u4e2d', (2, 4)), (4, 8, '\u6587cd', (4, 8)), (0, 2, 'ab', (0, 2)),
    # Half of a character selects all of it
    (3, 4, '\u4e2d', (2, 4)), (2, 3, '\u4e2d', (2, 4)), (3, 5, '\u4e2d\u6587', (2, 6)),
    (5, 1, 'b\u4e2d\u6587', (1, 6)),
])
def test_selecting_wide_characters(widget, clipboard, start, end, text, columns):
    show(widget, 'ab\u4e2d\u6587cd'.encode())
    y = widget._char_height // 4
    drag(widget, (start * widget._char_width, y), (end * widget._char_width, y))
    assert clipboard.content == text
    assert widget._selection == [(columns[0], 0, columns[1], 1)]
    assert widget.text(widget._selection[0]) == [text]


def test_selecting_wide_characters_in_two_rows(widget, clipboard):
    show(widget, 'ab\u4e2d\u6587\r\nx\u5b57\u4e2dd'.encode())
    width, height = widget._char_width, widget._char_height
    drag(widget, (3 * width, 1), (4 * width, 2 * height - 1))
    first, second = clipboard.content.split('\n')
    assert (first.rstrip(), second) == ('\u4e2d\u6587', 'x\u5b57\u4e2d')
    assert widget._selection[0][0] == 2 and widget._selection[-1][2] == 5


@pytest.mark.parametrize('from_y, to_y', [(-4, -1), (-1, -4), (-2, -2)])
def test_drag_within_bottom_row(widget, clipboard, from_y, to_y):
    rows = widget.row_count()
    bottom = rows * widget._char_height
    widget.resize(800, bottom)
    QtWidgets.QApplication.processEvents()
    show(widget, b'\x1b[%d;1Hbottom line' % rows)
    drag(widget, (0, bottom + from_y), (6 * widget._char_width, bottom + to_y))
    assert clipboard.content == 'bottom'


def test_mouse_before_first_paint(window, session):
    widget = TerminalWidget(session, parent=window)
    widget.resize(800, 600)
    widget._clipboard = FakeClipboard('kept')
    double_click(widget, 10, 10)
    drag(widget, (10, 10), (50, 10))
    assert widget._clipboard.content == 'kept'


def test_copy_after_text_shrinks(widget, clipboard):
    show(widget, b'text')
    drag(widget, (0, 2), (300, 590))
    widget._text = widget._text[:3]
    widget.text_selection()


# Size

def resize(widget, width, height):
    widget.resize(width, height)
    QtWidgets.QApplication.processEvents()


def engine_size(widget):
    return (widget.terminal.w, widget.terminal.h)


@pytest.mark.parametrize('size', [(2600, 1500), (9000, 300), (20, 5), (5, 5), (800, 600)])
def test_host_and_engine_have_the_same_size(widget, session, size):
    resize(widget, *size)
    assert session.sizes[-1] == engine_size(widget)
    assert session.sizes[-1] == (widget.column_count(), widget.row_count())


def test_only_complete_rows_are_counted(widget, session):
    for height in range(600, 601 + widget._char_height):
        resize(widget, 800, height)
        unused = height - widget.row_count() * widget._char_height
        assert 0 <= unused < widget._char_height
        assert session.sizes[-1] == engine_size(widget)


def test_only_complete_columns_are_counted(widget, session):
    for width in range(800, 801 + widget._char_width):
        resize(widget, width, 600)
        unused = width - 16 - widget.column_count() * widget._char_width
        assert 0 <= unused < widget._char_width
        assert session.sizes[-1] == engine_size(widget)


def text_area(widget):
    return (widget.column_count() * widget._char_width, widget.row_count() * widget._char_height)


@pytest.mark.parametrize('size', [(800, 600), (805, 605), (1919, 1003), (5, 5)])
def test_host_gets_the_pixel_size_of_the_text(widget, session, size):
    resize(widget, *size)
    assert session.pixel_sizes[-1] == text_area(widget)


def test_font_changes_the_pixel_size(widget, session):
    before = session.pixel_sizes[-1]
    widget.setFont(font_of_size(widget, 20))
    assert session.pixel_sizes[-1] == text_area(widget) != before


def test_font_changes_the_pixel_size_of_the_same_grid(widget, session):
    resize(widget, 5, 5)   # always the smallest grid
    grid, before = session.sizes[-1], session.pixel_sizes[-1]
    widget.setFont(font_of_size(widget, 20))
    assert session.sizes[-1] == grid
    assert session.pixel_sizes[-1] == text_area(widget) != before


@pytest.fixture(params=['default', 'Tango Original'])
def colored_widget(request, widget):
    if request.param != 'default':
        path = dict(ColorScheme.list_schemes())[request.param]
        widget.setColorScheme(ColorScheme.load_schema(path))
    return widget


@pytest.mark.parametrize('bold', [b'', b'1;'])
def test_bright_backgrounds_are_painted(colored_widget, bold):
    widget = colored_widget
    # Blank cells do not depend on the font. The cursor ends up in another row.
    cells = b''.join(b'\x1b[%s%dm ' % (bold, 100 + color) for color in range(8))
    show(widget, cells + b'\x1b[0m\r\n')
    image = widget.grab().toImage()
    y = widget._char_height // 2
    for color in range(8):
        x = color * widget._char_width + widget._char_width // 2
        expected = widget.scheme.color(color, intense=True).getRgb()
        assert image.pixelColor(x, y).getRgb() == expected


def test_erased_cells_are_painted_up_to_the_edge(widget):
    def painted_colors():
        columns = widget.column_count()
        image = widget.grab().toImage()
        return [[image.pixelColor(*cell_center(widget, col, row)).getRgb()
                 for col in (0, columns - 1)] for row in (0, 1)]

    blue = widget.scheme.color(4, intense=False).getRgb()
    default = widget.backgroundColor().getRgb()
    resize(widget, 16 + 40 * widget._char_width, 10 * widget._char_height)
    # The cursor ends up in the third row
    show(widget, b'\x1b[44m\x1b[K\x1b[m\r\n\r\n')
    assert widget.column_count() == 40
    assert painted_colors() == [[blue, blue], [default, default]]
    resize(widget, 16 + 60 * widget._char_width, 10 * widget._char_height)
    wait_until_shown(widget)
    assert widget.column_count() == 60
    assert painted_colors() == [[blue, blue], [default, default]]


@pytest.mark.parametrize('sequence, foreground, background', [
    # Colors are pairs of a basic color and whether it is intense
    (b'31', (1, False), None), (b'1;31', (1, True), None),
    (b'91', (1, True), None), (b'1;91', (1, True), None),
    (b'32;41', (2, False), (1, False)), (b'1;32;41', (2, True), (1, False)),
    (b'32;101', (2, False), (1, True)), (b'1;32;101', (2, True), (1, True)),
    (b'91;104;7', (4, True), (1, True)),
])
def test_text_colors(colored_widget, sequence, foreground, background):
    widget = colored_widget
    show(widget, b'\x1b[%smx' % sequence)
    style = next(item for item in widget._screen[0] if isinstance(item, tuple))
    colors = widget.mapToStyle(*style)[:2]
    scheme = widget.scheme
    expected = [scheme.color(*foreground),
                scheme.color(*background) if background else scheme.background()]
    assert [color.getRgb() for color in colors] == [color.getRgb() for color in expected]


@pytest.mark.parametrize('sequence, foreground, background, bold', [
    (b'38;2;255;128;1', (255, 128, 1), None, False),
    (b'48;2;0;0;9', None, (0, 0, 9), False),
    (b'38;2;0;0;0;48;2;255;255;254', (0, 0, 0), (255, 255, 254), False),
    (b'1;38:2::0:0:1;48:2::255:128:1', (0, 0, 1), (255, 128, 1), True),
    (b'7;38;2;255;128;1;48;2;1;2;3', (1, 2, 3), (255, 128, 1), False),
])
def test_24_bit_text_colors(colored_widget, sequence, foreground, background, bold):
    widget = colored_widget
    show(widget, b'\x1b[%smx' % sequence)
    style = next(item for item in widget._screen[0] if isinstance(item, tuple))
    *colors, font = widget.mapToStyle(*style)
    expected = [QtGui.QColor(*foreground) if foreground else widget.scheme.foreground(),
                QtGui.QColor(*background) if background else widget.scheme.background()]
    assert [color.getRgb() for color in colors] == [color.getRgb() for color in expected]
    assert font.bold() == bold


def test_24_bit_backgrounds_are_painted(colored_widget):
    widget = colored_widget
    # The numbers 1 and 200 are also palette colors
    colors = [(0, 0, 0), (0, 0, 1), (0, 0, 200), (255, 128, 1), (1, 2, 3), (255, 255, 255)]
    cells = b''.join(b'\x1b[48;2;%d;%d;%dm ' % color for color in colors)
    show(widget, cells + b'\x1b[7;38;2;9;8;7m \x1b[0m\r\n')
    image = widget.grab().toImage()
    painted = [image.pixelColor(*cell_center(widget, col, 0)).getRgb()[:3]
               for col in range(len(colors) + 1)]
    assert painted == colors + [(9, 8, 7)]


@pytest.mark.parametrize('colors', [
    b'', b'1', b'4', b'31', b'31;44', b'1;4;91;104', b'7', b'7;31;44',
    b'38;2;255;128;1;48;2;1;2;3', b'7;4;38;2;255;128;1;48;2;1;2;3',
])
def test_hidden_text_is_not_painted(colored_widget, colors):
    widget = colored_widget

    def painted_colors(sgr):
        # The cursor ends up in another row
        show(widget, b'\x1bc\x1b[%smsecret\x1b[m\r\n' % sgr)
        image = widget.grab().toImage()
        return {image.pixelColor(x, y).getRgb() for x in range(6 * widget._char_width)
                for y in range(widget._char_height)}

    visible = painted_colors(colors)
    style = next(item for item in widget._screen[0] if isinstance(item, tuple))
    background = widget.mapToStyle(*style)[1].getRgb()
    assert len(visible) > 1
    assert painted_colors(colors + b';8') == {background}
    # Code 28 shows new text again
    assert painted_colors(colors + b';8;28') == visible


def test_hidden_text_can_be_copied(widget):
    show(widget, b'\x1b[8msecret\x1b[m')
    assert widget.text().startswith('secret')


def test_unused_space_shows_the_background(widget):
    # Half a cell is left over on both sides
    width = 50 * widget._char_width + widget._char_width // 2
    height = 20 * widget._char_height + widget._char_height // 2
    resize(widget, 16 + width, height)
    show(widget, b'\x1b[41m' + b'x' * (50 * 20) + b'\x1b[0m')
    image = widget.grab().toImage()
    background = widget.backgroundColor().getRgb()
    assert image.pixelColor(1, height - 1).getRgb() == background
    assert image.pixelColor(width - 1, 1).getRgb() == background


def test_limited_size_is_logged(widget, caplog):
    caplog.set_level('DEBUG', logger='aqterm.terminal')
    resize(widget, 5, 5)
    assert 'to 2x2' in caplog.text


def test_creating_the_widget_sends_no_size(window, session):
    widget = TerminalWidget(session, parent=window)
    assert session.sizes == []
    widget.resize(800, 600)
    widget.show()
    QtWidgets.QApplication.processEvents()
    assert session.sizes[-1] == engine_size(widget)
    assert session.sizes[-1][1] == 600 // widget._char_height


def expected_columns(widget):
    return (widget.width() - 16) // widget._char_width


def font_of_size(widget, size):
    font = widget.font()
    font.setPointSize(size)
    return font


def test_first_layout_uses_the_final_width(widget, session):
    first = session.sizes[-1]
    assert first[0] == expected_columns(widget)
    resize(widget, 700, 600)
    resize(widget, 800, 600)
    assert session.sizes[-1] == first


def test_set_font_recalculates_the_size(widget, session):
    before = session.sizes[-1]
    session.sizes.clear()
    widget.setFont(font_of_size(widget, 20))
    assert len(session.sizes) == 1
    assert session.sizes[0][0] == expected_columns(widget) < before[0]
    assert session.sizes[0][1] < before[1]
    assert session.sizes[0] == engine_size(widget)


@pytest.mark.parametrize('zoom', ['zoom_in', 'zoom_out'])
def test_zoom_sends_one_size(widget, session, zoom):
    session.sizes.clear()
    getattr(widget, zoom)()
    assert len(session.sizes) == 1
    assert session.sizes[0] == engine_size(widget)


def test_set_font_before_layout_sends_no_size(window, session):
    widget = TerminalWidget(session, parent=window)
    widget.setFont(font_of_size(widget, 20))
    assert session.sizes == []


def test_text_survives_when_the_grid_does_not_change(widget, session):
    # Leave room for one more pixel without another column
    width = 16 + 50 * widget._char_width
    resize(widget, width, 600)
    show(widget, b'hello')
    size = engine_size(widget)
    resize(widget, width + 1, 600)
    widget.setFont(widget.font())
    show(widget, b'!')
    assert engine_size(widget) == size
    assert widget.text().startswith('hello!')


def test_cursor_follows_the_font(widget):
    show(widget, b'hello')
    before = widget._cursor_rect.width()
    widget.setFont(font_of_size(widget, 20))
    assert widget._cursor_rect.width() == widget._char_width > before
    assert widget._cursor_rect.height() == widget._char_height


# Character width

FONT_SIZES = [6, 9, 12, 16, 20, 32]


def has_character(font, char):
    # QFontMetrics.inFont() also counts fallback fonts. PySide6 gives wrong answers for
    # strings, so use ord().
    return QtGui.QRawFont.fromFont(font).supportsCharacter(ord(char))


@pytest.mark.parametrize('attrs', [0, constants.SGR1, constants.SGR4])
@pytest.mark.parametrize('size', FONT_SIZES)
def test_characters_are_one_cell_wide(widget, size, attrs):
    widget.setFont(font_of_size(widget, size))
    _, _, font = widget.mapToStyle(7, 0, constants.DEFAULTSGR | attrs)
    metrics = QtGui.QFontMetricsF(font)
    texts = ['The quick brown fox ' * 10]
    texts += [char * 200 for char in '\u2502\u2500' if has_character(font, char)]
    for text in texts:
        expected = len(text) * widget._char_width
        assert metrics.horizontalAdvance(text) == pytest.approx(expected, abs=0.01)


def test_letter_spacing_does_not_change_the_widget_font(widget):
    widget.setFont(font_of_size(widget, 12))
    widget.mapToStyle(7, 0)
    assert widget.font().letterSpacing() == 0


def strongest_pixel(widget, image, col, row):
    """Return the offset in the cell of the pixel that differs most from the background."""
    background = widget.backgroundColor().getRgb()
    y = row * widget._char_height + widget._char_height // 2
    differences = []
    for x in range(widget._char_width):
        color = image.pixelColor(col * widget._char_width + x, y).getRgb()
        differences.append(sum(abs(a - b) for a, b in zip(color, background)))
    assert max(differences) > 0, 'nothing is painted in column %d, row %d' % (col, row)
    return differences.index(max(differences))


@pytest.mark.parametrize('size', FONT_SIZES)
def test_painted_separators_line_up(widget, size):
    widget.setFont(font_of_size(widget, size))
    if not has_character(widget.font(), '\u2502'):
        pytest.skip('the font has no box-drawing characters')
    resize(widget, 16 + 100 * widget._char_width, 10 * widget._char_height)
    # The separators keep the default color, because LCD antialiasing moves the strongest
    # pixel in colored text. The cursor ends up in another row.
    one_color = 'abc\u2502' * 24
    many_colors = '\x1b[31mabc\x1b[39m\u2502' * 24
    show(widget, ('\x1b[2;1H%s\x1b[4;1H%s\x1b[8;1H' % (one_color, many_colors)).encode())
    image = widget.grab().toImage()
    offsets = {strongest_pixel(widget, image, col, row)
               for row in (1, 3) for col in range(3, 96, 4)}
    assert len(offsets) == 1


@pytest.mark.parametrize('size', FONT_SIZES)
def test_text_after_wide_characters_lines_up(widget, size):
    widget.setFont(font_of_size(widget, size))
    resize(widget, 16 + 100 * widget._char_width, 10 * widget._char_height)
    # All three lines have a separator in every fifth column
    lines = ['abcd|' * 16, 'a\u4e2db|' * 16, '\x1b[31m\u4e2d\U0001f600\x1b[39m|' * 16]
    show(widget, ('\r\n'.join(lines) + '\r\n').encode())
    image = widget.grab().toImage()
    offsets = {strongest_pixel(widget, image, col, row)
               for row in range(3) for col in range(4, 80, 5)}
    assert len(offsets) == 1


def test_wide_characters_are_centered(widget):
    widget.setFont(font_of_size(widget, 32))
    show(widget, '\u4e2d\r\n'.encode())
    image = widget.grab().toImage()
    background = widget.backgroundColor().getRgb()
    width = 2 * widget._char_width
    # This character is symmetric
    painted = [x for x in range(width)
               if any(image.pixelColor(x, y).getRgb() != background
                      for y in range(widget._char_height))]
    left, right = painted[0], width - 1 - painted[-1]
    assert abs(left - right) <= 4


@pytest.mark.parametrize('sgr', ['8', '8;4', '8;7'])
@pytest.mark.parametrize('char', ['\u4e2d', '\u231a', '\U0001f600'])
def test_hidden_wide_characters_are_not_painted(widget, sgr, char):
    # Emoji have their own colors, so the text color does not hide them
    show(widget, ('\x1b[%sm%s\x1b[m\r\n' % (sgr, char)).encode())
    image = widget.grab().toImage()
    colors = {image.pixelColor(x, y).getRgb() for x in range(2 * widget._char_width)
              for y in range(widget._char_height)}
    assert len(colors) == 1


def test_mouse_and_cursor_reports_agree_after_wide_characters(widget, session):
    show(widget, '\x1b[?1000;1006h\u4e2d\U0001f600\x1b[6n\x1b[41m \x1b[m\r\n'.encode())
    image = widget.grab().toImage()
    red = widget.scheme.color(1).getRgb()
    x = next(x for x in range(widget.width()) if image.pixelColor(x, 1).getRgb() == red)
    QtWidgets.QApplication.sendEvent(
        widget, mouse_event(QtCore.QEvent.Type.MouseButtonPress, x + 1, 1))
    assert session.written == [b'\x1b[1;5R', b'\x1b[<0;5;1M']


@pytest.mark.parametrize('size', FONT_SIZES)
@pytest.mark.parametrize('char', ['\u4e2d', '\U0001f600'], ids=['chinese', 'emoji'])
def test_wide_characters_are_on_the_baseline(widget, size, char):
    widget.setFont(font_of_size(widget, size))
    show(widget, (char + '\r\n').encode())
    cells = QtCore.QRect(0, 0, 2 * widget._char_width, widget._char_height)
    style = next(item for item in widget._screen[0] if not isinstance(item, str))
    color, background, font = widget.mapToStyle(*style)
    assert color != background
    expected = QtGui.QImage(cells.size(), QtGui.QImage.Format.Format_RGB32)
    expected.fill(background)
    painter = QtGui.QPainter(expected)
    painter.setFont(font)
    painter.setPen(color)
    offset = (cells.width() - QtGui.QFontMetricsF(font).horizontalAdvance(char)) / 2
    painter.drawText(QtCore.QPointF(offset, painter.fontMetrics().ascent()), char)
    painter.end()

    def painted_rows(image):
        return [y for y in range(cells.height())
                if any(image.pixelColor(x, y) != background for x in range(cells.width()))]

    # The edges can be smoothed in another way, so the pixels are not always the same
    assert painted_rows(expected)
    assert painted_rows(widget.grab(cells).toImage()) == painted_rows(expected)


def test_wide_characters_look_the_same_after_other_fonts(widget):
    # Some of the work for painting a character is kept for the next time
    def pictures():
        for sgr in ('0', '1', '4', '1;4;31'):
            show(widget, ('\x1bc\x1b[%sm\u4e2d\U0001f600\x1b[m\r\n' % sgr).encode())
            yield widget.grab().toImage()

    font = widget.font()
    before = list(pictures())
    assert all(a != b for a, b in itertools.combinations(before, 2))
    widget.setFont(font_of_size(widget, 20))
    assert all(a != b for a, b in zip(pictures(), before))
    widget.setFont(font)
    assert list(pictures()) == before


def test_number_of_prepared_characters_is_limited(widget, monkeypatch):
    monkeypatch.setattr(TerminalWidget, 'MAX_PREPARED_CHARACTERS', 20)
    show(widget, ''.join(map(chr, range(0x4e00, 0x4e00 + 100))).encode())
    assert 0 < len(widget._prepared_characters) <= 20


def test_background_of_wide_characters_fills_two_cells(widget):
    # Hidden text only shows its background
    show(widget, '\x1b[44;8m\u4e2d\u6587\x1b[m\r\n'.encode())
    image = widget.grab().toImage()
    blue = widget.scheme.color(4).getRgb()
    colors = [image.pixelColor(x, widget._char_height // 2).getRgb()
              for x in range(5 * widget._char_width)]
    assert colors == [blue] * 4 * widget._char_width + (
        [widget.backgroundColor().getRgb()] * widget._char_width)


@pytest.mark.parametrize('size', FONT_SIZES)
def test_underline_of_wide_characters_has_no_gaps(widget, size):
    widget.setFont(font_of_size(widget, size))
    show(widget, '\x1b[4m    \r\n\u4e2d\u6587\x1b[m\r\n'.encode())
    image = widget.grab().toImage()
    background = widget.backgroundColor().getRgb()

    def underlines(row):
        """Return the pixel rows that are painted in all four columns."""
        return [y for y in range(widget._char_height)
                if all(image.pixelColor(x, row * widget._char_height + y).getRgb() != background
                       for x in range(4 * widget._char_width))]

    assert underlines(0) and underlines(1) == underlines(0)


@pytest.mark.parametrize('col, cells', [(1, 1), (2, 2), (3, 1), (4, 1), (9, 1)])
def test_cursor_covers_a_wide_character(widget, col, cells):
    show(widget, ('a\u4e2db\x1b[%dG' % col).encode())
    assert widget._cursor_rect.x() == (col - 1) * widget._char_width
    assert widget._cursor_rect.width() == cells * widget._char_width


CTRL = QtCore.Qt.KeyboardModifier.ControlModifier
SHIFT = QtCore.Qt.KeyboardModifier.ShiftModifier
ALT = QtCore.Qt.KeyboardModifier.AltModifier
KEYPAD = QtCore.Qt.KeyboardModifier.KeypadModifier


@pytest.mark.parametrize('key, modifiers, text, change', [
    ('Key_Plus', CTRL, '+', 1),
    ('Key_Plus', CTRL | SHIFT, '+', 1),    # for example, on US keyboards
    ('Key_Plus', CTRL | KEYPAD, '+', 1),
    ('Key_Minus', CTRL, '-', -1),
    ('Key_Minus', CTRL | KEYPAD, '-', -1),
])
def test_zoom_keys(widget, session, key, modifiers, text, change):
    size = widget.font().pointSize()
    session.written.clear()
    press(widget, getattr(QtCore.Qt.Key, key), text, modifiers)
    assert widget.font().pointSize() == size + change
    assert session.written == []


@pytest.mark.parametrize('key, modifiers, expected', [
    ('Key_Plus', SHIFT, b'+'), ('Key_Plus', KEYPAD, b'+'), ('Key_Minus', KEYPAD, b'-'),
    ('Key_Plus', CTRL | ALT, b'\x1b+'), ('Key_Minus', CTRL | ALT, b'\x1b-'),
    # Ctrl+Shift+- on US keyboards is Ctrl+_, which means undo in bash
    ('Key_Underscore', CTRL | SHIFT, b'\x1f'),
    ('Key_Minus', CTRL | SHIFT | KEYPAD, b'-'),
])
def test_other_plus_and_minus_keys_are_sent(widget, session, key, modifiers, expected):
    size = widget.font().pointSize()
    session.written.clear()
    press(widget, getattr(QtCore.Qt.Key, key), expected[-1:].decode(), modifiers)
    assert widget.font().pointSize() == size
    assert session.written == [expected]


@pytest.mark.parametrize('zoom', ['zoom_in', 'zoom_out'])
def test_cursor_follows_zoom(widget, zoom):
    show(widget, b'hello')
    getattr(widget, zoom)()
    assert widget._cursor_rect == QtCore.QRect(5 * widget._char_width, 0,
                                               widget._char_width, widget._char_height)


# Tab key

@pytest.mark.parametrize('key, text, modifiers, expected', [
    (Key.Key_Tab, '\t', QtCore.Qt.KeyboardModifier.NoModifier, b'\t'),
    (Key.Key_Backtab, '', QtCore.Qt.KeyboardModifier.ShiftModifier, b'\x1b[Z'),
    (Key.Key_Backtab, '\t', QtCore.Qt.KeyboardModifier.ShiftModifier, b'\x1b[Z'),
])
def test_tab_goes_to_the_session(window, widget, session, key, text, modifiers, expected):
    # Without another focusable widget, Qt has nowhere to move the focus
    other = QtWidgets.QLineEdit(window)
    other.show()
    window.activateWindow()
    widget.setFocus()
    QtWidgets.QApplication.processEvents()
    assert widget.hasFocus()
    press(widget, key, text, modifiers)
    assert session.written == [expected]
    assert widget.hasFocus()


def test_backtab_with_application_cursor_keys(widget, session):
    show(widget, b'\x1b[?1h')
    press(widget, Key.Key_Backtab, '', QtCore.Qt.KeyboardModifier.ShiftModifier)
    assert session.written == [b'\x1b[Z']


# Keys with modifiers

def set_platform(monkeypatch, name):
    monkeypatch.setattr('aqterm.terminal.sys', types.SimpleNamespace(platform=name))


@pytest.mark.parametrize('mode', [b'\x1b[?1l', b'\x1b[?1h'])
@pytest.mark.parametrize('key, text, modifiers, expected', [
    (Key.Key_Up, '', SHIFT, b'\x1b[1;2A'),
    (Key.Key_Left, '', CTRL, b'\x1b[1;5D'),
    (Key.Key_Left, '', CTRL | KEYPAD, b'\x1b[1;5D'),
    (Key.Key_Right, '', ALT, b'\x1b[1;3C'),
    (Key.Key_Home, '', SHIFT | ALT | CTRL, b'\x1b[1;8H'),
    (Key.Key_End, '', SHIFT | CTRL, b'\x1b[1;6F'),
    (Key.Key_F1, '', SHIFT, b'\x1b[1;2P'),
    (Key.Key_F4, '', ALT, b'\x1b[1;3S'),
    (Key.Key_F5, '', SHIFT, b'\x1b[15;2~'),
    (Key.Key_F12, '', CTRL | ALT, b'\x1b[24;7~'),
    (Key.Key_Insert, '', SHIFT, b'\x1b[2;2~'),
    (Key.Key_Delete, '\x7f', CTRL, b'\x1b[3;5~'),
    (Key.Key_PageUp, '', SHIFT, b'\x1b[5;2~'),
    (Key.Key_PageDown, '', SHIFT, b'\x1b[6;2~'),
    (Key.Key_Backtab, '', SHIFT | ALT, b'\x1b[Z'),
])
def test_special_keys_with_modifiers(widget, session, mode, key, text, modifiers, expected):
    show(widget, mode)
    press(widget, key, text, modifiers)
    assert session.written == [expected]


@pytest.mark.parametrize('mode, expected', [
    (b'\x1b[?1l', b'\x1b[A'), (b'\x1b[?1h', b'\x1bOA'),
])
@pytest.mark.parametrize('modifiers', [
    KEYPAD, QtCore.Qt.KeyboardModifier.MetaModifier,
])
def test_keypad_and_meta_do_not_change_special_keys(widget, session, mode, expected, modifiers):
    show(widget, mode)
    press(widget, Key.Key_Up, '', modifiers)
    assert session.written == [expected]


@pytest.mark.parametrize('key, text, modifiers, expected', [
    (Key.Key_F, 'f', ALT, b'\x1bf'),
    (Key.Key_F, 'F', ALT | SHIFT, b'\x1bF'),
    (Key.Key_F, '\x06', ALT | CTRL, b'\x1b\x06'),
    (Key.Key_Eacute, '\u00e9', ALT, b'\x1b\xc3\xa9'),
    (Key.Key_AsciiTilde, '~', ALT, b'\x1b~'),
    (Key.Key_N, '~', ALT, b'\x1b~'),
    (Key.Key_Backspace, '\x08', ALT, b'\x1b\x7f'),
    (Key.Key_Return, '\r', ALT, b'\x1b\r'),
    (Key.Key_Escape, '\x1b', ALT, b'\x1b\x1b'),
    # These are the same as without modifiers
    (Key.Key_Backspace, '\x7f', CTRL, b'\x7f'),
    (Key.Key_Return, '\r', SHIFT, b'\r'),
    (Key.Key_Return, '\r', CTRL, b'\r'),
])
def test_other_keys_with_modifiers(widget, session, monkeypatch, key, text, modifiers, expected):
    set_platform(monkeypatch, 'linux')
    press(widget, key, text, modifiers)
    assert session.written == [expected]


def test_alt_backspace_sends_bs_if_the_program_wants_it(widget, session):
    show(widget, b'\x1b[?67h')
    press(widget, Key.Key_Backspace, '\x08', ALT)
    assert session.written == [b'\x1b\x08']


def test_alt_enter_in_new_line_mode(widget, session):
    show(widget, b'\x1b[20h')
    press(widget, Key.Key_Return, '\r', ALT)
    assert session.written == [b'\x1b\r\n']


def test_alt_with_a_lone_surrogate_sends_nothing(widget, session):
    # PyQt6 passes this text on, but PySide6 does not
    press(widget, Key.Key_unknown, '\ud83d', ALT)
    assert session.written == []


@pytest.mark.parametrize('platform, modifiers', [
    # Windows reports AltGr as Ctrl+Alt
    ('win32', CTRL | ALT), ('win32', CTRL | ALT | SHIFT),
    # Option
    ('darwin', ALT), ('darwin', ALT | SHIFT),
])
@pytest.mark.parametrize('key, text, control', [
    (Key.Key_AsciiTilde, '~', False), (Key.Key_N, '~', False), (Key.Key_At, '@', False),
    (Key.Key_E, '\u20ac', False), (Key.Key_Space, '\u00a0', False),   # no-break space
    (Key.Key_F, '\x06', True), (Key.Key_Backspace, '\x7f', True),
    (Key.Key_Return, '\r', True), (Key.Key_Escape, '\x1b', True),
])
def test_alt_that_types_other_characters(widget, session, monkeypatch, platform, modifiers,
                                         key, text, control):
    set_platform(monkeypatch, platform)
    press(widget, key, text, modifiers)
    assert session.written == [(b'\x1b' if control else b'') + text.encode()]


def test_alt_without_ctrl_sends_escape_on_windows(widget, session, monkeypatch):
    set_platform(monkeypatch, 'win32')
    press(widget, Key.Key_F, 'f', ALT)
    assert session.written == [b'\x1bf']


@pytest.mark.parametrize('platform', ['win32', 'darwin'])
def test_special_keys_with_alt_are_the_same_everywhere(widget, session, monkeypatch, platform):
    set_platform(monkeypatch, platform)
    press(widget, Key.Key_Left, '', CTRL | ALT)
    press(widget, Key.Key_F5, '', ALT)
    assert session.written == [b'\x1b[1;7D', b'\x1b[15;3~']


@pytest.mark.parametrize('entry, modifiers, expected', [
    ('~Aab', CTRL, b'\x1b[Aab'), ('ls', ALT, b'\x1bls'), ('~~', CTRL, b'~'), ('~', CTRL, b''),
])
def test_changed_keymap(widget, session, monkeypatch, entry, modifiers, expected):
    monkeypatch.setattr(widget, 'keymap', {Key.Key_F5: entry})
    press(widget, Key.Key_F5, '', modifiers)
    assert b''.join(session.written) == expected


@pytest.mark.parametrize('method, expected', [
    ('send', ['a', '~~', '~A', '\x7f', '\x03']), ('send_text', ['a', '~', '\x03']),
])
def test_subclass_can_override_sending(window, session, method, expected):
    sent = []

    def override(self, text):
        sent.append(text)
        getattr(TerminalWidget, method)(self, text)

    widget = type('Subclass', (TerminalWidget,), {method: override})(session, parent=window)
    press(widget, Key.Key_A, 'a')
    press(widget, Key.Key_N, '~')
    press(widget, Key.Key_Up)
    press(widget, Key.Key_Backspace, '\x08')
    press(widget, Key.Key_C, '\x03', CTRL)
    assert sent == expected
    assert session.written == [b'a', b'~', b'\x1b[A', b'\x7f', b'\x03']


@pytest.mark.parametrize('key, text, modifiers, expected', [
    (Key.Key_Backtab, '', SHIFT, b'\x1b[Z'), (Key.Key_Left, '', CTRL, b'\x1b[1;5D'),
    (Key.Key_F, 'f', ALT, b'\x1bf'),
])
def test_overridden_send_does_not_see_keys_with_modifiers(window, session, monkeypatch, key,
                                                          text, modifiers, expected):
    # send() has no way to express these keys
    set_platform(monkeypatch, 'linux')
    sent = []

    class Subclass(TerminalWidget):
        def send(self, s):
            sent.append(s)
            super().send(s)

    press(Subclass(session, parent=window), key, text, modifiers)
    assert sent == []
    assert session.written == [expected]


def test_alt_opens_a_menu_of_the_application(qapp, session):
    window = QtWidgets.QMainWindow()
    try:
        widget = TerminalWidget(session, parent=window)
        window.setCentralWidget(widget)
        menu = window.menuBar().addMenu('&Options')
        menu.addAction('Font')
        opened = []
        menu.aboutToShow.connect(lambda: opened.append(True))
        window.show()
        window.activateWindow()
        widget.setFocus()
        QtWidgets.QApplication.processEvents()
        assert widget.hasFocus()
        press(widget, Key.Key_F, 'f', ALT)
        assert (opened, session.written) == ([], [b'\x1bf'])
        press(widget, Key.Key_O, 'o', ALT)
        assert (opened, session.written) == ([True], [b'\x1bf'])
        menu.close()
    finally:
        window.close()
        window.deleteLater()


def test_sent_keys_are_not_logged(widget, caplog):
    caplog.set_level('DEBUG')
    caplog.clear()
    press(widget, Key.Key_F, 'f', ALT)
    press(widget, Key.Key_Left, '', CTRL)
    assert caplog.records == []


# Debug output

def test_debug_output_does_not_contain_text(widget, clipboard, monkeypatch, caplog, capsys):
    monkeypatch.setattr('aqterm.terminal.DEBUG', True)
    caplog.set_level('DEBUG')
    show(widget, b'secret words')
    press(widget, Key.Key_CapsLock)
    double_click(widget, *cell_center(widget, 2, 0))
    drag(widget, (0, 2), (6 * widget._char_width, 2))
    assert clipboard.content == 'secret'
    assert 'Key_CapsLock' in caplog.text
    assert '6 characters' in caplog.text
    assert 'secret' not in caplog.text
    assert capsys.readouterr().out == ''


# History

def numbered_lines(start, stop):
    return b''.join(b'line %d\r\n' % i for i in range(start, stop))


def line_numbers(lines):
    """Return the numbers of the "line N" lines, without empty lines."""
    texts = [''.join(item for item in line if isinstance(item, str)) for line in lines]
    return [int(text.split()[1]) for text in texts if text.strip()]


@pytest.mark.parametrize('size', [64, 1024, 4096, 32768])
def test_no_lines_are_lost(widget, session, size):
    data = numbered_lines(0, 1500)
    for start in range(0, len(data), size):
        session.dataReceived.emit(data[start:start + size])
    wait_until_shown(widget)
    # The cursor is on an empty last row
    left_screen = 1500 - (widget.row_count() - 1)
    history = line_numbers(widget._screen_history)
    assert history == list(range(left_screen - 1000, left_screen))
    assert line_numbers(widget._screen) == list(range(left_screen, 1500))


@pytest.mark.parametrize('data', [
    b'\x1b[?47h' + numbered_lines(0, 200),
    b'\x1b[?1049h' + numbered_lines(0, 200),
    b'\x1b[1;1H\x1b[5M',
], ids=['alternate screen', 'alternate screen 1049', 'deleted lines'])
def test_other_scrolling_adds_no_history(widget, session, data):
    show(widget, numbered_lines(0, 5))
    show(widget, data)
    assert widget._screen_history == []
    assert widget.scrollBar.maximum() == 0


def test_scroll_bar_covers_the_history(widget, session):
    show(widget, numbered_lines(0, 200))
    assert widget.scrollBar.maximum() == len(widget._screen_history) > 0
    assert widget.scrollBar.value() == widget.scrollBar.maximum()
    widget.scrollBar.setValue(0)
    widget.grab()
    assert widget.text().splitlines()[0].rstrip() == 'line 0'


@pytest.mark.parametrize('data', [
    b'text',
    b'\x1b[?47h' + numbered_lines(0, 200),
    b'\x1b[?1049h' + numbered_lines(0, 200),
], ids=['text', 'alternate screen', 'alternate screen 1049'])
def test_view_stays_when_no_lines_are_saved(widget, session, data):
    show(widget, numbered_lines(0, 200))
    widget.scrollBar.setValue(5)
    show(widget, data)
    assert widget.scrollBar.value() == 5


def test_text_and_cursor_come_back_after_a_full_screen_program(widget, session):
    show(widget, numbered_lines(0, 200) + b'\x1b[31mprompt> ')
    screen, history = list(widget._screen), list(widget._screen_history)
    cursor, maximum = widget._cursor_rect, widget.scrollBar.maximum()
    assert maximum > 0
    show(widget, b'\x1b[?1049h\x1b[44m\x1b[2J\x1b[H' + numbered_lines(500, 700))
    assert 500 < min(line_numbers(widget._screen))
    assert widget._cursor_rect != cursor
    show(widget, b'\x1b[?1049l')
    assert widget._screen == screen
    assert widget._screen_history == history
    assert widget._cursor_rect == cursor
    assert widget.scrollBar.maximum() == widget.scrollBar.value() == maximum


def test_view_moves_to_the_newest_line(widget, session):
    show(widget, numbered_lines(0, 200))
    widget.scrollBar.setValue(5)
    show(widget, b'\r\n')
    assert widget.scrollBar.value() == widget.scrollBar.maximum()


def test_dropped_history_is_logged_without_text(widget, session, caplog):
    with caplog.at_level('DEBUG'):
        show(widget, numbered_lines(0, 900))
        assert 'history' not in caplog.text
        show(widget, numbered_lines(900, 1500))
    # The lines may arrive in several refreshes
    added = [int(n) for n in re.findall(r'Added (\d+) lines to the history, dropped', caplog.text)]
    dropped = [int(n) for n in re.findall(r'dropped (\d+) old lines', caplog.text)]
    left_screen = 1500 - (widget.row_count() - 1)
    assert sum(dropped) == left_screen - 1000
    assert sum(dropped) <= sum(added) <= 600
    assert 'line 9' not in caplog.text


# Processing output

def screen_text(widget):
    lines = [''.join(item for item in line if isinstance(item, str)) for line in widget._screen]
    return '\n'.join(line.rstrip() for line in lines).rstrip()


@pytest.fixture
def refreshes(widget, monkeypatch):
    """The times when the widget refreshed its screen."""
    times = []
    dump = widget.terminal.dump
    monkeypatch.setattr(widget.terminal, 'dump', lambda: times.append(time.monotonic()) or dump())
    return times


# Processing this takes much longer than one slice
LARGE_OUTPUT = numbered_lines(0, 20000)


def test_output_after_a_pause_is_shown_at_once(widget, session):
    show(widget, b'a')
    time.sleep(0.03)
    session.dataReceived.emit(b'b')
    assert screen_text(widget) == 'ab'


def test_refreshes_at_most_once_per_frame(widget, session, refreshes):
    start = time.monotonic()
    count = 0
    while time.monotonic() < start + 0.2:
        session.dataReceived.emit(b'%d\r' % count)
        count += 1
        QtWidgets.QApplication.processEvents()
    wait_until_shown(widget)
    # One more for the first refresh
    assert 2 <= len(refreshes) <= (refreshes[-1] - start) / 0.016 + 1
    assert count > 2 * len(refreshes)
    assert screen_text(widget) == str(count - 1)


def test_many_small_chunks_do_not_block_the_keyboard(widget, session):
    # A session can send many chunks without returning to the event loop
    chunks = LARGE_OUTPUT.splitlines(keepends=True)[:3000]
    for chunk in chunks:
        session.dataReceived.emit(chunk)
    # Processing all of them now would take much longer than one slice
    assert widget._waiting_size > sum(map(len, chunks)) / 2
    event = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, Key.Key_C,
                            QtCore.Qt.KeyboardModifier.ControlModifier, '\x03')
    QtWidgets.QApplication.postEvent(widget, event)
    QtWidgets.QApplication.processEvents()
    assert session.written == [b'\x03']
    assert widget._waiting
    wait_until_shown(widget)
    assert line_numbers(widget._screen)[-1] == 2999


def test_large_output_does_not_block_the_keyboard(widget, session):
    session.dataReceived.emit(LARGE_OUTPUT)
    assert widget._waiting
    event = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, Key.Key_C,
                            QtCore.Qt.KeyboardModifier.ControlModifier, '\x03')
    QtWidgets.QApplication.postEvent(widget, event)
    QtWidgets.QApplication.processEvents()
    assert session.written == [b'\x03']
    assert widget._waiting


@pytest.mark.parametrize('size', [100, 5000, len(LARGE_OUTPUT)])
def test_output_is_processed_in_order(window, pausable_session, size):
    widget = create_widget(window, pausable_session)
    data = LARGE_OUTPUT[:100000] + b'\x1b[31mend'
    expected = Terminal(widget.column_count(), widget.row_count())
    expected.write(data)
    for start in range(0, len(data), size):
        pausable_session.output(data[start:start + size])
        if start % 7 == 0:
            QtWidgets.QApplication.processEvents()
    wait_until_shown(widget)
    assert widget._screen == expected.dump()[1]
    assert widget._screen_history == expected.take_history()
    assert pausable_session.unsent == []


def test_replies_are_sent_in_order_before_the_refresh(widget, session, monkeypatch):
    events = []
    dump = widget.terminal.dump
    monkeypatch.setattr(widget.terminal, 'dump', lambda: events.append('refresh') or dump())
    monkeypatch.setattr(session, 'write', events.append)
    time.sleep(0.03)
    session.dataReceived.emit(b'\x1b[6n' + b' ' * 600 + b'\x1b[2;1H\x1b[6n')
    assert events == [b'\x1b[1;1R', b'\x1b[2;1R', 'refresh']


def test_reading_pauses_while_much_output_is_waiting(window, pausable_session, caplog):
    caplog.set_level('DEBUG', logger='aqterm')
    widget = create_widget(window, pausable_session)
    pausable_session.output(b'secret' * 5000)
    assert pausable_session.calls == []
    wait_until_shown(widget)
    pausable_session.output(b'secret' * 10000)
    assert pausable_session.calls == ['pause']
    wait_until_shown(widget)
    assert pausable_session.calls == ['pause', 'resume']
    assert '60000 bytes' in caplog.text
    assert 'secret' not in caplog.text


def test_session_that_cannot_pause(widget, session):
    for start in range(0, 100000, 20000):
        session.dataReceived.emit(LARGE_OUTPUT[start:start + 20000])
    wait_until_shown(widget)
    assert line_numbers(widget._screen)


def test_output_continues_after_an_exception(window, pausable_session, monkeypatch):
    widget = create_widget(window, pausable_session)
    errors = []

    def fail(data):
        raise OSError('write failed')

    with monkeypatch.context() as patch:
        # This also replaces the check for unhandled exceptions in conftest.py
        patch.setattr(sys, 'excepthook', lambda *exc_info: errors.append(exc_info[1]))
        patch.setattr(pausable_session, 'write', fail)
        # The last piece of the output raises, while the session is paused
        pausable_session.output(b'x' * 40000 + b'\x1b[6n')
        wait_until_shown(widget)
    assert [str(error) for error in errors] == ['write failed']
    assert not pausable_session.paused
    pausable_session.output(b'\x1b[2J\x1b[Hafter')
    wait_until_shown(widget)
    assert screen_text(widget) == 'after'


def test_resize_keeps_output_that_is_not_shown_yet(widget, session):
    show(widget, b'a')
    session.dataReceived.emit(b'b')
    # Let the widget process the next chunk at once
    QtWidgets.QApplication.processEvents()
    session.dataReceived.emit(b'c')
    resize(widget, 500, 400)
    wait_until_shown(widget)
    assert screen_text(widget) == 'abc'


# Text after resizing

def all_text(widget):
    """Return the rows of the scrollback and of the screen, without blank rows at the end."""
    rows = [''.join(item for item in line if isinstance(item, str)).rstrip()
            for line in widget._screen_history + widget._screen]
    return '\n'.join(rows).rstrip('\n').split('\n')


def assert_view_at_the_end(widget):
    assert len(widget._screen) == widget.row_count()
    assert widget.scrollBar.maximum() == len(widget._screen_history)
    assert widget.scrollBar.value() == widget._history_index == widget.scrollBar.maximum()


@pytest.mark.parametrize('height', [150, 300, 900])
def test_text_is_kept_when_the_height_changes(widget, height):
    show(widget, numbered_lines(0, 100) + b'>')
    text = all_text(widget)
    resize(widget, 800, height)
    # The screen is refreshed at once, and no line appears twice
    assert all_text(widget) == text
    assert_view_at_the_end(widget)
    show(widget, b'x\r\nend')
    assert all_text(widget) == text[:-1] + ['>x', 'end']
    assert_view_at_the_end(widget)


def test_text_is_wrapped_when_the_width_changes(widget):
    columns = widget.column_count()
    long_line = ('0123456789' * 100)[:columns * 2 - 5]
    show(widget, numbered_lines(0, 100) + long_line.encode() + b'\r\n>')
    text = all_text(widget)
    resize(widget, 400, 600)
    narrow = widget.column_count()
    wrapped = [long_line[i:i + narrow] for i in range(0, len(long_line), narrow)]
    assert all_text(widget) == [f'line {i}' for i in range(100)] + wrapped + ['>']
    assert_view_at_the_end(widget)
    resize(widget, 800, 600)
    assert all_text(widget) == text


@pytest.mark.parametrize('zoom', ['zoom_in', 'zoom_out'])
def test_text_is_kept_when_zooming(widget, zoom):
    show(widget, numbered_lines(0, 100) + b'>')
    text = all_text(widget)
    size = engine_size(widget)
    for _ in range(3):
        getattr(widget, zoom)()
    assert engine_size(widget) != size
    assert all_text(widget) == text
    assert_view_at_the_end(widget)
    # The cursor is still behind the last character
    assert widget._cursor_rect.topLeft() == QtCore.QPoint(
        widget._char_width, widget._cursor_row * widget._char_height)
    widget.repaint()
    assert widget.text().rstrip().endswith('\n>')


def test_resizing_moves_the_view_to_the_newest_line(widget):
    show(widget, numbered_lines(0, 200))
    widget.scrollBar.setValue(5)
    resize(widget, 800, 400)
    assert_view_at_the_end(widget)


def test_resizing_removes_the_selection(widget, clipboard):
    show(widget, b'hello world')
    double_click(widget, *cell_center(widget, 1, 0))
    assert widget._selection
    # The grid does not change
    resize(widget, 800, widget.row_count() * widget._char_height)
    assert widget._selection
    resize(widget, 500, 600)
    assert not widget._selection


def test_resize_with_much_waiting_output(window, pausable_session):
    widget = create_widget(window, pausable_session)
    pausable_session.output(numbered_lines(0, 900))
    assert widget._waiting
    for width in [500, 300, 700]:
        resize(widget, width, 400)
    wait_until_shown(widget)
    assert line_numbers(widget._screen_history + widget._screen) == list(range(900))
    assert_view_at_the_end(widget)


def test_text_is_kept_after_the_session_closed(widget, session):
    show(widget, b'last output')
    session.sessionClosed.emit(None)
    resize(widget, 500, 400)
    assert all_text(widget) == ['last output']
    assert_view_at_the_end(widget)


def test_text_is_kept_by_default(widget):
    assert widget.keep_text_on_resize is True


@pytest.fixture
def clearing_widget(window, session):
    return create_widget(window, session, keep_text_on_resize=False)


def test_resizing_without_keeping_the_text(clearing_widget):
    widget = clearing_widget
    show(widget, numbered_lines(0, 200) + b'>')
    history = widget._screen_history[:]
    assert history
    widget.scrollBar.setValue(5)
    widget._selection = [(0, 0, 4, 1)]
    resize(widget, 400, 300)
    # The scrollback, the view, and the selection stay
    assert widget._screen_history == history
    assert widget.scrollBar.value() == 5
    assert widget._selection
    show(widget, b'new')
    assert screen_text(widget) == 'new'
    assert widget._screen_history == history


def test_keeping_the_text_can_be_changed_while_running(clearing_widget):
    widget = clearing_widget
    show(widget, numbered_lines(0, 100) + b'>')
    text = all_text(widget)
    widget.keep_text_on_resize = True
    resize(widget, 500, 300)
    assert all_text(widget) == text
    assert_view_at_the_end(widget)
    widget.keep_text_on_resize = False
    resize(widget, 600, 400)
    show(widget, b'new')
    assert screen_text(widget) == 'new'


# Closing with waiting output

@pytest.fixture
def closed(widget):
    """The text on the screen each time the widget reported a closed session."""
    texts = []
    widget.sessionClosed.connect(lambda: texts.append(screen_text(widget)))
    return texts


def process_events(seconds=0.05):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.001)


def test_closed_session_is_reported_at_once_without_waiting_output(widget, session, closed):
    show(widget, b'text')
    session.sessionClosed.emit(None)
    assert closed == ['text']


def test_last_output_is_shown_when_the_closed_session_is_reported(widget, session, closed):
    show(widget, b'$ exit')
    # The second chunk arrives before the next refresh, and nothing is waiting afterwards
    for data in [b'\r\n', b'logout']:
        session.dataReceived.emit(data)
        QtWidgets.QApplication.processEvents()
    assert not widget._waiting
    session.sessionClosed.emit(None)
    assert closed == ['$ exit\nlogout']


def test_session_that_closes_during_a_reply(widget, session, closed, monkeypatch):
    # The host asks for the cursor position, and the session ends while the reply is sent
    monkeypatch.setattr(session, 'write', lambda data: session.sessionClosed.emit(None))
    session.dataReceived.emit(b'last\x1b[6n')
    wait_until_shown(widget)
    assert closed == ['last']


def test_closed_session_is_reported_after_the_last_output(widget, session, closed):
    session.dataReceived.emit(LARGE_OUTPUT[:100000] + b'\x1b[2J\x1b[Hend')
    session.sessionClosed.emit(None)
    assert closed == []
    # The session is gone, so nothing is sent to it anymore
    widget.send('x')
    wait_until_shown(widget)
    process_events()
    assert closed == ['end']
    assert session.written == []


@pytest.mark.parametrize('stop', [TerminalWidget.stop, TerminalWidget.close])
def test_stop_discards_waiting_output(widget, session, closed, caplog, stop):
    caplog.set_level('DEBUG', logger='aqterm')
    session.dataReceived.emit(LARGE_OUTPUT)
    waiting = widget._waiting_size
    stop(widget)
    assert session.close_count == 1
    process_events()
    assert not widget._waiting
    assert 'line 19999' not in screen_text(widget)
    assert 'Discarded %d bytes' % waiting in caplog.text
    session.sessionClosed.emit(None)
    assert len(closed) == 1


@pytest.mark.parametrize('stop', [TerminalWidget.stop, TerminalWidget.close])
def test_stop_after_the_session_closed(widget, session, closed, stop):
    session.dataReceived.emit(LARGE_OUTPUT)
    session.sessionClosed.emit(None)
    stop(widget)
    stop(widget)
    # Callers do not expect the signal, which can remove the widget, during the call
    assert closed == []
    process_events()
    assert len(closed) == 1
    assert 'line 19999' not in closed[0]


def test_output_after_stop_is_complete(widget, session):
    session.dataReceived.emit(LARGE_OUTPUT)
    widget.stop()
    show(widget, b'\x1b[2J\x1b[Hafter')
    assert screen_text(widget) == 'after'
    assert widget._waiting_size == 0


def test_closed_session_is_reported_once_if_more_output_arrives(widget, session, closed):
    session.dataReceived.emit(LARGE_OUTPUT[:50000])
    session.sessionClosed.emit(None)
    wait_until_shown(widget)
    session.dataReceived.emit(b'more')
    wait_until_shown(widget)
    process_events()
    assert len(closed) == 1


def test_deleting_the_widget_with_waiting_output(window, session):
    # conftest.py fails the test if a timer raises
    widget = create_widget(window, session)
    session.dataReceived.emit(LARGE_OUTPUT)
    session.sessionClosed.emit(None)
    widget.close()
    widget.deleteLater()
    QtWidgets.QApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete.value)
    process_events()


# Mouse reporting

LEFT = QtCore.Qt.MouseButton.LeftButton
MIDDLE = QtCore.Qt.MouseButton.MiddleButton
RIGHT = QtCore.Qt.MouseButton.RightButton
NO_BUTTON = QtCore.Qt.MouseButton.NoButton
NO_KEY = QtCore.Qt.KeyboardModifier.NoModifier
SHIFT = QtCore.Qt.KeyboardModifier.ShiftModifier
CTRL = QtCore.Qt.KeyboardModifier.ControlModifier
ALT = QtCore.Qt.KeyboardModifier.AltModifier

DRAGS = b'\x1b[?1002h'
SGR_DRAGS = b'\x1b[?1002;1006h'


class Mouse:
    """Send the events that Qt sends for a real mouse. Positions are cells."""

    def __init__(self, widget):
        self.widget = widget
        self.held = NO_BUTTON

    def _send(self, event_type, cell, button, modifiers):
        event = mouse_event(event_type, *cell_center(self.widget, *cell), button, self.held,
                            modifiers)
        QtWidgets.QApplication.sendEvent(self.widget, event)

    def press(self, cell, button=LEFT, modifiers=NO_KEY,
              event_type=QtCore.QEvent.Type.MouseButtonPress):
        self.held |= button
        self._send(event_type, cell, button, modifiers)

    def release(self, cell, button=LEFT, modifiers=NO_KEY):
        self.held &= ~button
        self._send(QtCore.QEvent.Type.MouseButtonRelease, cell, button, modifiers)

    def move(self, cell, modifiers=NO_KEY):
        self._send(QtCore.QEvent.Type.MouseMove, cell, NO_BUTTON, modifiers)

    def click(self, cell, button=LEFT, modifiers=NO_KEY):
        self.press(cell, button, modifiers)
        self.release(cell, button, modifiers)


@pytest.fixture
def mouse(widget, clipboard):
    return Mouse(widget)


def scroll_back(widget):
    show(widget, numbered_lines(0, 100))
    widget.scrollBar.setValue(0)


def end_session(widget):
    widget.session.sessionClosed.emit(None)


# Who gets the mouse: data from the program, the option, an action, a key, and the answer
MOUSE_OWNERS = [
    pytest.param(b'', True, None, NO_KEY, False, id='tracking off'),
    pytest.param(b'\x1b[?1006h', True, None, NO_KEY, False, id='only the format'),
    pytest.param(SGR_DRAGS, False, None, NO_KEY, False, id='option off'),
    pytest.param(SGR_DRAGS, True, end_session, NO_KEY, False, id='session ended'),
    pytest.param(SGR_DRAGS, True, None, SHIFT, False, id='shift'),
    pytest.param(SGR_DRAGS, True, None, SHIFT | CTRL, False, id='shift and ctrl'),
    pytest.param(SGR_DRAGS, True, scroll_back, NO_KEY, False, id='scrolled back'),
    pytest.param(SGR_DRAGS, True, None, NO_KEY, True, id='program'),
    pytest.param(SGR_DRAGS, True, None, ALT, True, id='program with alt'),
]


@pytest.mark.parametrize('data, option, action, modifiers, program', MOUSE_OWNERS)
def test_who_gets_the_buttons(widget, session, mouse, data, option, action, modifiers, program):
    show(widget, b'some text\r\n' + data)
    widget.mouse_reporting = option
    if action:
        action(widget)
    mouse.press((1, 0), modifiers=modifiers)
    mouse.move((4, 0), modifiers=modifiers)
    mouse.release((4, 0), modifiers=modifiers)
    assert len(session.written) == (3 if program else 0)
    assert bool(widget._selection) is not program


def test_mouse_reporting_option(window, session):
    widget = create_widget(window, session, mouse_reporting=False)
    show(widget, SGR_DRAGS)
    Mouse(widget).click((0, 0))
    assert session.written == []
    widget.mouse_reporting = True
    Mouse(widget).click((0, 0))
    assert session.written == [b'\x1b[<0;1;1M', b'\x1b[<0;1;1m']


def test_mouse_reporting_is_on_by_default(widget):
    assert widget.mouse_reporting is True


@pytest.mark.parametrize('data, expected', [
    (SGR_DRAGS, [b'\x1b[<2;3;2M', b'\x1b[<34;4;2M', b'\x1b[<34;6;5M', b'\x1b[<2;6;5m']),
    (DRAGS, [b'\x1b[M"#"', b'\x1b[MB$"', b'\x1b[MB&%', b'\x1b[M#&%']),
    (b'\x1b[?1000h', [b'\x1b[M"#"', b'\x1b[M#&%']),
])
def test_drag_is_reported(widget, session, mouse, data, expected):
    show(widget, data)
    mouse.press((2, 1), RIGHT)
    for cell in [(2, 1), (3, 1), (3, 1), (5, 4), (5, 4)]:
        mouse.move(cell)
    mouse.release((5, 4), RIGHT)
    mouse.move((7, 7))
    assert session.written == expected


def test_modifiers_are_reported(widget, session, mouse):
    show(widget, SGR_DRAGS)
    mouse.press((0, 0), modifiers=CTRL)
    mouse.move((1, 0), modifiers=ALT)
    mouse.release((1, 0), modifiers=CTRL | ALT)
    assert session.written == [b'\x1b[<16;1;1M', b'\x1b[<40;2;1M', b'\x1b[<24;2;1m']


def test_drag_outside_the_widget(widget, session, mouse):
    show(widget, SGR_DRAGS)
    mouse.press((1, 1))
    mouse.move((-5, -3))
    mouse.move((-8, -3))
    mouse.move((500, 500))
    mouse.release((600, 600))
    end = b'%d;%d' % (widget.column_count(), widget.row_count())
    assert session.written == [b'\x1b[<0;2;2M', b'\x1b[<32;1;1M', b'\x1b[<32;' + end + b'M',
                               b'\x1b[<0;' + end + b'm']


def test_two_buttons(widget, session, mouse):
    show(widget, SGR_DRAGS)
    mouse.press((0, 0), LEFT)
    mouse.press((0, 0), RIGHT)
    mouse.move((1, 0))
    mouse.release((1, 0), RIGHT)
    mouse.move((2, 0))
    mouse.release((2, 0), LEFT)
    assert session.written == [b'\x1b[<0;1;1M', b'\x1b[<2;1;1M', b'\x1b[<34;2;1M',
                               b'\x1b[<2;2;1m', b'\x1b[<32;3;1M', b'\x1b[<0;3;1m']


def turn_option_off(widget):
    widget.mouse_reporting = False


@pytest.mark.parametrize('action, modifiers', [
    (None, SHIFT), (turn_option_off, NO_KEY), (scroll_back, NO_KEY),
])
def test_program_keeps_its_drag(widget, session, mouse, action, modifiers):
    show(widget, b'some text' + SGR_DRAGS)
    mouse.press((0, 0))
    if action:
        action(widget)
    mouse.move((3, 0), modifiers=modifiers)
    mouse.release((3, 0), modifiers=modifiers)
    assert len(session.written) == 3
    assert not widget._selection


def test_user_keeps_a_drag_after_releasing_shift(widget, session, mouse, clipboard):
    show(widget, b'some text' + SGR_DRAGS)
    drag_start, drag_end = (0, 0), (3, 0)
    mouse.press(drag_start, modifiers=SHIFT)
    mouse.move(drag_end)
    mouse.release(drag_end)
    assert session.written == []
    assert clipboard.content.startswith('som')


def test_tracking_turned_off_during_a_drag(widget, session, mouse):
    show(widget, b'some text' + SGR_DRAGS)
    mouse.press((0, 0))
    show(widget, b'\x1b[?1002l')
    mouse.move((3, 0))
    mouse.release((3, 0))
    assert len(session.written) == 1
    assert not widget._selection


def test_session_ends_during_a_drag(widget, session, mouse, caplog):
    show(widget, b'some text' + SGR_DRAGS)
    mouse.press((0, 0))
    end_session(widget)
    session.written.clear()
    caplog.set_level('DEBUG')
    mouse.move((3, 0))
    mouse.move((4, 0))
    mouse.release((4, 0))
    assert session.written == []
    assert caplog.records == []
    assert not widget._selection


def test_session_that_ends_during_a_report(widget, session, mouse, monkeypatch):
    show(widget, SGR_DRAGS)
    monkeypatch.setattr(session, 'write', lambda data: session.sessionClosed.emit(None))
    mouse.press((0, 0))
    mouse.move((3, 0))
    mouse.release((3, 0))
    assert widget.session is None


def test_last_output_turns_tracking_on(widget, session, mouse, clipboard):
    session.dataReceived.emit(b'some text' + SGR_DRAGS)
    end_session(widget)
    wait_until_shown(widget)
    widget.repaint()
    mouse.press((0, 0))
    mouse.move((3, 0))
    assert session.written == []
    assert clipboard.content.startswith('som')


def test_reported_middle_click_does_not_paste(widget, session, mouse, clipboard):
    clipboard.content = 'pasted'
    show(widget, SGR_DRAGS)
    mouse.click((0, 0), MIDDLE)
    assert session.written == [b'\x1b[<1;1;1M', b'\x1b[<1;1;1m']
    mouse.click((0, 0), MIDDLE, SHIFT)
    assert session.written[2:] == [b'pasted']


def test_other_buttons_are_not_reported(widget, session, mouse):
    show(widget, SGR_DRAGS)
    mouse.click((0, 0), QtCore.Qt.MouseButton.BackButton)
    assert session.written == []


def test_mouse_reports_are_not_logged(widget, mouse, caplog):
    show(widget, SGR_DRAGS)
    caplog.set_level('DEBUG')
    mouse.press((0, 0))
    mouse.move((1, 0))
    mouse.release((1, 0))
    assert caplog.records == []


def test_lost_release_is_sent_later(widget, session, mouse, clipboard):
    show(widget, b'some text' + SGR_DRAGS)
    mouse.press((5, 2))
    mouse.move((6, 2))
    mouse.held = NO_BUTTON   # a dialog got the release
    session.written.clear()
    mouse.press((0, 0), modifiers=SHIFT)
    assert session.written == [b'\x1b[<0;7;3m']
    mouse.move((3, 0), modifiers=SHIFT)
    assert len(session.written) == 1
    assert clipboard.content.startswith('som')


def test_lost_release_before_a_movement(widget, session, mouse):
    show(widget, SGR_DRAGS)
    mouse.press((5, 2), LEFT)
    mouse.press((5, 2), RIGHT)
    mouse.held = RIGHT
    session.written.clear()
    mouse.move((6, 2))
    assert session.written == [b'\x1b[<0;6;3m', b'\x1b[<34;7;3M']


def test_position_just_before_the_edge_of_a_cell(widget, session):
    show(widget, SGR_DRAGS)
    x, y = 3 * widget._char_width - 0.1, 2 * widget._char_height - 0.1
    event = mouse_event(QtCore.QEvent.Type.MouseButtonPress, x, y)
    QtWidgets.QApplication.sendEvent(widget, event)
    assert session.written == [b'\x1b[<0;3;2M']


def test_reported_press_removes_the_selection_at_once(widget, mouse, monkeypatch):
    show(widget, b'some text' + SGR_DRAGS)
    mouse.press((0, 0), modifiers=SHIFT)
    mouse.move((3, 0), modifiers=SHIFT)
    mouse.release((3, 0), modifiers=SHIFT)
    assert widget._selection
    updates = []
    monkeypatch.setattr(widget, 'update', lambda: updates.append(widget._selection))
    mouse.press((5, 5))
    assert updates == [None]


@pytest.fixture
def legacy_widget(widget, mouse):
    """A widget that is wider than the legacy format can express."""
    widget.resize(260 * widget._char_width, 600)
    QtWidgets.QApplication.processEvents()
    assert widget.column_count() > 231
    show(widget, DRAGS)
    return widget


def test_legacy_press_past_the_limit(legacy_widget, session, mouse):
    mouse.press((223, 0))
    mouse.move((10, 0))
    mouse.release((10, 0))
    mouse.click((223, 0), RIGHT)
    assert session.written == []
    assert not legacy_widget._selection


def test_legacy_press_past_the_limit_after_a_selection(legacy_widget, session, mouse):
    show(legacy_widget, b'some text')
    mouse.press((0, 0), modifiers=SHIFT)
    mouse.move((3, 0), modifiers=SHIFT)
    mouse.release((3, 0), modifiers=SHIFT)
    assert legacy_widget._selection
    mouse.press((223, 0))
    mouse.move((5, 0))
    assert session.written == []
    assert not legacy_widget._selection


def test_legacy_drag_past_the_limit(legacy_widget, session, mouse):
    mouse.press((219, 0))
    for col in range(220, 231):
        mouse.move((col, 0))
    mouse.release((230, 0))
    columns = [report[4] - 32 for report in session.written]
    assert columns == [220, 221, 222, 223, 223]


@pytest.mark.parametrize('data, first, last', [
    (b'\x1b[?1005h', b'\x1b[M \xc4\x80!', b'\x1b[M#\xc4\x86!'),
    (b'\x1b[?1015h', b'\x1b[32;224;1M', b'\x1b[35;230;1M'),
])
def test_drag_past_the_legacy_limit(legacy_widget, session, mouse, data, first, last):
    show(legacy_widget, data)
    mouse.press((223, 0))
    for col in range(224, 230):
        mouse.move((col, 0))
    mouse.release((229, 0))
    assert len(session.written) == 8
    assert (session.written[0], session.written[-1]) == (first, last)


# Mouse reports in pixels

PIXEL_DRAGS = b'\x1b[?1002;1016h'
PIXEL_MOVES = b'\x1b[?1003;1016h'


def send_at(widget, event_type, x, y, button=NO_BUTTON, buttons=NO_BUTTON, modifiers=NO_KEY):
    event = mouse_event(event_type, x, y, button, buttons, modifiers)
    QtWidgets.QApplication.sendEvent(widget, event)


def move_to(widget, x, y, buttons=NO_BUTTON, modifiers=NO_KEY):
    send_at(widget, QtCore.QEvent.Type.MouseMove, x, y, NO_BUTTON, buttons, modifiers)


def test_click_and_drag_in_pixels(widget, session):
    show(widget, PIXEL_DRAGS)
    send_at(widget, QtCore.QEvent.Type.MouseButtonPress, 30, 40, LEFT, LEFT)
    move_to(widget, 31, 40, LEFT)
    move_to(widget, 31, 42, LEFT)
    send_at(widget, QtCore.QEvent.Type.MouseButtonRelease, 33, 45, LEFT)
    assert session.written == [
        b'\x1b[<0;31;41M', b'\x1b[<32;32;41M', b'\x1b[<32;32;43M', b'\x1b[<0;34;46m']


def test_wheel_in_pixels(widget, session):
    show(widget, PIXEL_DRAGS)
    turn_wheel(widget, 120, (3, 2))
    x, y = cell_center(widget, 3, 2)
    assert session.written == [b'\x1b[<64;%d;%dM' % (x + 1, y + 1)]


def test_movement_is_reported_once_for_each_pixel(widget, session):
    show(widget, PIXEL_MOVES)
    for x, y in [(30, 40), (30, 40), (30.9, 40.9), (30, 40), (31, 40), (31, 41)]:
        move_to(widget, x, y)
    move_to(widget, 31, 41, modifiers=CTRL)
    assert session.written == [b'\x1b[<35;31;41M', b'\x1b[<35;32;41M', b'\x1b[<35;32;42M']


def test_pixels_are_limited_to_the_text(widget, session):
    resize(widget, 805, 605)
    width, height = text_area(widget)
    show(widget, PIXEL_DRAGS)
    send_at(widget, QtCore.QEvent.Type.MouseButtonPress, 0, 0, LEFT, LEFT)
    move_to(widget, -5, -0.5, LEFT)
    move_to(widget, width - 1, height - 1, LEFT)
    move_to(widget, width, height, LEFT)
    move_to(widget, 5000, 5000, LEFT)
    assert session.written == [b'\x1b[<0;1;1M', b'\x1b[<32;%d;%dM' % (width, height)]


def test_lost_release_in_pixels(widget, session):
    show(widget, PIXEL_DRAGS)
    send_at(widget, QtCore.QEvent.Type.MouseButtonPress, 30, 40, LEFT, LEFT)
    move_to(widget, 35, 45)
    assert session.written == [b'\x1b[<0;31;41M', b'\x1b[<0;31;41m']


def test_format_change_during_movement(widget, session):
    show(widget, SGR_MOVES)
    move_to(widget, 0, 0)
    move_to(widget, 1, 0)
    show(widget, b'\x1b[?1016h')
    move_to(widget, 1, 0)
    move_to(widget, 2, 0)
    show(widget, b'\x1b[?1006h')
    move_to(widget, 3, 0)
    assert session.written == [
        b'\x1b[<35;1;1M', b'\x1b[<35;2;1M', b'\x1b[<35;3;1M']


# Mouse movement without a button

MOVES = b'\x1b[?1003h'
SGR_MOVES = b'\x1b[?1003;1006h'
BACK = QtCore.Qt.MouseButton.BackButton


def select_with_shift(mouse):
    mouse.press((0, 0), modifiers=SHIFT)
    mouse.move((3, 0), modifiers=SHIFT)
    mouse.release((3, 0), modifiers=SHIFT)


def test_mouse_tracking_is_on(widget):
    assert widget.hasMouseTracking()


@pytest.mark.parametrize('data, expected', [
    (SGR_MOVES, [b'\x1b[<35;3;2M', b'\x1b[<35;4;2M', b'\x1b[<35;6;5M']),
    (MOVES, [b'\x1b[MC#"', b'\x1b[MC$"', b'\x1b[MC&%']),
    (SGR_DRAGS, []),
    (DRAGS, []),
    (b'\x1b[?1000;1006h', []),
    (b'\x1b[?1000h', []),
    (b'', []),
])
def test_movement_is_reported_once_for_each_cell(widget, session, mouse, data, expected):
    show(widget, data)
    for cell in [(2, 1), (2, 1), (3, 1), (3, 1), (5, 4), (5, 4)]:
        mouse.move(cell)
    assert session.written == expected


@pytest.mark.parametrize('data, option, action, modifiers, program', MOUSE_OWNERS)
def test_who_gets_the_movement(widget, session, mouse, data, option, action, modifiers, program):
    show(widget, b'some text\r\n' + data.replace(b'1002', b'1003'))
    widget.mouse_reporting = option
    if action:
        action(widget)
    mouse.move((1, 0), modifiers=modifiers)
    mouse.move((4, 0), modifiers=modifiers)
    assert len(session.written) == (2 if program else 0)
    assert not widget._selection


@pytest.mark.parametrize('before, change', [
    pytest.param(SGR_MOVES, b'\x1b[?1003l' + SGR_MOVES, id='new program'),
    pytest.param(SGR_MOVES, b'\x1bc' + SGR_MOVES, id='reset'),
    pytest.param(b'\x1b[?1000;1006h', SGR_MOVES, id='from clicks'),
    pytest.param(SGR_DRAGS, SGR_MOVES, id='from drags'),
])
@pytest.mark.parametrize('click', [False, True])
def test_first_movement_after_a_mode_change(widget, session, mouse, before, change, click):
    show(widget, before)
    mouse.move((3, 3))
    if click:
        mouse.click((3, 3))
    show(widget, change)
    session.written.clear()
    mouse.move((3, 3))
    mouse.move((3, 3))
    assert session.written == [b'\x1b[<35;4;4M']


def test_first_legacy_movement_after_a_mode_change(legacy_widget, session, mouse):
    show(legacy_widget, MOVES)
    mouse.move((225, 0))
    show(legacy_widget, b'\x1b[?1003l' + MOVES)
    mouse.move((226, 0))   # the legacy format gives the same position
    assert session.written == [b'\x1b[MC\xff!'] * 2


def test_same_mode_again_does_not_repeat_a_movement(widget, session, mouse):
    show(widget, SGR_MOVES)
    mouse.move((3, 3))
    show(widget, SGR_MOVES)
    mouse.move((3, 3))
    assert len(session.written) == 1


def test_new_format_does_not_repeat_a_movement(widget, session, mouse):
    show(widget, SGR_MOVES)
    mouse.move((3, 3))
    show(widget, b'\x1b[?1015h')
    mouse.move((3, 3))
    assert len(session.written) == 1


def test_mode_change_during_a_click_is_not_a_drag(widget, session, mouse):
    show(widget, SGR_DRAGS)
    mouse.press((3, 3))
    show(widget, SGR_MOVES)
    mouse.move((3, 3))
    assert session.written == [b'\x1b[<0;4;4M']
    mouse.held = NO_BUTTON   # a lost release still has the position of the press
    mouse.move((5, 3))
    assert session.written[1:] == [b'\x1b[<0;4;4m', b'\x1b[<35;6;4M']


def test_mouse_reporting_option_applies_to_the_next_movement(widget, session, mouse):
    show(widget, SGR_MOVES)
    widget.mouse_reporting = False
    mouse.move((1, 0))
    assert session.written == []
    widget.mouse_reporting = True
    mouse.move((2, 0))
    assert session.written == [b'\x1b[<35;3;1M']
    widget.mouse_reporting = False
    mouse.move((3, 0))
    assert len(session.written) == 1


def test_movement_over_the_scroll_bar_is_not_reported(widget, session):
    show(widget, SGR_MOVES)
    for y in [100, 200]:
        event = mouse_event(QtCore.QEvent.Type.MouseMove, widget.width() - 5, y, NO_BUTTON)
        QtWidgets.QApplication.sendEvent(widget, event)
    assert session.written == []


def test_movement_around_a_drag(widget, session, mouse):
    show(widget, SGR_MOVES)
    mouse.move((1, 1))
    mouse.press((1, 1))
    mouse.move((2, 1))
    mouse.release((2, 1))
    mouse.move((2, 1))   # the release already told the position
    mouse.move((3, 1), modifiers=CTRL)
    assert session.written == [b'\x1b[<35;2;2M', b'\x1b[<0;2;2M', b'\x1b[<32;3;2M',
                               b'\x1b[<0;3;2m', b'\x1b[<51;4;2M']


@pytest.mark.parametrize('data', [b'', SGR_MOVES])
def test_back_button_does_not_change_the_selection(widget, session, mouse, clipboard, data):
    show(widget, b'some text' + data)
    select_with_shift(mouse)
    selection, copied = widget._selection, clipboard.content
    assert copied.startswith('som')
    mouse.press((3, 0), BACK)
    mouse.move((7, 0))
    mouse.release((7, 0), BACK)
    assert session.written == []
    assert widget._selection == selection
    assert clipboard.content == copied


def test_user_keeps_a_drag_with_movement_reports(widget, session, mouse, clipboard):
    show(widget, b'some text' + SGR_MOVES)
    mouse.press((0, 0), modifiers=SHIFT)
    mouse.move((2, 0), modifiers=SHIFT)
    mouse.move((3, 0))
    mouse.release((3, 0))
    assert session.written == []
    assert clipboard.content.startswith('som')


def test_lost_release_before_a_movement_without_a_button(widget, session, mouse):
    show(widget, SGR_MOVES)
    mouse.press((5, 2))
    mouse.held = NO_BUTTON
    session.written.clear()
    mouse.move((6, 2))
    assert session.written == [b'\x1b[<0;6;3m', b'\x1b[<35;7;3M']


@pytest.mark.parametrize('data, reports', [(b'', 0), (SGR_MOVES, 2)])
def test_movement_keeps_the_selection(widget, session, mouse, clipboard, data, reports):
    show(widget, b'some text' + data)
    select_with_shift(mouse)
    selection, clipboard.content = widget._selection, 'unchanged'
    assert selection
    mouse.move((6, 0))
    mouse.move((8, 2))
    assert len(session.written) == reports
    assert widget._selection == selection
    assert clipboard.content == 'unchanged'


@pytest.mark.parametrize('data, reports', [(b'', 0), (SGR_MOVES, 3)])
def test_parent_gets_no_movement(qapp, session, data, reports):
    class Parent(QtWidgets.QWidget):
        moves = 0

        def mouseMoveEvent(self, event):
            self.moves += 1

    parent = Parent()
    parent.setMouseTracking(True)
    parent.resize(1000, 800)
    parent.show()
    try:
        widget = create_widget(parent, session)
        show(widget, data)
        for x, y in [(50, 50), (100, 50), (150, 50), (900, 50)]:   # the last is outside
            QtTest.QTest.mouseMove(parent.windowHandle(), QtCore.QPoint(x, y))
            QtWidgets.QApplication.processEvents()
        assert parent.moves == 1
        assert len(session.written) == reports
    finally:
        parent.close()
        parent.deleteLater()


def test_legacy_movement_past_the_limit(legacy_widget, session, mouse):
    show(legacy_widget, MOVES)
    for col in range(224, 231):
        mouse.move((col, 0))
    assert session.written == [b'\x1b[MC\xff!']


def test_movement_is_not_logged(widget, session, mouse, caplog):
    show(widget, SGR_MOVES)
    caplog.set_level('DEBUG')
    mouse.move((1, 0))
    assert len(session.written) == 1
    end_session(widget)
    caplog.clear()
    mouse.move((2, 0))
    assert caplog.records == []


class MenuWidget(TerminalWidget):
    """Record each context menu that would open."""

    def __init__(self, *args, **options):
        self.menus = []
        super().__init__(*args, **options)
        self.customContextMenuRequested.connect(lambda pos: self.menus.append('signal'))

    def contextMenuEvent(self, event):
        self.menus.append(event.reason())


POLICIES = [QtCore.Qt.ContextMenuPolicy.DefaultContextMenu,
            QtCore.Qt.ContextMenuPolicy.CustomContextMenu]


@pytest.fixture(params=POLICIES)
def menu_widget(window, session, request):
    widget = MenuWidget(session, parent=window)
    widget.setContextMenuPolicy(request.param)
    widget.resize(800, 600)
    widget.show()
    QtWidgets.QApplication.processEvents()
    return widget


def click_in_window(widget, x, y, button, modifiers=NO_KEY):
    """Let Qt create the events, including the one for the context menu."""
    window = widget.window().windowHandle()
    QtTest.QTest.mouseClick(window, button, modifiers, QtCore.QPoint(x, y))
    QtWidgets.QApplication.processEvents()


def test_reported_right_click_opens_no_menu(menu_widget, session):
    click_in_window(menu_widget, 50, 50, RIGHT)
    without_tracking = list(menu_widget.menus)
    assert without_tracking
    menu_widget.menus.clear()

    show(menu_widget, SGR_DRAGS)
    click_in_window(menu_widget, 50, 50, RIGHT)
    assert menu_widget.menus == []
    assert len(session.written) == 2

    keyboard = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard,
                                       QtCore.QPoint(50, 50))
    QtWidgets.QApplication.sendEvent(menu_widget, keyboard)
    assert len(menu_widget.menus) == 1
    menu_widget.menus.clear()

    click_in_window(menu_widget, 50, 50, RIGHT, SHIFT)
    assert menu_widget.menus == without_tracking
    assert len(session.written) == 2


def test_right_click_on_the_scroll_bar_is_not_reported(widget, session):
    show(widget, SGR_DRAGS)
    click_in_window(widget, widget.width() - 5, 100, RIGHT)
    assert session.written == []


def test_double_click_is_reported_as_two_clicks(widget, session, clipboard):
    show(widget, b'word' + SGR_DRAGS)
    for _ in range(2):
        click_in_window(widget, 1, 1, LEFT)
    assert session.written == [b'\x1b[<0;1;1M', b'\x1b[<0;1;1m'] * 2
    assert clipboard.content == ''


def test_double_click_event_is_reported(widget, session, mouse):
    show(widget, b'word' + SGR_DRAGS)
    mouse.press((0, 0), event_type=QtCore.QEvent.Type.MouseButtonDblClick)
    mouse.release((0, 0))
    assert session.written == [b'\x1b[<0;1;1M', b'\x1b[<0;1;1m']
    assert not widget._selection


# Mouse wheel reporting

def turn_wheel(widget, delta, cell=(0, 0), modifiers=NO_KEY):
    pos = QtCore.QPointF(*cell_center(widget, *cell))
    event = QtGui.QWheelEvent(pos, pos, QtCore.QPoint(), QtCore.QPoint(0, delta),
                              NO_BUTTON, modifiers, QtCore.Qt.ScrollPhase.NoScrollPhase, False)
    event.ignore()
    QtWidgets.QApplication.sendEvent(widget, event)
    return event


WHEEL_UP = b'\x1b[<64;1;1M'
WHEEL_DOWN = b'\x1b[<65;1;1M'


@pytest.mark.parametrize('deltas, expected', [
    ([120], [WHEEL_UP]),
    ([-120], [WHEEL_DOWN]),
    ([240], [WHEEL_UP] * 2),
    ([-360], [WHEEL_DOWN] * 3),
    ([40, 40], []),
    ([40, 40, 40], [WHEEL_UP]),
    ([-50, -50, -50, -90], [WHEEL_DOWN] * 2),
    ([200, 40], [WHEEL_UP] * 2),
    ([80, -80, -40], [WHEEL_DOWN]),
    ([80, -80, 80], []),
    ([60, 0, 60], [WHEEL_UP]),      # 0 is a sideways movement
    ([-60, 0, -60], [WHEEL_DOWN]),
])
def test_wheel_steps(widget, session, deltas, expected):
    show(widget, SGR_DRAGS)
    for delta in deltas:
        assert turn_wheel(widget, delta).isAccepted()
    assert session.written == expected


def test_wheel_report_has_the_position_and_modifiers(widget, session):
    show(widget, SGR_DRAGS)
    turn_wheel(widget, 120, (4, 2), ALT)
    show(widget, b'\x1b[?1006l')
    turn_wheel(widget, -120, (4, 2))
    assert session.written == [b'\x1b[<72;5;3M', b'\x1b[Ma%#']


@pytest.mark.parametrize('data, option, action, modifiers, program', MOUSE_OWNERS)
def test_who_gets_the_wheel(widget, session, data, option, action, modifiers, program):
    show(widget, numbered_lines(0, 200) + data)
    widget.mouse_reporting = option
    if action:
        action(widget)
    # Turn the wheel in a direction in which the history can scroll
    before = widget.scrollBar.value()
    turn_wheel(widget, -120 if before == 0 else 120, modifiers=modifiers)
    assert len(session.written) == (1 if program else 0)
    assert (widget.scrollBar.value() == before) is program


def test_ctrl_wheel_zooms_with_tracking(widget, session):
    show(widget, SGR_DRAGS)
    size = widget.font().pointSize()
    turn_wheel(widget, 120, modifiers=CTRL)
    assert widget.font().pointSize() == size + 1
    turn_wheel(widget, -120, modifiers=CTRL)
    assert widget.font().pointSize() == size
    assert session.written == []


def test_program_gets_the_wheel_again_at_the_newest_line(widget, session):
    show(widget, numbered_lines(0, 200) + SGR_DRAGS)
    turn_wheel(widget, 120, modifiers=SHIFT)
    turn_wheel(widget, -120)
    assert session.written == []
    assert widget.scrollBar.value() == widget.scrollBar.maximum()
    turn_wheel(widget, -120)
    assert session.written == [WHEEL_DOWN]


@pytest.mark.parametrize('modifiers', [SHIFT, CTRL])
def test_small_wheel_steps_are_forgotten_when_the_user_gets_the_wheel(widget, session, modifiers):
    show(widget, SGR_DRAGS)
    turn_wheel(widget, -80)
    turn_wheel(widget, -40, modifiers=modifiers)
    turn_wheel(widget, -40)
    assert session.written == []


# Arrow keys from the wheel on the alternate screen

ALTERNATE = b'\x1b[?1049h'
SCROLL_OFF = b'\x1b[?1007l'
KEYS_UP = b'\x1b[A' * 3
KEYS_DOWN = b'\x1b[B' * 3
HISTORY = numbered_lines(0, 200)


@pytest.mark.parametrize('data, option, expected', [
    pytest.param(b'', True, [], id='main screen'),
    pytest.param(b'', False, [], id='main screen, option off'),
    pytest.param(SCROLL_OFF, True, [], id='main screen, mode off'),
    pytest.param(SGR_DRAGS, True, [WHEEL_UP], id='main screen, mouse'),
    pytest.param(ALTERNATE + SGR_DRAGS, True, [WHEEL_UP], id='alternate screen, mouse'),
    pytest.param(ALTERNATE + SGR_DRAGS + SCROLL_OFF, False, [WHEEL_UP], id='all off, mouse'),
    pytest.param(ALTERNATE, True, [KEYS_UP], id='alternate screen'),
    pytest.param(b'\x1b[?47h', True, [KEYS_UP], id='alternate screen of ?47'),
    pytest.param(ALTERNATE + b'\x1b[?1h', True, [b'\x1bOA' * 3], id='application keys'),
    pytest.param(ALTERNATE + SCROLL_OFF, True, [], id='mode off'),
    pytest.param(ALTERNATE, False, [], id='option off'),
    pytest.param(ALTERNATE + SCROLL_OFF, False, [], id='both off'),
    pytest.param(ALTERNATE + b'\x1b[?1049l', True, [], id='back on the main screen'),
])
def test_what_the_wheel_does(widget, session, data, option, expected):
    show(widget, HISTORY + data)
    widget.alternate_scroll = option
    before = widget.scrollBar.value()
    assert turn_wheel(widget, 120).isAccepted()
    assert session.written == expected
    # The history scrolls by as many lines as the program
    assert widget.scrollBar.value() == (before if expected else before - 3)


@pytest.mark.parametrize('action, modifiers', [
    (None, SHIFT), (None, SHIFT | CTRL), (end_session, NO_KEY),
])
def test_user_keeps_the_wheel_on_the_alternate_screen(widget, session, action, modifiers):
    show(widget, HISTORY + ALTERNATE)
    if action:
        action(widget)
    before = widget.scrollBar.value()
    turn_wheel(widget, 120, modifiers=modifiers)
    assert session.written == []
    assert widget.scrollBar.value() == before - 3


def test_wheel_over_the_scroll_bar_on_the_alternate_screen(widget, session):
    show(widget, HISTORY + ALTERNATE)
    before = widget.scrollBar.value()
    cell = (widget.scrollBar.geometry().center().x() // widget._char_width, 1)
    assert widget.scrollBar.geometry().contains(*cell_center(widget, *cell))
    turn_wheel(widget, 120, cell)
    assert session.written == []
    assert widget.scrollBar.value() == before - 3


def test_wheel_sends_keys_again_at_the_newest_line(widget, session):
    show(widget, HISTORY + ALTERNATE)
    turn_wheel(widget, 120, modifiers=SHIFT)
    turn_wheel(widget, -120)
    assert session.written == []
    assert widget.scrollBar.value() == widget.scrollBar.maximum()
    turn_wheel(widget, -120)
    assert session.written == [KEYS_DOWN]


def test_ctrl_wheel_zooms_on_the_alternate_screen(widget, session):
    show(widget, ALTERNATE)
    size = widget.font().pointSize()
    turn_wheel(widget, 120, modifiers=CTRL)
    assert widget.font().pointSize() == size + 1
    turn_wheel(widget, -120, modifiers=CTRL)
    assert widget.font().pointSize() == size
    assert session.written == []


@pytest.mark.parametrize('deltas, expected', [
    ([120], [KEYS_UP]),
    ([-120], [KEYS_DOWN]),
    ([240], [KEYS_UP * 2]),
    ([40, 40], []),
    ([40, 40, 40], [KEYS_UP]),
    ([-50, -50, -50, -90], [KEYS_DOWN] * 2),
    ([80, -80, -40], [KEYS_DOWN]),
    ([80, -80, 80], []),
    ([0], []),                      # 0 is a sideways movement
    ([60, 0, 60], [KEYS_UP]),
])
def test_wheel_steps_as_keys(widget, session, deltas, expected):
    show(widget, HISTORY + ALTERNATE)
    before = widget.scrollBar.value()
    for delta in deltas:
        assert turn_wheel(widget, delta).isAccepted()
        assert widget.scrollBar.value() == before
    assert session.written == expected


@pytest.mark.parametrize('modifiers', [ALT, CTRL | ALT])
def test_alt_does_not_change_the_keys(widget, session, modifiers):
    show(widget, ALTERNATE)
    size = widget.font().pointSize()
    turn_wheel(widget, -120, modifiers=modifiers)
    assert session.written == [KEYS_DOWN]
    assert widget.font().pointSize() == size


@pytest.mark.parametrize('modifiers', [SHIFT, CTRL])
def test_small_steps_for_keys_are_forgotten_when_the_user_gets_the_wheel(widget, session,
                                                                         modifiers):
    show(widget, ALTERNATE)
    turn_wheel(widget, -80)
    turn_wheel(widget, -40, modifiers=modifiers)
    turn_wheel(widget, -40)
    assert session.written == []


def test_alternate_scroll_option(window, session):
    widget = create_widget(window, session, alternate_scroll=False)
    show(widget, ALTERNATE)
    turn_wheel(widget, 120)
    assert session.written == []
    widget.alternate_scroll = True
    turn_wheel(widget, 120)
    assert session.written == [KEYS_UP]


def test_alternate_scroll_is_on_by_default(widget):
    assert widget.alternate_scroll is True


def test_wheel_sends_keys_if_mouse_reporting_is_off(widget, session):
    show(widget, ALTERNATE + SGR_DRAGS)
    widget.mouse_reporting = False
    turn_wheel(widget, -120)
    assert session.written == [KEYS_DOWN]
