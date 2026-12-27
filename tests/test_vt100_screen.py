"""Tests of _Screen without the public methods of Terminal.

test_vt100.py tests the effect of the sequences in detail.
"""
import array

import pytest

from aqterm import constants
from aqterm.vt100 import _Screen

BLUE = constants.SGR39 | 4


@pytest.fixture
def screen():
    return _Screen(6, 4)


def put(screen, text):
    for char in text:
        screen._print(ord(char))


def row_text(screen, y):
    """Return the cells of a row as text, with "_" for the second cell of a wide character."""
    return cells_text(screen._peek(y, 0, y + 1, screen.w))


def cells_text(row):
    return ''.join(map(chr, row[_Screen.CHARACTERS])).replace('\0', '_')


def history_text(screen):
    return [cells_text(row) for row in screen._history]


def attributes(screen, y):
    return list(screen._peek(y, 0, y + 1, screen.w)[_Screen.ATTRIBUTES])


def test_text_wraps_at_the_right_edge(screen):
    put(screen, 'abcdefgh')
    assert [row_text(screen, y) for y in range(2)] == ['abcdef', 'gh    ']
    assert (screen.cy, screen.cx) == (1, 2)


def test_the_next_character_wraps_after_a_full_row(screen):
    put(screen, 'abcdef')
    assert (screen.cy, screen.cx) == (0, 6)
    put(screen, 'g')
    assert (screen.cy, screen.cx) == (1, 1)


def test_wide_character_does_not_fit_into_the_last_column(screen):
    put(screen, 'abcde\u6f22')
    assert [row_text(screen, y) for y in range(2)] == ['abcde ', '\u6f22_    ']


@pytest.mark.parametrize('x, expected', [(1, ' x\u6f22_  '), (2, '\u6f22_x   ')])
def test_changing_half_of_a_wide_character(screen, x, expected):
    put(screen, '\u6f22\u6f22')
    screen._poke(0, x, array.array('i', [ord('x')]), array.array('q', [screen.attr]))
    assert row_text(screen, 0) == expected


def test_erasing_uses_only_the_background_color(screen):
    put(screen, 'abcdef')
    screen._set_background(4)
    screen.attr |= constants.SGR1 | constants.SGR7
    screen._erase(0, 2, 1, 6)
    assert row_text(screen, 0) == 'ab    '
    assert attributes(screen, 0) == [constants.DEFAULTSGR] * 2 + [BLUE] * 4


def test_scrolling_saves_lines_of_the_main_screen(screen):
    put(screen, 'first')
    screen._scroll_up()
    assert history_text(screen) == ['first ']
    assert row_text(screen, 0) == ' ' * 6


def test_scrolling_saves_no_lines_of_the_alternate_screen(screen):
    screen._switch_screen(True)
    put(screen, 'first')
    screen._scroll_up()
    assert history_text(screen) == []


def test_scrolling_below_the_top_saves_no_lines(screen):
    put(screen, 'aaaaaabbbbbbcccccc')
    screen._scroll_area_set(1, 3)
    screen._scroll_up()
    assert [row_text(screen, y) for y in range(3)] == ['aaaaaa', 'cccccc', ' ' * 6]
    assert history_text(screen) == []


@pytest.mark.parametrize('start, move, expected', [
    (2, '_cursor_up', 1),
    (0, '_cursor_up', 0),
    (1, '_cursor_down', 2),
    (3, '_cursor_down', 3),
])
def test_margins_stop_the_cursor(screen, start, move, expected):
    screen._scroll_area_set(1, 3)
    screen._cursor_set(start, 0)
    getattr(screen, move)(9)
    assert screen.cy == expected


def test_cursor_stays_on_the_screen(screen):
    screen._cursor_set(99, 99)
    assert (screen.cy, screen.cx) == (3, 5)
    screen._cursor_set(-1, -1)
    assert (screen.cy, screen.cx) == (0, 0)


def test_resizing_wraps_long_lines_again(screen):
    put(screen, 'abcdefgh')
    # Resizing does not wrap the line with the cursor
    screen._cursor_set(2, 0)
    screen._resize_screens(4, 4)
    assert [row_text(screen, y) for y in range(3)] == ['abcd', 'efgh', '    ']
    screen._resize_screens(8, 4)
    assert row_text(screen, 0) == 'abcdefgh'


def test_hard_reset_keeps_the_scrollback_and_replies(screen):
    put(screen, 'first')
    screen._scroll_up()
    screen._csi_DSR('5')
    put(screen, 'text')
    screen._set_background(4)
    screen._reset_hard()
    assert row_text(screen, 0) == ' ' * 6
    assert (screen.cy, screen.cx, screen.attr) == (0, 0, constants.DEFAULTSGR)
    assert history_text(screen) == ['first ']
    assert screen.vt100_out == '\x1b[0n'


@pytest.mark.parametrize('table, func, sequence', [
    ('CSI_HANDLERS', 'm', b'\x1b[1m'),
    ('ESC_HANDLERS', '7', b'\x1b7'),
])
def test_errors_in_handlers_are_not_hidden(screen, monkeypatch, table, func, sequence):
    def fail(*args):
        raise KeyError('error in the handler')

    # All screens share the tables
    monkeypatch.setitem(getattr(_Screen, table), func, fail)
    with pytest.raises(KeyError, match='error in the handler'):
        screen._feed(sequence)


@pytest.mark.parametrize('data, expected', [
    (b'a\x1b[3b', 'aaaa  '),
    ('\u6f22\x1b[b'.encode(), '\u6f22_\u6f22_  '),
])
def test_repeating_the_last_character(screen, data, expected):
    screen._feed(data)
    assert row_text(screen, 0) == expected


@pytest.mark.parametrize('sequence', [b'\x1b[1y', b'\x1b[ q', b'\x1by', b'\x1b(y'])
def test_unknown_sequences_are_ignored(screen, sequence):
    screen._feed(sequence + b'ok')
    assert row_text(screen, 0) == 'ok    '
