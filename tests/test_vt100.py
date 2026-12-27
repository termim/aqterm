import functools
import operator
import os
import random
import subprocess
import sys

import pytest

from aqterm.vt100 import Terminal, is_wide, text_width
from aqterm import constants


@pytest.fixture
def term():
    return Terminal(80, 24)


def write_whole(term, data):
    term.write(data)


def write_bytewise(term, data):
    for i in range(len(data)):
        term.write(data[i:i + 1])


@pytest.fixture(params=[write_whole, write_bytewise])
def feed(request):
    """Write data in one call, or one byte per call."""
    return request.param


def row_cells(term, y=0):
    """Return the cells of a row as text, with "_" for the second cell of a wide character."""
    start = term.w * y
    chars = term.screen[term.CHARACTERS][start:start + term.w]
    return ''.join(map(chr, chars)).replace('\0', '_')


def row_text(term, y=0):
    return row_cells(term, y).replace('_', '').rstrip()


def cell_attr(term, y, x):
    return term.screen[term.ATTRIBUTES][term.w * y + x]


def foreground(attr):
    return (attr & constants.FG_MASK) >> constants.FG_SHIFT


def background(attr):
    return attr & constants.BG_MASK


def test_init(term):
    assert term.w == 80
    assert term.h == 24
    assert term.cx == 0
    assert term.cy == 0
    assert term.attr == constants.DEFAULTSGR


def test_public_methods_are_the_documented_ones():
    methods = {name for name in dir(Terminal)
               if not name.startswith('_') and callable(getattr(Terminal, name))}
    assert methods == {'write', 'read', 'dump', 'history', 'take_history', 'set_size', 'pipe',
                       'special_key', 'mouse_report', 'scroll_keys', 'paste'}


def test_write_simple_text(term):
    term.write(b"hello")
    (cx, cy, scroll_up, scroll_down), screen = term.dump()
    assert cx == 5
    assert cy == 0
    assert scroll_up == 0
    assert scroll_down == 0


def test_csi_cup(term):
    term.write(b"\x1b[5;10H")
    assert term.cx == 9
    assert term.cy == 4


def test_csi_sgr_foreground(term):
    term.write(b"\x1b[31m")
    assert foreground(term.attr) == 1


def test_csi_sgr_background(term):
    term.write(b"\x1b[42m")
    assert background(term.attr) == 2


def test_csi_sgr_bold(term):
    term.write(b"\x1b[1m")
    assert term.attr & constants.SGR1


def test_csi_sgr_reset(term):
    term.write(b"\x1b[1;31;42m")
    assert term.attr & constants.SGR1
    term.write(b"\x1b[0m")
    assert term.attr == constants.DEFAULTSGR


def test_csi_ed_clear_screen(term):
    term.write(b"hello\x1b[2J")
    (cx, cy, scroll_up, scroll_down), screen = term.dump()
    # Cursor stays at end of previously written text
    assert cx == 5
    assert cy == 0
    # First line should contain only whitespace after clear
    line_text = "".join(item for item in screen[0] if isinstance(item, str))
    assert "hello" not in line_text
    assert line_text.strip() == ""


def test_csi_el_clear_line(term):
    term.write(b"hello\x1b[2K")
    (cx, cy, scroll_up, scroll_down), screen = term.dump()
    # Line text is cleared (replaced with spaces)
    line_text = "".join(item for item in screen[0] if isinstance(item, str))
    assert "hello" not in line_text
    assert line_text.strip() == ""


def test_scroll_up(term):
    term.cy = term.h - 1
    term.write(b"\n")
    (cx, cy, scroll_up, scroll_down), screen = term.dump()
    assert scroll_up == 1


def test_csi_decstbm_scroll_margins(term):
    term.write(b"\x1b[5;20r")
    assert term.scroll_area_y0 == 4
    assert term.scroll_area_y1 == 20


# Input split across write() calls

@pytest.mark.parametrize('data', [
    'h\u00e9llo \u20ac5 \u0416'.encode(),
    'a\x1b[31m\u00e9\x1b[0m\u20ac\x1b[5;10Hx\x1b[1K'.encode(),
    '\x1b]0;t\u00eftle\x07\u20ac\r\n\x1b(0q\x1b(B\x1b7\x1b[2;3H\x1b8\u00e9'.encode(),
])
def test_split_input_equals_single_write(data):
    whole, split = Terminal(80, 24), Terminal(80, 24)
    write_whole(whole, data)
    write_bytewise(split, data)
    assert split.dump() == whole.dump()
    assert split.attr == whole.attr


def test_split_utf8_is_displayed(term):
    write_bytewise(term, '\u00e9\u20ac'.encode())
    assert row_text(term) == '\u00e9\u20ac'


# Invalid UTF-8

def test_interrupted_character_keeps_escape_sequence(term, feed):
    feed(term, b'\xc3\x1b[31mX')
    assert row_text(term) == '?X'
    assert foreground(cell_attr(term, 0, 1)) == 1


def test_interrupted_character_keeps_carriage_return(term, feed):
    feed(term, b'a\xe2\r\nb')
    assert row_text(term, 0) == 'a?'
    assert row_text(term, 1) == 'b'


@pytest.mark.parametrize('data', [b'\xc3\xc3\xa9', b'\xe2\x82\xc3\xa9'])
def test_interrupted_character_keeps_next_character(term, feed, data):
    feed(term, data)
    assert row_text(term) == '?\u00e9'


def test_reset_keeps_partial_character(term):
    term.write(b'\x1bc\xc3')
    term.write(b'\xa9')
    assert row_text(term) == '\u00e9'


# Tab stops

def test_hts_adds_stop_used_by_ht(term):
    term.write(b'\x1b[1;4H\x1bH\r\t')
    assert term.cx == 3


def test_tbc_removes_current_stop(term):
    term.write(b'\x1b[1;9H\x1b[g\r\t')
    assert term.cx == 16


def test_ht_after_clearing_first_stop(term):
    term.write(b'\x1b[g\t')
    assert term.cx == 8


def test_tbc_all_moves_ht_to_last_column(term):
    term.write(b'\x1b[3g\t')
    assert term.cx == 79


def test_hts_after_full_line_stores_last_column(term):
    term.write(b'x' * 80 + b'\x1bH')
    assert max(term.tab_stops) == 79


@pytest.mark.parametrize('column, sequence, expected', [
    (16, b'\x1b[Z', 8),
    (10, b'\x1b[Z', 8),
    (10, b'\x1b[2Z', 0),
    (10, b'\x1b[5Z', 0),
    (0, b'\x1b[Z', 0),
    (0, b'\x1b[2I', 16),
    (70, b'\x1b[5I', 79),
])
def test_tab_movement(term, column, sequence, expected):
    term.write(b'\x1b[1;%dH' % (column + 1) + sequence)
    assert term.cx == expected


# Malformed and private sequences

@pytest.mark.parametrize('sequence', [
    b'\x1b[;m', b'\x1b[38;5m', b'\x1b[48;5m', b'\x1b[38m', b'\x1b[38;5;m',
    b'\x1b[u', b'\x1b[x', b'\x1b[;x',
])
def test_malformed_sequence_does_not_raise(term, sequence):
    term.write(sequence + b'ok')
    assert row_text(term) == 'ok'


def test_restore_without_save_goes_home(term):
    term.write(b'\x1b[5;5H\x1b[u')
    assert (term.cy, term.cx) == (0, 0)


def test_save_and_restore_cursor(term):
    term.write(b'\x1b[5;6H\x1b[s\x1b[H\x1b[u')
    assert (term.cy, term.cx) == (4, 5)


def test_parameters_request_without_number(term):
    term.write(b'\x1b[x')
    assert term.read() == b'\x1b[2;1;1;112;112;1;0x'


def test_sgr_256_colors(term):
    term.write(b'\x1b[38;5;196m')
    assert foreground(term.attr) == 196
    term.write(b'\x1b[48;5;17m')
    assert background(term.attr) == 17


@pytest.mark.parametrize('color', range(8))
def test_bright_foreground(term, feed, color):
    feed(term, b'\x1b[42;%dm' % (90 + color))
    assert foreground(term.attr) == 8 + color
    assert background(term.attr) == 2
    assert not term.attr & (constants.SGR39 | constants.SGR49)


@pytest.mark.parametrize('color', range(8))
def test_bright_background(term, feed, color):
    feed(term, b'\x1b[32;%dm' % (100 + color))
    assert background(term.attr) == 8 + color
    assert foreground(term.attr) == 2
    assert not term.attr & (constants.SGR39 | constants.SGR49)


@pytest.mark.parametrize('bright, indexed', [(b'91', b'38;5;9'), (b'104', b'48;5;12')])
def test_bright_colors_are_palette_colors(term, bright, indexed):
    term.write(b'\x1b[%sm' % bright)
    attr = term.attr
    term.write(b'\x1b[0;%sm' % indexed)
    assert term.attr == attr


@pytest.mark.parametrize('sequence, other', [(b'91', constants.SGR49),
                                             (b'101', constants.SGR39)])
def test_bright_color_keeps_the_other_default_color(term, sequence, other):
    term.write(b'\x1b[%sm' % sequence)
    assert term.attr & constants.DEFAULTSGR == other


def test_default_colors_after_bright_colors(term):
    term.write(b'\x1b[91;101;39m')
    assert term.attr & constants.DEFAULTSGR == constants.SGR39
    term.write(b'\x1b[91;49m')
    assert term.attr & constants.DEFAULTSGR == constants.SGR49
    term.write(b'\x1b[91;101;0m')
    assert term.attr == constants.DEFAULTSGR


def test_bright_and_basic_colors_replace_each_other(term):
    term.write(b'\x1b[97;107;31;42m')
    assert (foreground(term.attr), background(term.attr)) == (1, 2)
    term.write(b'\x1b[96;105m')
    assert (foreground(term.attr), background(term.attr)) == (14, 13)


def test_bright_colors_with_other_attributes(term):
    term.write(b'\x1b[1;91;104;4mx')
    assert cell_attr(term, 0, 0) == \
        constants.SGR1 | constants.SGR4 | 9 << constants.FG_SHIFT | 12


@pytest.mark.parametrize('code, attribute', [
    (24, constants.SGR4), (27, constants.SGR7), (28, constants.SGR8),
])
def test_attributes_are_turned_off_separately(term, code, attribute):
    term.write(b'\x1b[1;4;7;8;31;44m')
    attr = term.attr
    term.write(b'\x1b[%dm' % code)
    assert term.attr == attr ^ attribute


@pytest.mark.parametrize('code', [89, 98, 99, 108])
def test_codes_next_to_the_bright_colors_are_ignored(term, code):
    term.write(b'\x1b[1;31;42m')
    attr = term.attr
    term.write(b'\x1b[%dm' % code)
    assert term.attr == attr


@pytest.mark.parametrize('sequence', [b'\x1b[1;4:3m', b'\x1b[1;58:5:196m'])
def test_sgr_skips_subparameters(term, sequence):
    term.write(sequence)
    assert term.attr == constants.DEFAULTSGR | constants.SGR1


def test_sgr_empty_parameter_resets(term):
    term.write(b'\x1b[1;4m\x1b[;7m')
    assert term.attr == constants.DEFAULTSGR | constants.SGR7


@pytest.mark.parametrize('sequence', [b'\x1b[?4m', b'\x1b[?1;2m', b'\x1b[>4;1m'])
def test_private_sgr_is_ignored(term, sequence):
    term.write(sequence)
    assert term.attr == constants.DEFAULTSGR


@pytest.mark.parametrize('sequence', [
    b'\x1b[?1r', b'\x1b[?1;1;0S', b'\x1b[?2A', b'\x1b[?u', b'\x1b[=1u', b'\x1b[<u',
    b'\x1b[?2J',
])
def test_private_sequence_changes_nothing(term, sequence):
    term.write(b'text\x1b[5;20r\x1b[8;9H')
    term.write(sequence)
    assert (term.cy, term.cx) == (7, 8)
    assert (term.scroll_area_y0, term.scroll_area_y1) == (4, 20)
    assert row_text(term) == 'text'


def test_private_scp_does_not_save_cursor(term):
    term.write(b'\x1b[3;4H\x1b[s\x1b[8;9H\x1b[?1s\x1b[u')
    assert (term.cy, term.cx) == (2, 3)


def test_private_modes_and_reports_still_work(term):
    term.write(b'\x1b[?1h')
    assert term.vt100_mode_cursorkey
    term.write(b'\x1b[?1l')
    assert not term.vt100_mode_cursorkey
    term.write(b'\x1b[?6n')
    assert term.read() == b'\x1b[?1;1R'


# Screen limits

def assert_buffer_sizes(term):
    for buffer in term.screen + term.screen2:
        assert len(buffer) == term.w * term.h


@pytest.mark.parametrize('sequence', [
    b'\x1b[24;255f', b'\x1b[24;255H', b'\x1b[24;1H\x1b[255G', b'\x1b[24;1H\x1b[255`',
    b'\x1b[48;255f',
])
def test_absolute_column_is_clamped(term, sequence):
    term.write(sequence)
    assert (term.cy, term.cx) == (23, 79)
    term.write(b'ab')
    assert_buffer_sizes(term)


@pytest.mark.parametrize('sequence', [b'\x1b[1K', b'\x1b[1J'])
def test_erase_to_cursor_after_full_last_line(term, sequence):
    term.write(b'\x1b[24;1H' + b'x' * 80 + sequence)
    assert_buffer_sizes(term)
    assert row_text(term, 23) == ''


def test_next_character_after_full_line_wraps(term):
    term.write(b'x' * 80)
    assert term.cx == 80
    term.write(b'y')
    assert row_text(term, 1) == 'y'


@pytest.mark.parametrize('save, restore', [(b'\x1b7', b'\x1b8'), (b'\x1b[s', b'\x1b[u')])
def test_restore_after_shrinking(term, save, restore):
    term.write(b'\x1b[24;70H' + save)
    term.set_size(40, 10)
    term.write(restore)
    assert (term.cy, term.cx) == (9, 39)
    term.write(b'ab')
    assert_buffer_sizes(term)


@pytest.mark.parametrize('save, restore', [(b'\x1b7', b'\x1b8'), (b'\x1b[s', b'\x1b[u')])
def test_restore_keeps_pending_wrap(term, save, restore):
    term.write(b'x' * 80 + save + b'\x1b[H' + restore + b'y')
    assert row_text(term, 1) == 'y'


def random_fragment(rng):
    """Return random text, a control character, or an escape sequence."""
    finals = '@ABCDEFGHIJKLMPSTWXZ`abcdefghlmnrsux'
    escapes = ['7', '8', 'D', 'E', 'H', 'M', 'N', 'Z', 'c', '=', '>', '#8', '(0', '(B', ')0']
    modes = ['4', '20', '?1', '?3', '?6', '?7', '?40', '?47', '?67', '?1049']

    def params():
        numbers = ['', '0', '1', '2', '5', '8', '20', '21', '38', '48', '255', '99999', '4:3']
        return ';'.join(rng.choice(numbers) for _ in range(rng.randrange(5)))

    def color():
        numbers = [str(rng.choice([0, 1, 9, 128, 255])) for _ in range(3)]
        prefix = rng.choice(['38;2;', '48;2;', '38:2:', '48:2::'])
        return prefix + prefix[2].join(numbers)

    kind = rng.randrange(7)
    if kind == 0:
        return ''.join(rng.choice('ab ~\u00e9\u4e2d\U0001f600') for _ in range(rng.randrange(1, 30)))
    if kind == 1:
        return rng.choice('\b\t\n\r\x0e\x0f\x18')
    if kind == 2:
        return '\x1b' + rng.choice(escapes)
    if kind == 3:
        return '\x1b[' + rng.choice(modes) + rng.choice('hl')
    if kind == 4:
        # params() never creates a complete 24-bit color
        return '\x1b[' + ';'.join(color() for _ in range(rng.randrange(1, 3))) + 'm'
    return '\x1b[' + rng.choice(['', '', '', '?', '=', '>']) + params() + rng.choice(finals)


def test_random_sequences_keep_buffers_intact():
    rng = random.Random(20261224)
    term = Terminal(20, 8)

    for step in range(8000):
        if step % 100 == 0:
            term.set_size(rng.randrange(2, 30), rng.randrange(2, 12))
        data = random_fragment(rng).encode()
        term.write(data[:rng.randrange(1, len(data) + 1)] if rng.random() < 0.1 else data)
        assert_buffer_sizes(term)
        assert 0 <= term.cx <= term.w and 0 <= term.cy < term.h
    term.dump()


# Movement around the scroll region (rows 10 to 20, counted from 1)

@pytest.mark.parametrize('row, sequence, expected', [
    # Below the region
    (22, b'\n', 23), (24, b'\n', 24), (22, b'\x1b[B', 23), (22, b'\x1b[9B', 24),
    (22, b'\x1b[9A', 13), (22, b'\x1b[20A', 10),
    # Above the region
    (3, b'\x1bM', 2), (1, b'\x1bM', 1), (3, b'\x1b[A', 2), (3, b'\x1b[9A', 1),
    (3, b'\x1b[20B', 20), (9, b'\n', 10),
    # Inside the region
    (12, b'\x1b[9A', 10), (12, b'\x1b[20B', 20), (12, b'\n', 13), (12, b'\x1bM', 11),
])
def test_vertical_movement(term, row, sequence, expected):
    term.write(b'\x1b[10;20r\x1b[%d;5H' % row + sequence)
    assert term.cy + 1 == expected
    assert term.dump()[0][2:] == (0, 0)


def test_scrolling_at_region_margins(term):
    term.write(b'\x1b[10;20r\x1b[20;1H\n')
    assert (term.cy, term.dump()[0][2:]) == (19, (1, 0))
    term.write(b'\x1b[10;1H\x1bM')
    assert (term.cy, term.dump()[0][2:]) == (9, (0, 1))


@pytest.mark.parametrize('start, expected', [
    ((3, 5), (3, 4)), ((3, 1), (2, 80)),
    ((12, 5), (12, 4)), ((12, 1), (11, 80)), ((10, 1), (10, 80)),
])
def test_backspace_around_scroll_region(term, start, expected):
    term.write(b'\x1b[10;20r\x1b[%d;%dH\b' % start)
    assert (term.cy + 1, term.cx + 1) == expected


# Replies

def test_replies_in_one_chunk_are_kept_in_order(term):
    term.write(b'\x1b[5n\x1b[6n\x1b[c\x1b[x')
    assert term.read() == b'\x1b[0n\x1b[1;1R\x1b[?1;2c\x1b[2;1;1;112;112;1;0x'
    assert term.read() == b''


@pytest.mark.parametrize('sequence', [b'\x1b[7n', b'\x1b[8n'])
def test_text_status_requests_are_ignored(term, sequence):
    term.write(sequence)
    assert term.read() == b''


@pytest.mark.parametrize('request_, reply', [
    (b'\x1b[6n', b'\x1b[1;80R'), (b'\x1b[?6n', b'\x1b[?1;80R'),
])
def test_position_report_after_full_line(term, request_, reply):
    term.write(b'x' * 80 + request_)
    assert term.read() == reply


def test_reset_keeps_pending_reply(term):
    term.write(b'\x1b[5n\x1bc')
    assert term.read() == b'\x1b[0n'


# Keypad modes

@pytest.mark.parametrize('sequence', [b'\x1b>', b'\x1b='])
def test_keypad_mode_keeps_next_character(term, feed, sequence):
    feed(term, sequence + b'ABC')
    assert row_text(term) == 'ABC'


# Long sequences and unsupported colors

def test_true_color_sequence_is_not_displayed(term, feed):
    feed(term, b'\x1b[38;2;255;255;255;48;2;255;255;255mX')
    assert row_text(term) == 'X'


@pytest.mark.parametrize('sequence', [
    b'\x1b[38;2;1;4m', b'\x1b[38;2m', b'\x1b[38m', b'\x1b[38;5m', b'\x1b[38;5;<m',
    b'\x1b[58;5;1m', b'\x1b[58;2;1;4;7m', b'\x1b[58;5m', b'\x1b[58m', b'\x1b[38;5;300m',
    b'\x1b[38;2;256;4;7m', b'\x1b[48;2;1;256;7m', b'\x1b[48;2;1;4;99999m',
    b'\x1b[38;2;1;4:3;5m', b'\x1b[38:m', b'\x1b[38:5m', b'\x1b[38:2m', b'\x1b[38:2:1:2m',
    b'\x1b[38:5:256m', b'\x1b[48:2:1:4:256m', b'\x1b[48:2::1:4:256m', b'\x1b[38:5:<m',
    b'\x1b[38:7:1:4:8m', b'\x1b[58:2::1:2:3m', b'\x1b[58:5:1m', b'\x1b[4:3m',
])
def test_unsupported_color_changes_nothing(term, sequence):
    term.write(sequence)
    assert term.attr == constants.DEFAULTSGR
    term.write(b'\x1b[1;7;38;2;10;20;30;48;5;200m')
    attr = term.attr
    term.write(sequence)
    assert term.attr == attr


@pytest.mark.parametrize('sequence, messages', [
    (b'38;2;1;4;300', 1), (b'38;2;1', 1), (b'38:2:1:4', 1), (b'38:5:300', 1),
    (b'38;2;1;4;7', 0), (b'48:2::1:4:7', 0), (b'38;5;1', 0), (b'48:5:1', 0),
])
def test_only_invalid_colors_are_logged(term, caplog, sequence, messages):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    term.write(b'\x1b[%sm' % sequence)
    assert len(caplog.records) == messages


def test_attributes_after_unsupported_color_are_applied(term):
    term.write(b'\x1b[38;2;1;4;7;1;58;5;4;38;5;196m')
    assert term.attr & constants.SGR1
    assert not term.attr & constants.SGR4
    assert foreground(term.attr) == 196


# 24-bit colors

ORANGE = 0xff8001


def rgb_attr(fg=None, bg=None):
    """Return the attributes of a cell with 24-bit or default colors."""
    attr = constants.SGR39 if fg is None else constants.FG_RGB | fg << constants.FG_SHIFT
    return attr | (constants.SGR49 if bg is None else constants.BG_RGB | bg)


@pytest.mark.parametrize('numbers', [
    b';2;255;128;1', b':2:255:128:1', b':2::255:128:1', b':2:0:255:128:1',
    b':2:999:255:128:1', b':2::255:128:1:0', b':2::255:128:1::0:1',
])
def test_24_bit_colors(term, feed, numbers):
    feed(term, b'\x1b[38%sm' % numbers)
    assert term.attr == rgb_attr(fg=ORANGE)
    feed(term, b'\x1b[0;48%sm' % numbers)
    assert term.attr == rgb_attr(bg=ORANGE)
    # The next attribute in the same sequence still applies
    feed(term, b'\x1b[0;38%s;48%s;1mx' % (numbers, numbers))
    assert cell_attr(term, 0, 0) == rgb_attr(ORANGE, ORANGE) | constants.SGR1
    line = term.dump()[1][0]
    assert line[1] == (ORANGE, ORANGE, constants.FG_RGB | constants.BG_RGB | constants.SGR1)


def test_both_forms_in_one_sequence(term, feed):
    feed(term, b'\x1b[38:2::1:2:3;48;2;4;5;6;4m')
    assert term.attr == rgb_attr(0x010203, 0x040506) | constants.SGR4


@pytest.mark.parametrize('indexed, colons', [(b'38;5;196', b'38:5:196'),
                                             (b'48;5;17', b'48:5:17')])
def test_256_colors_with_colons(term, feed, indexed, colons):
    feed(term, b'\x1b[%sm' % indexed)
    attr = term.attr
    feed(term, b'\x1b[0;%sm' % colons)
    assert term.attr == attr != constants.DEFAULTSGR


@pytest.mark.parametrize('numbers', [b';2;0;0;0', b';2;;;', b':2:0:0:0', b':2::::'])
def test_24_bit_black_is_not_a_palette_color(term, numbers):
    term.write(b'\x1b[38%s;48%sm' % (numbers, numbers))
    black = term.attr
    assert black == rgb_attr(0, 0)
    term.write(b'\x1b[30;40m')
    assert term.attr not in (black, constants.DEFAULTSGR)


FOREGROUNDS = [b'38;2;255;128;1', b'38:2::9:8:7', b'38;5;200', b'38:5:255', b'31', b'97', b'39']


@pytest.mark.parametrize('second', FOREGROUNDS)
@pytest.mark.parametrize('first', FOREGROUNDS)
def test_all_kinds_of_colors_replace_each_other(first, second):
    def background_code(code):
        return {b'38': b'48', b'31': b'41', b'97': b'107', b'39': b'49'}[code[:2]] + code[2:]

    # The other color must not change
    for change, other in [(bytes, b'48;2;1;2;3'), (background_code, b'38;2;1;2;3')]:
        term, expected = Terminal(5, 2), Terminal(5, 2)
        term.write(b'\x1b[%s;%s;%sm' % (other, change(first), change(second)))
        expected.write(b'\x1b[%s;%sm' % (other, change(second)))
        assert term.attr == expected.attr


@pytest.mark.parametrize('code, attribute', [
    (24, constants.SGR4), (27, constants.SGR7), (28, constants.SGR8),
])
def test_turning_off_attributes_keeps_24_bit_colors(term, code, attribute):
    term.write(b'\x1b[1;4;7;8;38;2;255;128;1;48;2;1;2;3m')
    attr = term.attr
    term.write(b'\x1b[%dm' % code)
    assert term.attr == attr ^ attribute


def test_24_bit_colors_are_saved_with_the_cursor(term):
    color = b'\x1b[38;2;255;128;1;48;2;1;2;3m'
    term.write(color + b'\x1b7\x1b[0m\x1b8')
    assert term.attr == rgb_attr(ORANGE, 0x010203)
    term.write(b'\x1b[?1049h\x1b[0mprogram\x1b[?1049l')
    assert term.attr == rgb_attr(ORANGE, 0x010203)


def test_24_bit_cells_survive_the_alternate_screen(term):
    term.write(b'\x1b[38;2;255;128;1;48;2;1;2;3mx')
    term.write(b'\x1b[?1049h\x1b[2J\x1b[?1049l')
    assert cell_attr(term, 0, 0) == rgb_attr(ORANGE, 0x010203)
    assert cell_attr(term, 0, 1) == constants.DEFAULTSGR


def test_overlong_sequence_is_discarded(term, feed, caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    feed(term, b'\x1b[' + b'1;' * 300 + b'mok')
    assert row_text(term) == 'ok'
    assert term.attr == constants.DEFAULTSGR
    assert len(caplog.records) == 1
    assert '1;1' not in caplog.text


def test_sequence_at_length_limit_is_applied(term, feed):
    feed(term, b'\x1b[' + b'0' * 254 + b'1mok')
    assert row_text(term) == 'ok'
    assert term.attr & constants.SGR1


@pytest.mark.parametrize('end', [b'\x18', b'\x1a', b'\x1b[0m'])
def test_overlong_sequence_can_be_cancelled(term, feed, end):
    feed(term, b'\x1b[' + b'1;' * 300 + end + b'123')
    assert row_text(term) == '123'


# Size limits

@pytest.mark.parametrize('size, accepted', [
    ((2, 2), True), ((1024, 1024), True), ((1, 24), False), ((80, 1), False),
    ((1025, 24), False), ((80, 1025), False),
])
def test_set_size_limits(term, size, accepted):
    assert term.set_size(*size) is accepted
    assert (term.w, term.h) == (size if accepted else (80, 24))


# Wide characters

@pytest.mark.parametrize('char, wide', [
    ('a', False), ('\u00e9', False), ('\u2502', False),
    ('\u4e2d', True), ('\u304b', True), ('\ud55c', True), ('\uff21', True), ('\u3002', True),
    ('\u1100', True), ('\u2705', True), ('\U0001f600', True), ('\U00020000', True),
    # Half-width katakana, a Powerline symbol, and half of an emoji
    ('\uff76', False), ('\ue0b0', False), ('\ud83d', False),
])
def test_width_of_a_character(char, wide):
    assert is_wide(char) is wide
    assert text_width(char) == 1 + wide


def test_width_of_a_text():
    assert [text_width(text) for text in ('', 'abc', 'a\u4e2db\u6587')] == [0, 3, 6]


def test_wide_characters_take_two_cells(term):
    term.write('a\u4e2d\u2705b'.encode())
    assert row_cells(term).rstrip() == 'a\u4e2d_\u2705_b'
    (cx, _, _, _), lines = term.dump()
    # The text of a line contains each character once
    assert cx == 6 and line_text(lines[0]).rstrip() == 'a\u4e2d\u2705b'
    term.write(b'\x1b[6n')
    assert term.read() == b'\x1b[1;7R'


@pytest.mark.parametrize('sequence, cells', [
    # Writing over the first or the second half
    ('\x1b[1GX', 'X \u6587_\u4e2d_\u6587_'), ('\x1b[2GX', ' X\u6587_\u4e2d_\u6587_'),
    ('\x1b[2G\u5b57', ' \u5b57_ \u4e2d_\u6587_'), ('\x1b[3G\u5b57', '\u4e2d_\u5b57_\u4e2d_\u6587_'),
    # Erasing
    ('\x1b[3G\x1b[X', '\u4e2d_  \u4e2d_\u6587_'), ('\x1b[4G\x1b[X', '\u4e2d_  \u4e2d_\u6587_'),
    ('\x1b[4G\x1b[K', '\u4e2d_      '), ('\x1b[3G\x1b[1K', '    \u4e2d_\u6587_'),
    ('\x1b[2G\x1b[J', '        '),
    # Deleting and inserting cells
    ('\x1b[1G\x1b[P', ' \u6587_\u4e2d_\u6587_ '), ('\x1b[2G\x1b[P', ' \u6587_\u4e2d_\u6587_ '),
    ('\x1b[1G\x1b[@', ' \u4e2d_\u6587_\u4e2d_ '), ('\x1b[2G\x1b[@', '   \u6587_\u4e2d_ '),
    ('\x1b[4h\x1b[1G\u5b57', '\u5b57_\u4e2d_\u6587_\u4e2d_'),
])
def test_half_of_a_wide_character_becomes_blank(sequence, cells):
    term = Terminal(8, 2)
    term.write(('\u4e2d\u6587' * 2 + sequence).encode())
    assert row_cells(term) == cells


def assert_no_split_characters(chars, w):
    for start in range(0, len(chars), w):
        row = chars[start:start + w]
        firsts = [x for x, char in enumerate(row) if char and is_wide(chr(char))]
        assert [x for x, char in enumerate(row) if not char] == [x + 1 for x in firsts]


def test_random_sequences_never_split_wide_characters():
    rng = random.Random(20261224)
    term = Terminal(20, 8)
    for step in range(20000):
        if step % 100 == 0:
            term.set_size(rng.randrange(2, 30), rng.randrange(2, 12))
        # Column mode (?3) only works after ?40h, and "!p" is a soft reset
        extra = rng.choice(['\x1b[?40h\x1b[?3l', '\x1b[!p', '\x1b[?7l', '\x1b[4h'])
        data = extra if rng.random() < 0.02 else random_fragment(rng)
        term.write(data.encode())
        assert_no_split_characters(term.screen[term.CHARACTERS], term.w)
        if step % 100 == 99:
            assert_no_split_characters(term.screen2[term.CHARACTERS], term.w)
            for row in term._history:
                assert_no_split_characters(row[term.CHARACTERS], len(row[term.CHARACTERS]))


@pytest.mark.parametrize('data, rows', [
    # Wrapping at the right edge
    ('\u4e2d\u4e2d\u4e2d', ['\u4e2d\u4e2d', '\u4e2d']),
    ('\u4e2d\u4e2dab', ['\u4e2d\u4e2da', 'b']),
    # After moving back into the line
    ('\u4e2d\u4e2d\x1b[1;2Habcd', [' abcd', '']),
    # Overwriting narrow characters
    ('abcd\x1b[1;1H\u4e2d\u4e2dxy', ['\u4e2d\u4e2dx', 'y']),
    # The cell that is left at the edge does not change
    ('abcde\x1b[1;5H\u4e2d', ['abcde', '\u4e2d']),
    ('abcde\x1b[4h\x1b[1;5H\u4e2d', ['abcde', '\u4e2d']),
    ('abc\u4e2d\x1b[1;5H\u6587', ['abc\u4e2d', '\u6587']),
    # Without autowrap, the last cells are overwritten
    ('\x1b[?7l\u4e2d\u4e2dxy', ['\u4e2d\u4e2dy', '']),
    ('\x1b[?7l\u4e2d\u4e2dx\u4e2d', ['\u4e2d \u4e2d', '']),
])
def test_wide_characters_at_the_right_edge(feed, data, rows):
    term = Terminal(5, 3)
    feed(term, data.encode())
    assert [row_text(term, y) for y in range(2)] == rows


@pytest.mark.parametrize('prepare, color', [(b'', 0), (b'\x1b[44m\x1b[K\x1b[m', 4)],
                         ids=['default', 'colored row'])
def test_unused_cell_at_the_right_edge_is_not_text(prepare, color):
    term = Terminal(5, 3)
    term.write(prepare + '\u4e2d\u4e2d\u4e2d\r\n>'.encode())
    assert background(cell_attr(term, 0, 4)) == color
    term.set_size(6, 3)
    assert row_text(term) == '\u4e2d\u4e2d\u4e2d'


def test_old_text_in_the_unused_cell_is_kept_on_resize():
    term = Terminal(5, 3)
    term.write('abcde\x1b[1;5H\x1b[31m\u4e2dx\r\n>'.encode())
    assert foreground(cell_attr(term, 0, 4)) == 0
    term.set_size(10, 3)
    assert row_text(term) == 'abcde\u4e2dx'


def test_characters_above_the_basic_plane(feed, term):
    feed(term, 'a\U0001f600\U00020000\U0001d49cb'.encode())
    # The mathematical letter is narrow
    assert row_cells(term).rstrip() == 'a\U0001f600_\U00020000_\U0001d49cb'
    assert line_text(term.dump()[1][0]).rstrip() == 'a\U0001f600\U00020000\U0001d49cb'


@pytest.mark.parametrize('data', [b'\xf4\x90\x80\x80', b'\xf7\xbf\xbf\xbf'])
def test_numbers_above_the_last_character_are_ignored(feed, term, data):
    feed(term, b'a' + data + b'b')
    assert row_text(term) == 'ab'


# Screen lines

def dump_line_cell_by_cell(term, chars, attrs):
    """A slow but simple version of Terminal._dump_line()."""
    line = ['']
    previous = None
    for char, attr in zip(chars, attrs):
        attr &= ~(constants.WRAPPED | constants.TEXT_END)
        if attr != previous:
            if previous is not None:
                line.append('')
            flags = attr & ~(constants.FG_MASK | constants.BG_MASK)
            line += [(foreground(attr), background(attr), flags), '']
            previous = attr
        if char:
            line[-1] += chr(char)
    return line


def test_lines_match_a_simple_version():
    rng = random.Random(3)
    term = Terminal(20, 8)
    wide = many_colors = rgb_foregrounds = rgb_backgrounds = 0
    for step in range(3000):
        if step % 100 == 0:
            term.set_size(rng.randrange(2, 30), rng.randrange(2, 12))
        data = random_fragment(rng)
        if rng.random() < 0.2:
            data = rng.choice(['\u4e2d' * 9, 'a\u4e2d\x1b[32mb', '\ud800\x1b[31mx'])
        term.write(data.encode('utf-8', 'surrogatepass'))
        for y in range(term.h):
            chars, attrs = term._peek(y, 0, y + 1, term.w)
            line = term._dump_line(chars, attrs)
            assert line == dump_line_cell_by_cell(term, chars, attrs)
            wide += 0 in chars
            many_colors += len(set(attrs)) > 1
            rgb_foregrounds += any(attr & constants.FG_RGB for attr in attrs)
            rgb_backgrounds += any(attr & constants.BG_RGB for attr in attrs)
    # Make sure that the random rows cover these cases
    assert wide > 100 and many_colors > 100
    assert rgb_foregrounds > 100 and rgb_backgrounds > 100


@pytest.mark.parametrize('data', ['\ud800x', '\x1b[31ma\x1b[32m' + '\u4e2d' * 4 + '\x1b[33mb'],
                         ids=['lone surrogate', 'wrapped text'])
def test_line_matches_a_simple_version(data):
    term = Terminal(6, 2)
    term.write(data.encode('utf-8', 'surrogatepass'))
    row = term._peek(0, 0, 1, term.w)
    assert term._dump_line(*row) == dump_line_cell_by_cell(term, *row)


# History

def line_text(line):
    return ''.join(item for item in line if isinstance(item, str)).rstrip()


def history_text(term):
    return [line_text(line) for line in term.take_history()]


@pytest.fixture
def rows_term():
    """A terminal with the text "r0" to "r4" in its five rows."""
    term = Terminal(10, 5)
    term.write(b'r0\r\nr1\r\nr2\r\nr3\r\nr4')
    return term


SCROLL_ONE_LINE = [b'\n', b'\x1bD', b'\x1bE', b'\x1b[10Gxy', b'\x1b[S']


@pytest.mark.parametrize('sequence', SCROLL_ONE_LINE)
def test_line_leaving_the_top_is_saved(rows_term, feed, sequence):
    feed(rows_term, b'\x1b[5;1H' + sequence)
    assert history_text(rows_term) == ['r0']


@pytest.mark.parametrize('sequence', SCROLL_ONE_LINE)
def test_line_leaving_a_region_at_the_top_is_saved(rows_term, sequence):
    rows_term.write(b'\x1b[1;3r\x1b[3;1H' + sequence)
    assert history_text(rows_term) == ['r0']


@pytest.mark.parametrize('sequence', SCROLL_ONE_LINE)
def test_line_leaving_a_lower_region_is_not_saved(rows_term, sequence):
    rows_term.write(b'\x1b[2;4r\x1b[4;1H' + sequence)
    assert row_text(rows_term, 1) == 'r2'
    assert history_text(rows_term) == []


@pytest.mark.parametrize('sequence, expected', [
    (b'\x1b[2S', ['r0', 'r1']),
    (b'\x1b[99S', ['r0', 'r1', 'r2', 'r3', 'r4']),
    (b'\x1b[1;3r\x1b[99S', ['r0', 'r1', 'r2']),
])
def test_scroll_up_saves_at_most_the_region(rows_term, sequence, expected):
    rows_term.write(sequence)
    assert history_text(rows_term) == expected


@pytest.mark.parametrize('sequence', [
    b'\x1b[1;1H\x1b[2M', b'\x1b[3;1H\x1b[M',            # DL
    b'\x1b[2T', b'\x1b[1;1H\x1bM', b'\x1b[1;1H\x1b[2L',  # SD, RI, IL
    b'\x1b[2J', b'\x1b[1;1H\x1b[J',                      # ED
])
def test_other_changes_save_nothing(rows_term, sequence):
    rows_term.write(sequence)
    assert history_text(rows_term) == []


def test_shorter_window_saves_the_top_lines(rows_term):
    rows_term.set_size(8, 3)
    assert history_text(rows_term) == ['r0', 'r1']


ALTERNATE_MODES = pytest.mark.parametrize('mode', [b'\x1b[?47', b'\x1b[?1049'],
                                          ids=['47', '1049'])


@ALTERNATE_MODES
@pytest.mark.parametrize('region', [b'', b'\x1b[1;3r', b'\x1b[2;4r'])
@pytest.mark.parametrize('sequence', SCROLL_ONE_LINE + [b'\x1b[99S', b'\x1b[M', b'\x1b[2J'])
def test_alternate_screen_saves_nothing(rows_term, mode, region, sequence):
    bottom = {b'': b'5', b'\x1b[1;3r': b'3', b'\x1b[2;4r': b'4'}[region]
    rows_term.write(mode + b'h' + region + b'\x1b[' + bottom + b';1H' + sequence)
    assert history_text(rows_term) == []


@ALTERNATE_MODES
@pytest.mark.parametrize('enter_again', [False, True])
def test_soft_reset_keeps_the_alternate_screen(rows_term, mode, enter_again):
    rows_term.write(mode + b'h\x1b[!p' + (mode + b'h' if enter_again else b''))
    rows_term.write(b'\x1b[5;1H\n\n')
    assert history_text(rows_term) == []
    rows_term.write(mode + b'l')
    assert row_text(rows_term, 0) == 'r0'
    rows_term.write(b'\x1b[5;1H\n')
    assert history_text(rows_term) == ['r0']


@ALTERNATE_MODES
def test_hard_reset_leaves_the_alternate_screen(rows_term, mode):
    rows_term.write(mode + b'h\x1bcnew\x1b[5;1H\n')
    assert history_text(rows_term) == ['new']


@pytest.mark.parametrize('size', [1, 7, 64, 1024, 100000])
def test_history_does_not_depend_on_the_chunk_size(size):
    data = b''.join(b'\x1b[3%dmline %d\x1b[m \xe4\xb8\xad\r\n' % (i % 8, i) for i in range(300))
    whole = Terminal(20, 5)
    whole.write(data)
    term, history = Terminal(20, 5), []
    for start in range(0, len(data), size):
        term.write(data[start:start + size])
        history += term.take_history()
    assert history == whole.take_history()
    assert [line_text(line) for line in history] == ['line %d \u4e2d' % i for i in range(296)]


def test_history_has_the_same_format_as_the_screen(rows_term):
    rows_term.write(b'\x1b[1;4H\x1b[1;31mred\x1b[m\x1b[2;1H' + '\u4e2d'.encode() * 5)
    rows_term.write(b'\x1b[2;1H' + '\u4e2dabcdefgh'.encode())
    screen = rows_term.dump()[1]
    rows_term.write(b'\x1b[3S')
    assert rows_term.take_history() == screen[:3]


def test_taking_the_history_empties_it(rows_term):
    rows_term.write(b'\x1b[S')
    assert history_text(rows_term) == ['r0']
    assert rows_term.take_history() == []


def test_whole_history_is_still_available_after_taking_it(rows_term):
    rows_term.write(b'\x1b[S')
    assert history_text(rows_term) == ['r0']
    rows_term.write(b'\x1b[S')
    assert [line_text(line) for line in rows_term.history()] == ['r0', 'r1']
    # These lines now count as taken
    assert rows_term.take_history() == []
    assert [line_text(line) for line in rows_term.history()] == ['r0', 'r1']
    rows_term.write(b'\x1b[S')
    assert history_text(rows_term) == ['r2']


def test_taking_the_history_at_the_limit():
    term = Terminal(10, 2, history_lines=3)
    term.write(b''.join(b'%d\r\n' % i for i in range(10)))
    assert history_text(term) == ['6', '7', '8']
    term.write(b'10\r\n11\r\n')
    assert history_text(term) == ['9', '10']
    assert [line_text(line) for line in term.history()] == ['8', '9', '10']


def test_terminal_without_history():
    term = Terminal(10, 2, history_lines=0)
    term.write(b'\n' * 5)
    assert term.take_history() == term.history() == []


@pytest.mark.parametrize('sequence', [b'\x1bc', b'\x1b[!p', b'\x1b[?40h\x1b[?3h'])
def test_taken_history_survives_a_reset(rows_term, sequence):
    rows_term.write(b'\x1b[2S')
    rows_term.take_history()
    rows_term.write(sequence)
    assert rows_term.take_history() == []
    assert [line_text(line) for line in rows_term.history()] == ['r0', 'r1']


def test_only_the_newest_lines_are_kept():
    term = Terminal(10, 2, history_lines=3)
    term.write(b''.join(b'%d\r\n' % i for i in range(10)))
    assert history_text(term) == ['6', '7', '8']


def test_default_history_limit():
    term = Terminal(10, 2)
    term.write(b'\n' * 1500)
    assert len(term.take_history()) == 1000


@pytest.mark.parametrize('sequence', [b'\x1bc', b'\x1b[?40h\x1b[?3h', b'\x1b[?40h\x1b[?3l'])
def test_history_survives_a_reset(rows_term, feed, sequence):
    feed(rows_term, b'\x1b[5;1H\n' + sequence)
    history = rows_term.take_history()
    assert [''.join(i for i in line if isinstance(i, str)) for line in history] == ['r0'.ljust(10)]


@pytest.mark.parametrize('columns', [4, 30])
def test_history_gets_the_new_width(rows_term, columns):
    rows_term.write(b'\x1b[5;1H\n')
    rows_term.set_size(columns, 5)
    history = rows_term.take_history()
    assert [''.join(i for i in line if isinstance(i, str)) for line in history] == \
        ['r0'.ljust(columns)]


def resize_without_keeping_the_text(term):
    term.keep_text_on_resize = False
    term.set_size(100, 30)


@pytest.mark.parametrize('clear', [lambda term: term.set_size(100, 30),
                                   resize_without_keeping_the_text,
                                   lambda term: term.write(b'\x1b[?40h\x1b[?3h'),
                                   lambda term: term.write(b'\x1bc')],
                         ids=['set_size', 'set_size without text', 'DECCOLM', 'RIS'])
@ALTERNATE_MODES
def test_clearing_the_screens_ignores_the_current_color(term, clear, mode):
    # A full-screen program such as mc is drawing in color when the size changes
    term.write(mode + b'h\x1b[30;46m')
    clear(term)
    assert set(term.screen[term.ATTRIBUTES]) == {constants.DEFAULTSGR}
    term.write(mode + b'l')
    assert set(term.screen[term.ATTRIBUTES]) == {constants.DEFAULTSGR}


def test_resizing_keeps_the_current_color(term):
    term.write(b'\x1b[30;46m')
    term.set_size(100, 30)
    term.write(b'x')
    assert cell_attr(term, 0, 0) == 6


# Wrapped lines

def is_marked(row):
    return any(attr & constants.WRAPPED for attr in row[1])


def marked_rows(term):
    """Return the rows of the screen that continue on the next row."""
    return [y for y in range(term.h) if is_marked(term._peek(y, 0, y + 1, term.w))]


def marked_history(term):
    return [is_marked(row) for row in term._history]


@pytest.fixture
def wrapped_term():
    """A terminal with a line that fills rows 1 to 3 of its five rows, counted from 0."""
    term = Terminal(5, 5)
    term.write(b'a\r\nbbbbbccccc\x1b[31mddd\x1b[m')
    assert marked_rows(term) == [1, 2]
    return term


@pytest.fixture
def continued_term():
    """A terminal whose last scrollback line continues on the first row."""
    term = Terminal(5, 3)
    term.write(b'aaaaabbb\r\nc\r\nd')
    assert marked_history(term) == [True] and marked_rows(term) == []
    return term


@pytest.mark.parametrize('data, column', [
    ('abcdef', 4), ('\u4e2d\u4e2d\u4e2d', 3), ('\u4e2d\u4e2da\u4e2d', 4),
])
def test_wrapping_marks_the_last_written_cell(feed, data, column):
    term = Terminal(5, 3)
    feed(term, data.encode())
    marks = [bool(attr & constants.WRAPPED) for attr in term.screen[term.ATTRIBUTES]]
    assert [i for i, mark in enumerate(marks) if mark] == [column]


@pytest.mark.parametrize('data', [b'abcde', b'abcde\r\nf', b'\x1b[?7labcdef'])
def test_rows_are_not_marked_without_automatic_wrapping(data):
    term = Terminal(5, 3)
    term.write(data)
    assert marked_rows(term) == []


def test_marks_move_when_the_screen_scrolls(wrapped_term):
    wrapped_term.write(b'\x1b[S')
    assert marked_rows(wrapped_term) == [0, 1]
    wrapped_term.write(b'\x1b[S')
    assert marked_rows(wrapped_term) == [0]
    assert marked_history(wrapped_term) == [False, True]


def test_wrapping_on_the_last_row_scrolls_the_mark():
    term = Terminal(5, 2)
    term.write(b'aaaaabbbbbccccc')
    assert marked_rows(term) == [0]
    assert marked_history(term) == [True]


@pytest.mark.parametrize('sequence', [b'\x1b[2;5Hx', b'\x1b[2;5H\x1b[K', b'\x1b[2;1H\x1b[2K'])
def test_changing_the_marked_cell_removes_the_mark(wrapped_term, sequence):
    wrapped_term.write(sequence)
    assert marked_rows(wrapped_term) == [2]


def test_text_on_the_last_row_below_a_region_is_not_marked():
    term = Terminal(5, 4)
    term.write(b'\x1b[1;2r\x1b[4;1Habcdefg')
    assert row_text(term, 3) == 'fgcde'
    assert marked_rows(term) == []


@pytest.mark.parametrize('sequence, expected', [
    (b'\x1b[3;1H\x1b[K', []), (b'\x1b[3;1H\x1b[2K', []), (b'\x1b[3;3H\x1b[1K', [2]),
    (b'\x1b[3;1H\x1b[X', [2]), (b'\x1b[3;1H\x1b[J', []), (b'\x1b[3;3H\x1b[J', [1]),
    (b'\x1b[4;1H\x1b[K', [1]), (b'\x1b[4;2H\x1b[K', [1, 2]), (b'\x1b[3;2H\x1b[X', [1, 2]),
    (b'\x1b[2J', []), (b'\x1b#8', []),
])
def test_erasing_the_start_of_a_row_unmarks_the_row_above(wrapped_term, sequence, expected):
    wrapped_term.write(sequence)
    assert marked_rows(wrapped_term) == expected


def test_erasing_below_a_row_with_wide_characters_unmarks_it():
    term = Terminal(5, 3)
    term.write('\u4e2d\u4e2d\u4e2d\x1b[1;4H\x1b[J'.encode())
    assert marked_rows(term) == []


def test_replaced_progress_line_is_a_new_line():
    term = Terminal(5, 4)
    term.write(b'50% done\r\x1b[K100%')
    assert [row_text(term, y) for y in range(2)] == ['50% d', '100%']
    assert marked_rows(term) == []


@pytest.mark.parametrize('sequence', [
    b'\x1b[1;1H\x1b[K', b'\x1b[1;1H\x1b[X', b'\x1b[2;1H\x1b[1J', b'\x1b[2J', b'\x1b#8',
    b'\x1bc', b'\x1b[?40h\x1b[?3h', b'\x1b[?47h\x1bc', b'\x1b[?1049h\x1bc',
    b'\x1b[1;1H\x1b[M', b'\x1b[1;1H\x1b[L', b'\x1b[T', b'\x1b[1;1H\x1bM',
])
def test_scrollback_does_not_continue_on_changed_rows(continued_term, sequence):
    continued_term.write(sequence)
    assert marked_history(continued_term) == [False]


@pytest.mark.parametrize('sequence', [
    b'\x1b[1;2H\x1b[K', b'\x1b[2;1H\x1b[K', b'\x1b[2;1H\x1b[M', b'\x1b[1;1Hx', b'\x1b[!p',
    b'\x1b[?47h\x1b[2J\x1b[1;1H\x1b[M\x1b[L\x1b[T\x1bM\x1b[99S\x1b#8',
    b'\x1b[?1049h\x1b[2J\x1b[1;1H\x1b[M\x1b[L\x1b[T\x1bM\x1b[99S\x1b#8', b'\x1b[?1049h',
])
def test_scrollback_still_continues_after_other_changes(continued_term, sequence):
    continued_term.write(sequence)
    assert marked_history(continued_term) == [True]


def test_scrolling_keeps_the_marks_of_saved_rows(continued_term):
    continued_term.write(b'\x1b[S')
    assert marked_history(continued_term) == [True, False]


@pytest.mark.parametrize('sequence', [b'\x1b[4;1H\n', b'\x1b[S', b'\x1b[3;1H\x1b[M'])
def test_scrolling_a_region_separates_it_from_the_rows_around_it(sequence):
    # One line fills rows 0 to 4, and the region has rows 2 and 3
    term = Terminal(5, 6)
    term.write(b'x' * 25 + b'\x1b[3;4r' + sequence)
    assert marked_rows(term) == [0]


@pytest.mark.parametrize('sequence', [b'\x1b[T', b'\x1b[3;1H\x1bM', b'\x1b[3;1H\x1b[L'])
def test_scrolling_a_region_down_separates_it_from_the_rows_around_it(sequence):
    term = Terminal(5, 6)
    term.write(b'x' * 25 + b'\x1b[3;4r' + sequence)
    assert marked_rows(term) == [0]


def test_rows_that_stay_together_in_a_region_keep_their_marks():
    term = Terminal(5, 6)
    term.write(b'x' * 25 + b'\x1b[2;4r\x1b[S')
    assert marked_rows(term) == [1]


def test_wrapping_in_a_region_keeps_the_new_mark():
    term = Terminal(5, 5)
    term.write(b'\x1b[2;3r\x1b[3;1Habcdefg')
    assert [row_text(term, y) for y in range(4)] == ['', 'abcde', 'fg', '']
    assert marked_rows(term) == [1]


@pytest.mark.parametrize('sequence, saved', [
    (b'\x1b[1;3r\x1b[3S', [True, True, False]), (b'\x1b[1;1r\n', [False]),
])
def test_region_at_the_top_that_scrolls_completely(sequence, saved):
    term = Terminal(5, 6)
    term.write(b'x' * 25 + sequence)
    assert marked_history(term) == saved


def test_wrapping_in_a_region_of_one_row_at_the_top():
    term = Terminal(5, 3)
    term.write(b'\x1b[1;1rabcdefg')
    assert marked_history(term) == [True]
    assert row_text(term, 0) == 'fg'


def test_marks_are_not_visible():
    term = Terminal(5, 2)
    term.write(b'\x1b[31maaaaabbbbbcc')
    red = (1, 0, constants.SGR49)
    assert term.dump()[1] == [['', red, 'bbbbb'],
                              ['', red, 'cc', '', (0, 0, constants.DEFAULTSGR), '   ']]
    assert term.take_history() == [['', red, 'aaaaa']]


def test_wrap_mark_is_the_highest_bit():
    others = [value for name, value in vars(constants).items()
              if name.startswith(('SGR', 'BG_', 'FG_', 'TEXT_END')) and name != 'FG_SHIFT']
    # Finding marks depends on this, and the cells are signed 64-bit numbers
    assert sum(others) < constants.WRAPPED < 2 ** 63
    # The sum is only the same if they share no bits
    assert sum(others) == functools.reduce(operator.or_, others)


def test_alignment_pattern_is_visible(term):
    term.write(b'\x1b[7;31;44m\x1b#8')
    assert set(term.screen[term.CHARACTERS]) == {ord('E')}
    assert set(term.screen[term.ATTRIBUTES]) == {constants.DEFAULTSGR}


# Resizing

def text_rows(term):
    """Return the text of the scrollback rows and of the screen rows."""
    history = [line_text(term._dump_line(*row)) for row in term._history]
    return history, [row_text(term, y) for y in range(term.h)]


def resized(data, *sizes, first=(5, 4)):
    """Return a terminal with some output that was then resized."""
    term = Terminal(*first)
    term.write(data.encode())
    for size in sizes:
        assert term.set_size(*size)
        assert_buffer_sizes(term)
        assert all(len(cells) == term.w for row in term._history for cells in row)
    return term


def test_same_size_changes_nothing():
    term = resized('abcdefg\x1b[2;3r\x1b[2;4H\x1b[31m')
    before = [buffer[:] for buffer in term.screen]
    assert term.set_size(5, 4)
    assert list(term.screen) == before
    assert (term.cy, term.cx) == (1, 3)
    assert (term.scroll_area_y0, term.scroll_area_y1) == (1, 3)


@pytest.mark.parametrize('size, history, screen', [
    ((3, 4), [], ['abc', 'def', 'g', '>']),
    ((3, 2), ['abc', 'def'], ['g', '>']),
    ((10, 4), [], ['abcdefg', '>', '', '']),
    ((5, 2), ['abcde'], ['fg', '>']),
    ((5, 6), [], ['abcde', 'fg', '>', '', '', '']),
])
def test_text_is_wrapped_again(size, history, screen):
    term = resized('abcdefg\r\n>', size)
    assert text_rows(term) == (history, screen)
    assert (term.cy, term.cx) == (screen.index('>'), 1)


def test_rows_that_are_not_wrapped_stay_separate():
    term = resized('abcde\r\nfg\r\n>', (10, 4))
    assert text_rows(term) == ([], ['abcde', 'fg', '>', ''])


def test_resizing_keeps_colors():
    term = resized('\x1b[31mabc\x1b[32mdefg\x1b[41m \x1b[m\r\n>', (4, 4))
    assert text_rows(term)[1] == ['abcd', 'efg', '>', '']
    assert [foreground(cell_attr(term, y, x)) for y, x in [(0, 2), (0, 3), (1, 2)]] == [1, 2, 2]
    # Colored blank cells are part of the text, and new cells have the default colors
    assert background(cell_attr(term, 1, 3)) == 1
    assert cell_attr(term, 2, 0) == cell_attr(term, 3, 0) == constants.DEFAULTSGR


@pytest.mark.parametrize('data, size, rows', [
    ('\u4e2d\u4e2d\u4e2da\r\n>', (4, 4), ['\u4e2d\u4e2d', '\u4e2da', '>', '']),
    ('\u4e2d\u4e2d\u4e2da\r\n>', (3, 4), ['\u4e2d', '\u4e2d', '\u4e2da', '>']),
    ('\u4e2d\u4e2d\u4e2da\r\n>', (8, 4), ['\u4e2d\u4e2d\u4e2da', '>', '', '']),
    ('a\u4e2d\u4e2d\r\n>', (4, 4), ['a\u4e2d', '\u4e2d', '>', '']),
])
def test_wide_characters_are_wrapped_again(data, size, rows):
    assert text_rows(resized(data, size))[1] == rows


@pytest.mark.parametrize('data, line', [
    # Deleting characters moves the mark to the left, and text can follow it
    ('abcdefg\x1b[1;1H\x1b[2P\x1b[1;4HXY\r\n\n>', 'cdeXYfg'),
    ('\u4e2d\u4e2d\u4e2d\x1b[1;3Hx\r\n\n>', '\u4e2dx \u4e2d'),
], ids=['deleted characters', 'wide characters'])
def test_text_after_a_mark_is_kept(data, line):
    assert text_rows(resized(data, (12, 4)))[1][0] == line


def test_wide_characters_replace_two_narrow_ones():
    term = resized('abcde\r\u4e2d\u4e2d\r\n>')
    assert line_text(term.dump()[1][0]) == '\u4e2d\u4e2de'
    term.set_size(12, 4)
    assert text_rows(term)[1][0] == '\u4e2d\u4e2de'


def test_cursor_after_the_last_column():
    term = resized('abcde', (8, 4))
    assert (term.cy, term.cx) == (0, 5)
    term.write(b'f')
    assert row_text(term) == 'abcdef'
    term = resized('abcde', (5, 3))
    term.write(b'f')
    assert text_rows(term)[1] == ['abcde', 'f', '']


def test_column_equal_to_the_new_width_stays():
    term = resized('abc', (3, 4))
    term.write(b'd')
    assert text_rows(term)[1] == ['abc', 'd', '', '']


def test_line_with_the_cursor_is_cut():
    term = resized('one two\r\n$ abcdefgh', (3, 4))
    # The line above is wrapped, the rows of the command are not
    assert text_rows(term) == (['one'], [' tw', 'o', '$ a', 'def'])
    assert (term.cy, term.cx) == (3, 2)
    term.set_size(5, 4)
    assert text_rows(term) == ([], ['one t', 'wo', '$ a', 'def'])


def test_line_with_the_cursor_keeps_its_rows_when_resized_twice():
    term = resized('$ abcdefgh', (4, 4), (3, 4))
    assert text_rows(term) == ([], ['$ a', 'def', '', ''])
    assert marked_rows(term) == [0]


@pytest.mark.parametrize('height, rows', [
    (2, (['aaaaabbbb'], ['bccc', '>'])), (3, ([], ['aaaaabbbb', 'bccc', '>'])),
])
def test_scrollback_line_that_continues_on_the_screen(height, rows):
    assert text_rows(resized('aaaaabbbbbccc\r\n>', (9, height), first=(5, 2))) == rows


def test_taller_window_brings_lines_back(rows_term):
    rows_term.write(b'\r\nr5\r\nr6')
    rows_term.set_size(10, 6)
    assert text_rows(rows_term) == (['r0'], ['r1', 'r2', 'r3', 'r4', 'r5', 'r6'])
    assert (rows_term.cy, rows_term.cx) == (5, 2)
    rows_term.set_size(10, 9)
    assert text_rows(rows_term) == ([], ['r0', 'r1', 'r2', 'r3', 'r4', 'r5', 'r6', '', ''])


def test_empty_last_row_with_the_cursor_brings_lines_back(rows_term):
    rows_term.write(b'\r\n')
    rows_term.set_size(10, 6)
    assert text_rows(rows_term) == ([], ['r0', 'r1', 'r2', 'r3', 'r4', ''])


def test_wider_window_brings_lines_back():
    term = resized('a\r\nb\r\nccccccc\r\n>', (10, 3), first=(5, 3))
    assert text_rows(term) == (['a'], ['b', 'ccccccc', '>'])


@pytest.mark.parametrize('size', [(10, 9), (20, 5)])
def test_no_lines_come_back_after_clear(rows_term, size):
    rows_term.write(b'\r\nr5\x1b[H\x1b[2J>')
    rows_term.set_size(*size)
    assert text_rows(rows_term) == (['r0'], ['>'] + [''] * (size[1] - 1))


def test_blank_rows_are_removed_first(rows_term):
    rows_term.write(b'\x1b[3;1H\x1b[J')
    rows_term.set_size(10, 3)
    assert text_rows(rows_term) == ([], ['r0', 'r1', ''])


def test_text_below_the_cursor(rows_term):
    rows_term.write(b'\x1b[2;1H')
    rows_term.set_size(10, 4)
    assert text_rows(rows_term) == (['r0'], ['r1', 'r2', 'r3', 'r4'])
    assert rows_term.cy == 0
    # The cursor stays visible, so the last line does not fit
    rows_term.set_size(10, 3)
    assert text_rows(rows_term) == (['r0'], ['r1', 'r2', 'r3'])
    assert rows_term.cy == 0


def test_row_whose_next_row_does_not_fit_is_not_marked():
    term = resized('ab\r\ncccccd\x1b[H', (5, 2))
    assert text_rows(term) == ([], ['ab', 'ccccc'])
    assert marked_rows(term) == []


def test_row_before_removed_blank_rows_is_not_marked():
    # The space wraps to a row that is blank then
    term = resized('a\r\nbbbbb \x1b[H', (5, 2))
    assert text_rows(term) == ([], ['a', 'bbbbb'])
    assert marked_rows(term) == []


def test_alternate_screen_is_cut_and_the_main_screen_wrapped():
    term = resized('abcdefg\r\n>\x1b7\x1b[?47h\x1b[2J\x1b[H12345\x1b[4;5H*', (3, 3))
    assert [row_text(term, y) for y in range(3)] == ['123', '', '']
    assert (term.cy, term.cx) == (2, 2)
    term.write(b'\x1b[?47l\x1b8')
    assert text_rows(term) == (['abc'], ['def', 'g', '>'])
    assert (term.cy, term.cx) == (2, 1)


def test_hidden_alternate_screen_is_cut():
    term = resized('\x1b[?47h12345\x1b[?47l', (3, 3), (6, 3))
    term.write(b'\x1b[?47h')
    assert row_text(term) == '123'


def test_main_cursor_moves_with_several_resizes_on_the_alternate_screen():
    term = resized('abcdefg\r\n>\x1b7\x1b[?47h\x1b[H', (3, 3), (5, 2), (8, 4))
    term.write(b'\x1b[?47l\x1b8')
    assert text_rows(term) == ([], ['abcdefg', '>', '', ''])
    assert (term.cy, term.cx) == (1, 1)


SAVE_AND_RESTORE = pytest.mark.parametrize('save, restore', [
    ('\x1b7', b'\x1b8'), ('\x1b[s', b'\x1b[u'),
], ids=['DECSC', 'SCP'])


@SAVE_AND_RESTORE
@pytest.mark.parametrize('column, size, expected', [
    (0, (3, 4), (0, 2)), (1, (3, 4), (1, 0)), (2, (3, 4), (1, 1)), (2, (10, 4), (0, 7)),
    # In the blank part of the row
    (4, (3, 4), (1, 1)), (4, (10, 4), (0, 7)),
])
def test_saved_position_moves_with_its_text(save, restore, column, size, expected):
    # The position is in the second row, which contains "fg"
    term = resized(f'abcdefg\x1b[2;{column + 1}H{save}\x1b[4;1H>', size)
    term.write(restore)
    assert (term.cy, term.cx) == expected


@SAVE_AND_RESTORE
def test_saved_position_in_the_scrollback_comes_back(rows_term, save, restore):
    rows_term.write(b'\x1b[1;2H' + save.encode() + b'\x1b[5;1H')
    rows_term.set_size(10, 2)
    rows_term.write(restore)
    assert (rows_term.cy, rows_term.cx) == (0, 1)
    rows_term.write(b'\x1b[2;1H')
    rows_term.set_size(10, 5)
    rows_term.write(restore)
    assert (rows_term.cy, rows_term.cx) == (0, 1)


def test_position_saved_with_scp_before_the_alternate_screen(rows_term):
    rows_term.write(b'\x1b[s\x1b[?47h\x1b[H')
    rows_term.set_size(10, 3)
    rows_term.write(b'\x1b[?47l\x1b[u')
    assert (rows_term.cy, rows_term.cx) == (2, 2)


def test_position_saved_on_the_alternate_screen_does_not_move(rows_term):
    rows_term.write(b'\x1b[?47h\x1b[2;2H\x1b[s\x1b7')
    rows_term.set_size(10, 3)
    for restore in [b'\x1b[u', b'\x1b8']:
        rows_term.write(b'\x1b[H' + restore)
        assert (rows_term.cy, rows_term.cx) == (1, 1)


@pytest.mark.parametrize('restore', [b'\x1b8', b'\x1b[u'])
def test_restoring_without_saving_after_lines_came_back(rows_term, restore):
    rows_term.write(b'\r\nr5')
    rows_term.set_size(10, 6)
    rows_term.write(restore)
    assert (rows_term.cy, rows_term.cx) == (0, 0)


def test_restoring_after_a_soft_reset_and_a_resize(rows_term):
    rows_term.write(b'\r\nr5\x1b[3;2H\x1b7\x1b[s\x1b[!p\x1b[5;1H')
    rows_term.set_size(10, 6)
    rows_term.write(b'\x1b8')
    assert (rows_term.cy, rows_term.cx) == (2, 1)
    rows_term.write(b'\x1b[u')
    assert (rows_term.cy, rows_term.cx) == (0, 0)


def test_scrollback_rows_of_another_width():
    term = Terminal(80, 4)
    term.write(b'\x1b[?40h\x1b[?3h' + b'x' * 100 + b'\r\n\n\n\n\x1b[?3l1\r\n2\r\n3\r\n4')
    assert {len(chars) for chars, _ in term._history} == {132}
    # Only the height changes
    term.set_size(80, 7)
    assert_buffer_sizes(term)
    history, screen = text_rows(term)
    assert (history, screen) == ([], ['x' * 80, 'x' * 20, '1', '2', '3', '4', ''])


def test_history_after_a_resize_is_not_taken_yet(rows_term):
    rows_term.write(b'\r\nr5\r\nr6')
    assert history_text(rows_term) == ['r0', 'r1']
    rows_term.set_size(20, 5)
    assert history_text(rows_term) == ['r0', 'r1']
    assert rows_term.take_history() == []


def test_narrower_window_keeps_the_history_limit():
    term = Terminal(6, 2, history_lines=3)
    term.write(b'aaaaaa\r\nbbbbbb\r\nc\r\n>')
    term.set_size(3, 2)
    assert text_rows(term) == (['aaa', 'bbb', 'bbb'], ['c', '>'])


def test_resizing_resets_the_region_and_the_tab_stops(term):
    term.write(b'\x1b[2;5r\x1b[3g')
    term.set_size(30, 10)
    assert (term.scroll_area_y0, term.scroll_area_y1) == (0, 10)
    assert term.tab_stops == [0, 8, 16, 24]


def test_resize_is_logged_once_without_text(rows_term, caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    rows_term.set_size(8, 3)
    assert [record.getMessage() for record in caplog.records] == [
        'Resized the terminal from 10x5 to 8x3, 2 lines are in the scrollback']


@pytest.fixture
def clearing_term():
    """A terminal that does not keep its text, with a scrollback line of 7 characters."""
    term = Terminal(5, 2, keep_text_on_resize=False)
    term.write(b'abcdefg\r\n>')
    assert text_rows(term) == (['abcde'], ['fg', '>'])
    return term


@pytest.mark.parametrize('size', [(3, 2), (10, 4), (5, 3)])
def test_resizing_without_keeping_the_text(clearing_term, size):
    clearing_term.take_history()
    clearing_term.set_size(*size)
    assert_buffer_sizes(clearing_term)
    assert (clearing_term.cy, clearing_term.cx) == (0, 0)
    # The scrollback is not changed, so its lines are not new
    assert text_rows(clearing_term) == (['abcde'], [''] * size[1])
    assert clearing_term.take_history() == []


def test_same_size_without_keeping_the_text_changes_nothing(clearing_term):
    clearing_term.set_size(5, 2)
    assert text_rows(clearing_term) == (['abcde'], ['fg', '>'])


def test_resizing_the_alternate_screen_without_keeping_the_text(clearing_term):
    clearing_term.write(b'\x1b7\x1b[?47htext')
    clearing_term.set_size(4, 3)
    assert text_rows(clearing_term) == (['abcde'], ['', '', ''])
    clearing_term.write(b'\x1b[?47l\x1b8x')
    assert_buffer_sizes(clearing_term)
    assert text_rows(clearing_term) == (['abcde'], ['', ' x', ''])


def test_keeping_the_text_can_be_turned_on_later():
    term = Terminal(5, 2, keep_text_on_resize=False)
    term.write(b'aaaaabbbbbccc\r\n1\r\n>')
    term.keep_text_on_resize = True
    term.set_size(15, 2)
    assert text_rows(term) == (['aaaaabbbbbccc'], ['1', '>'])


def test_turning_it_on_after_the_scrollback_got_another_width(clearing_term):
    clearing_term.set_size(8, 2)
    clearing_term.write(b'1234567890\r\n>')
    clearing_term.keep_text_on_resize = True
    clearing_term.set_size(12, 3)
    assert_buffer_sizes(clearing_term)
    assert text_rows(clearing_term) == ([], ['abcde', '1234567890', '>'])


# A background color that reaches the right edge fills the row

BLUE = constants.SGR39 | 4
RED = constants.SGR49 | 1 << constants.FG_SHIFT
GREEN = constants.SGR49 | 2 << constants.FG_SHIFT


def color_rows(term):
    """Return a string per row: "." for the default colors, "4" for a blue background,
    and "?" for all other attributes."""
    names = {constants.DEFAULTSGR: '.', BLUE: '4'}
    attrs = [names.get(attr & ~constants.WRAPPED, '?') for attr in term.screen[term.ATTRIBUTES]]
    return [''.join(attrs[start:start + term.w]) for start in range(0, len(attrs), term.w)]


def blue_rows(*rows):
    """Return output that writes blue spaces up to column 8 in some rows, counted from 1."""
    return '\x1b[44m' + ''.join(f'\x1b[{row}H' + ' ' * 8 for row in rows) + '\x1b[m'


def test_default_colors_leave_no_color_number(term, feed):
    feed(term, b'\x1b[31;44m\x1b[39m')
    assert term.attr == BLUE
    feed(term, b'\x1b[31m\x1b[49m')
    assert term.attr == RED
    feed(term, b'\x1b[38;5;200;48;5;100;39;49m')
    assert term.attr == constants.DEFAULTSGR


@pytest.mark.parametrize('sizes, expected', [
    ([(3, 4)], '..4'),
    ([(8, 4)], '..444444'),
    ([(3, 4), (8, 4)], '..444444'),
])
@pytest.mark.parametrize('end', ['\r\n>', '\x1b[1;2H'], ids=['cursor below', 'cursor inside'])
def test_bar_has_the_width_of_the_window(sizes, expected, end):
    term = resized('ab\x1b[44m   \x1b[m' + end, *sizes)
    assert color_rows(term)[0] == expected
    assert set(''.join(color_rows(term)[1:])) == {'.'}
    assert text_rows(term) == ([], ['ab', '>' if '>' in end else '', '', ''])


@pytest.mark.parametrize('sizes', [[(8, 4)], [(3, 4)], [(4, 2), (9, 7), (3, 5)]])
def test_bar_is_the_same_after_returning_to_the_first_size(sizes):
    data = 'ab\x1b[44m   \x1b[m\r\n>'
    term = resized(data, *sizes, (5, 4))
    assert term.screen == resized(data).screen
    assert not term._history


def test_bar_is_lost_if_the_text_fills_the_row():
    term = resized('ab\x1b[44m   \x1b[m\r\n>', (2, 4), (5, 4))
    assert text_rows(term) == ([], ['ab', '>', '', ''])
    assert color_rows(term) == ['.....'] * 4


def test_colored_screen_changes_its_size():
    data = blue_rows(1, 2, 3, 4, 5) + '\x1b[44m\x1b[Hone\x1b[2Htwo\x1b[H'
    term = resized(data, (5, 5), first=(8, 5))
    assert text_rows(term) == ([], ['one', 'two', '', '', ''])
    assert color_rows(term) == ['44444'] * 5
    assert term.set_size(10, 8)
    assert text_rows(term) == ([], ['one', 'two'] + [''] * 6)
    assert color_rows(term) == ['4' * 10] * 8


def test_colored_band_above_other_rows_stays():
    term = resized(blue_rows(3) + '\x1b[H', (8, 5), first=(8, 4))
    assert color_rows(term) == ['.' * 8] * 2 + ['4' * 8] + ['.' * 8] * 2


def test_new_rows_below_a_status_bar_have_the_default_colors():
    data = blue_rows(4) + '\x1b[44m\x1b[4Hstatus\x1b[m\x1b[H'
    term = resized(data, (8, 6), first=(8, 4))
    assert text_rows(term)[1] == ['', '', '', 'status', '', '']
    assert color_rows(term) == ['.' * 8] * 3 + ['4' * 8] + ['.' * 8] * 2


def test_joined_rows_above_a_status_bar_leave_a_row_with_the_default_colors():
    data = blue_rows(4) + '\x1b[44m\x1b[4Hstatus\x1b[m\x1b[Habcdefghij\r\n>'
    term = resized(data, (12, 4), first=(8, 4))
    assert text_rows(term) == ([], ['abcdefghij', '>', 'status', ''])
    assert color_rows(term) == ['.' * 12] * 2 + ['4' * 12, '.' * 12]


@pytest.mark.parametrize('size, text, colors', [
    ((8, 4), ['ab', '>', '', ''], ['..4.....'] + ['.' * 8] * 3),
    ((2, 4), ['ab', '', '>', ''], ['..', '4.', '..', '..']),
])
def test_color_that_ends_before_the_right_edge_is_text(size, text, colors):
    term = resized('ab\x1b[44m \x1b[m\r\n>', size)
    assert text_rows(term) == ([], text)
    assert color_rows(term) == colors


@pytest.mark.parametrize('sgr', ['1;44', '4;44', '7;44', '8;44', '31;44', '7', '31'])
def test_cells_with_other_attributes_do_not_fill_the_row(sgr):
    term = resized(f'ab\x1b[{sgr}m   \x1b[m\r\n>', (8, 4), (3, 4))
    assert color_rows(term)[:3] == ['..?', '??.', '...']


@pytest.mark.parametrize('size, text, colors', [
    ((10, 4), ['abcdefg', '>', '', ''], ['.......444'] + ['.' * 10] * 3),
    ((4, 4), ['abcd', 'efg', '>', ''], ['....', '...4', '....', '....']),
])
def test_fill_after_a_wrapped_line(size, text, colors):
    term = resized('abcdefg\x1b[44m   \x1b[m\r\n>', size)
    assert text_rows(term) == ([], text)
    assert color_rows(term) == colors


@pytest.mark.parametrize('width', [3, 8])
def test_bar_in_the_scrollback(width):
    term = resized('ab\x1b[44m   \x1b[m\r\n1\r\n2', (width, 2), first=(5, 2))
    assert text_rows(term) == (['ab'], ['1', '2'])
    assert list(term._history[0][term.ATTRIBUTES]) == \
        [constants.DEFAULTSGR] * 2 + [BLUE] * (width - 2)


def test_bar_after_the_colors_were_reset_separately():
    term = resized('ab\x1b[31m\x1b[39;49m\x1b[44m   \x1b[m\r\n>', (3, 4), (8, 4))
    assert color_rows(term)[0] == '..444444'


def test_fill_on_the_alternate_screen():
    term = resized('\x1b[?47h' + blue_rows(1, 2, 3, 4) + '\x1b[H', (10, 6), first=(8, 4))
    assert color_rows(term) == ['4' * 10] * 4 + ['.' * 10] * 2


DRAGGED = [(width, 4) for width in [*range(9, 1, -1), *range(3, 11)]]


@pytest.mark.parametrize('sizes', [[(3, 4)], [(3, 4), (3, 6)], [(3, 4), (2, 4)], DRAGGED],
                         ids=['once', 'twice', 'narrower', 'dragged'])
def test_colored_text_that_once_reached_the_edge_does_not_spread(sizes):
    data = 'ab\x1b[44m \x1b[m\r\n>'
    term = resized(data, *sizes, (10, 4), first=(10, 4))
    assert term.screen == resized(data, first=(10, 4)).screen
    assert not term._history


@pytest.mark.parametrize('start', ['', '\x1b[?47h'], ids=['cursor line', 'alternate screen'])
def test_color_that_was_cut_does_not_spread(start):
    term = resized(start + 'a\x1b[44m    \x1b[mb\x1b[H', (3, 4), (3, 5), (8, 4), first=(8, 4))
    assert color_rows(term)[0] == '.44.....'


# "ab", four blue spaces, and "x"
WRAPPED_COLOR = 'ab\x1b[44m    \x1b[mx'


@pytest.mark.parametrize('first', [(10, 2), (4, 2)], ids=['resized', 'wrapped by the program'])
def test_color_does_not_spread_if_the_next_row_does_not_fit(first):
    # The cursor is in the first row, so the end of the line below it is lost
    term = Terminal(first[0], 3)
    term.write(('>\x1b[2H' + WRAPPED_COLOR + '\x1b[1;2H').encode())
    term.set_size(4, 2)
    term.set_size(10, 2)
    assert text_rows(term) == ([], ['>', 'ab'])
    assert color_rows(term) == ['.' * 10, '..44......']


@pytest.mark.parametrize('first', [(10, 2), (4, 2)], ids=['resized', 'wrapped by the program'])
def test_color_in_the_scrollback_does_not_spread_after_clearing_the_screen(first):
    term = resized(WRAPPED_COLOR + '\r\n>', (4, 2), first=first)
    term.write(b'\x1b[H\x1b[2J')
    term.set_size(10, 2)
    assert text_rows(term) == (['ab'], ['', ''])
    assert list(term._history[0][term.ATTRIBUTES]) == \
        [constants.DEFAULTSGR] * 2 + [BLUE] * 2 + [constants.DEFAULTSGR] * 6


def test_color_does_not_spread_after_erasing_the_next_row():
    term = resized(WRAPPED_COLOR + '\x1b[2K\x1b[4H>', (10, 4), first=(4, 4))
    assert color_rows(term)[0] == '..44......'


def test_erasing_after_a_resize_fills_the_row_again():
    term = resized('ab\x1b[44m \x1b[m\r\n>', (3, 4), first=(10, 4))
    term.write(b'\x1b[1;3H\x1b[44m\x1b[K')
    term.set_size(8, 4)
    assert color_rows(term)[0] == '..444444'


def test_end_of_colored_text_is_not_visible():
    term = resized('ab\x1b[44m  \x1b[m\r\n>\x1b[4H\n', (4, 4), first=(10, 4))
    line = ['', (0, 0, constants.DEFAULTSGR), 'ab', '', (0, 4, constants.SGR39), '  ']
    assert term.history() == [line]
    term = resized('ab\x1b[44m  \x1b[m\r\n>', (4, 4), first=(10, 4))
    assert term.dump()[1][0] == line


def test_moved_end_of_colored_text_is_not_visible():
    term = resized('ab\x1b[44m  \x1b[m\r\n>', (4, 4), first=(10, 4))
    # Deleting a character moves the last cell to the left
    term.write(b'\x1b[1;1H\x1b[P')
    flags = {item[2] for item in term.dump()[1][0] if isinstance(item, tuple)}
    assert flags == {constants.DEFAULTSGR, constants.SGR39}


def test_colored_text_up_to_the_edge_does_not_fill_the_row():
    term = resized('ab\x1b[44mcde\x1b[m\r\n>', (10, 4))
    assert color_rows(term)[0] == '..444.....'


def test_blank_cells_in_another_color_before_the_fill_are_text():
    term = resized('a\x1b[41m  \x1b[44m   \x1b[m\r\n>', (4, 4), first=(6, 4))
    assert text_rows(term) == ([], ['a', '>', '', ''])
    assert color_rows(term)[0] == '.??4'


# Erasing with the current background color

def erased(sequence, sgr, position='\x1b[2;3H'):
    """Return a 5x4 terminal, full of text, after a sequence in the given color."""
    term = Terminal(5, 4)
    text = ''.join(f'\x1b[{row}H{row}bcde' for row in range(1, 5))
    term.write(f'{text}{position}\x1b[{sgr}m{sequence}'.encode())
    assert_buffer_sizes(term)
    return term


REGION = '\x1b[2;3r'
ERASING = pytest.mark.parametrize('sequence, position, expected', [
    ('\x1b[J', '\x1b[2;3H', ['.....', '..444', '44444', '44444']),
    ('\x1b[1J', '\x1b[2;3H', ['44444', '444..', '.....', '.....']),
    ('\x1b[2J', '\x1b[2;3H', ['44444', '44444', '44444', '44444']),
    ('\x1b[K', '\x1b[2;3H', ['.....', '..444', '.....', '.....']),
    ('\x1b[1K', '\x1b[2;3H', ['.....', '444..', '.....', '.....']),
    ('\x1b[2K', '\x1b[2;3H', ['.....', '44444', '.....', '.....']),
    ('\x1b[2X', '\x1b[2;3H', ['.....', '..44.', '.....', '.....']),
    ('\x1b[2@', '\x1b[2;3H', ['.....', '..44.', '.....', '.....']),
    ('\x1b[2P', '\x1b[2;3H', ['.....', '...44', '.....', '.....']),
    ('\x1b[L', '\x1b[2;3H', ['.....', '44444', '.....', '.....']),
    ('\x1b[M', '\x1b[2;3H', ['.....', '.....', '.....', '44444']),
    ('\x1b[S', '\x1b[2;3H', ['.....', '.....', '.....', '44444']),
    ('\x1b[2T', '\x1b[2;3H', ['44444', '44444', '.....', '.....']),
    ('\n', '\x1b[4;3H', ['.....', '.....', '.....', '44444']),
    ('\x1bD', '\x1b[4;3H', ['.....', '.....', '.....', '44444']),
    ('\x1bE', '\x1b[4;3H', ['.....', '.....', '.....', '44444']),
    ('\x1bM', '\x1b[1;3H', ['44444', '.....', '.....', '.....']),
    ('\x1b[L', REGION + '\x1b[2;3H', ['.....', '44444', '.....', '.....']),
    ('\x1b[M', REGION + '\x1b[2;3H', ['.....', '.....', '44444', '.....']),
    ('\x1b[S', REGION, ['.....', '.....', '44444', '.....']),
    ('\x1b[T', REGION, ['.....', '44444', '.....', '.....']),
    ('\n', REGION + '\x1b[3;3H', ['.....', '.....', '44444', '.....']),
    ('\x1bD', REGION + '\x1b[3;3H', ['.....', '.....', '44444', '.....']),
    ('\x1bE', REGION + '\x1b[3;3H', ['.....', '.....', '44444', '.....']),
    ('\x1bM', REGION + '\x1b[2;3H', ['.....', '44444', '.....', '.....']),
])


@ERASING
def test_erased_cells_get_only_the_background_color(sequence, position, expected):
    # Not bold, underlined, inverse, concealed, or red
    term = erased(sequence, '1;4;7;8;31;44', position)
    assert color_rows(term) == expected


@ERASING
def test_erasing_with_the_default_background(sequence, position, expected):
    term = erased(sequence, '1;4;7;8;31;44;49', position)
    assert color_rows(term) == ['.....'] * 4


@pytest.mark.parametrize('sgr, color', [('41', 1), ('104', 12), ('48;5;200', 200),
                                        ('48;2;255;128;1', constants.BG_RGB | ORANGE),
                                        ('48;2;0;0;0', constants.BG_RGB)])
def test_erasing_with_other_background_colors(sgr, color):
    term = erased('\x1b[K', sgr)
    assert [cell_attr(term, 1, x) for x in range(5)] == \
        [constants.DEFAULTSGR] * 2 + [constants.SGR39 | color] * 3


def test_24_bit_background_fills_new_columns_and_the_scrollback():
    term = resized('ab\x1b[1;4;31;48;2;255;128;1m\x1b[K\x1b[m\r\n>', (3, 4), (8, 4))
    fill = rgb_attr(bg=ORANGE)
    row = [constants.DEFAULTSGR] * 2 + [fill] * 6
    assert [cell_attr(term, 0, x) for x in range(8)] == row
    term.write(b'\x1b[4H\n')
    assert list(term._history[0][term.ATTRIBUTES]) == row
    assert term.take_history() == [['', (0, 0, constants.DEFAULTSGR), 'ab', '',
                                    (0, ORANGE, constants.SGR39 | constants.BG_RGB), ' ' * 6]]


def test_erasing_in_color_with_split_input(feed):
    term = Terminal(5, 2)
    feed(term, b'ab\x1b[44m\x1b[K\x1b[m\r\n>')
    assert text_rows(term)[1] == ['ab', '>']
    assert color_rows(term) == ['..444', '.....']


@pytest.mark.parametrize('position, expected', [
    ('\x1b[4;4H', ['.....', '.....', '...44', '4....']),
    (REGION + '\x1b[3;4H', ['.....', '...44', '4....', '.....']),
])
def test_wrapped_text_colors_only_its_own_cells(position, expected):
    term = erased('xyz', '44', position)
    assert color_rows(term) == expected


def test_line_feed_after_wrapped_text_colors_the_new_row():
    term = erased('xyz\n', '44', '\x1b[4;4H')
    assert color_rows(term) == ['.....', '...44', '4....', '44444']


def test_erased_rows_move_into_the_scrollback():
    term = erased('\x1b[2J\x1b[m\x1b[4H\n\n', '44')
    assert [list(row[term.ATTRIBUTES]) for row in term._history] == [[BLUE] * 5] * 2
    assert color_rows(term) == ['44444'] * 2 + ['.....'] * 2


def test_erased_bar_has_the_width_of_the_window():
    term = resized('ab\x1b[44m\x1b[K\x1b[m\r\n>', (3, 4), (8, 4))
    assert color_rows(term) == ['..444444'] + ['.' * 8] * 3


# Random resizing

def random_line(rng):
    """Return a line that does not end with a blank cell."""
    line = ''
    for _ in range(rng.randrange(6)):
        line += '\x1b[%dm' % rng.choice([0, 31, 42])
        line += ''.join(rng.choice('ab \u4e2d') for _ in range(rng.randrange(20)))
    return line + '\x1b[mx' if line else ''


def line_with_cursor(term, rows):
    """Return the first and the last row of the line with the cursor."""
    first = last = len(term._history) + term.cy
    while first and is_marked(rows[first - 1]):
        first -= 1
    while is_marked(rows[last]):
        last += 1
    return first, last


def all_rows(term):
    return list(term._history) + [term._peek(y, 0, y + 1, term.w) for y in range(term.h)]


@pytest.mark.parametrize('seed', range(150))
def test_text_is_the_same_after_returning_to_the_first_size(seed):
    rng = random.Random(seed)
    term = Terminal(rng.randrange(2, 30), rng.randrange(2, 12))
    command = 'x' * rng.randrange(40)
    lines = [random_line(rng) for _ in range(rng.randrange(25))]
    term.write('\r\n'.join(lines + [command]).encode())
    size = (term.w, term.h)
    rows = all_rows(term)
    first, last = line_with_cursor(term, rows)
    column, smallest = term.cx, term.w
    alternate = rng.random() < 0.3
    enter, leave = rng.choice([(b'\x1b7\x1b[?47h', b'\x1b[?47l\x1b8'),
                               (b'\x1b[?1049h', b'\x1b[?1049l')])
    if alternate:
        term.write(enter + b'\x1b[2J\x1b[H')
    for _ in range(rng.randrange(1, 6)):
        term.set_size(rng.randrange(2, 30), rng.randrange(2, 12))
        assert_buffer_sizes(term)
        smallest = min(smallest, term.w)
    term.set_size(*size)
    if alternate:
        term.write(leave)
    after = all_rows(term)
    first_after, last_after = line_with_cursor(term, after)
    assert after[:first_after] == rows[:first]
    assert last_after - first_after == last - first
    if smallest >= min(len(command), size[0]):
        assert after[first_after:last_after + 1] == rows[first:last + 1]
        assert term.cx == column


def colored_cells(term):
    """Return the positions of the cells with a background color in each line.

    The rows of a wrapped line are joined. The result ends with the line of the cursor.
    """
    lines = [[]]
    for row in all_rows(term)[:len(term._history) + term.cy + 1]:
        lines[-1] += row[term.ATTRIBUTES]
        if not is_marked(row):
            lines.append([])
    return [{x for x, attr in enumerate(line) if not attr & constants.SGR49}
            for line in lines[:-1]]


@pytest.mark.parametrize('seed', range(150))
def test_background_colors_never_spread(seed):
    rng = random.Random(seed)
    size = (rng.randrange(2, 30), rng.randrange(2, 12))
    data = ''
    for _ in range(rng.randrange(1, 25)):
        for _ in range(rng.randrange(4)):
            data += '\x1b[%sm' % rng.choice(['0', '31', '44', '104', '7', '39;49',
                                           '48;2;0;0;9', '48:2::255:128:1'])
            data += ''.join(rng.choice('ab ') for _ in range(rng.randrange(15)))
        data += rng.choice(['', '\x1b[K', '\x1b[44m\x1b[K']) + rng.choice(['', '\x1b[m']) + '\r\n'
    term = resized(data + '\x1b[m>', first=size)
    before = colored_cells(term)
    for _ in range(rng.randrange(1, 6)):
        term.set_size(rng.randrange(2, 30), rng.randrange(2, 12))
        assert_buffer_sizes(term)
    term.set_size(*size)
    after = colored_cells(term)
    assert len(after) == len(before)
    # A fill can be lost if the text exactly filled a row, but no other cell gets a color
    for line_before, line_after in zip(before, after):
        assert line_after <= line_before


@pytest.mark.parametrize('seed', range(150))
def test_text_colors_never_reach_the_edge_of_a_wide_window(seed):
    rng = random.Random(seed)
    term = Terminal(rng.randrange(2, 30), rng.randrange(2, 12))
    for _ in range(rng.randrange(1, 8)):
        for _ in range(rng.randrange(8)):
            # At most 30 cells. The last one is not blank, so no color fills a row.
            text = ''.join(rng.choice(['a', ' ', '\x1b[44m ', '\x1b[m'])
                           for _ in range(rng.randrange(30)))
            term.write((text + '\x1b[mx\r\n').encode())
        term.write(rng.choice(['', '', '\x1b[%dH' % rng.randrange(1, 12), '\x1b[H\x1b[2J',
                               '\x1b[K', '\x1b[J', '\x1b[1J', '\x1b[2K']).encode())
        term.set_size(rng.randrange(2, 30), rng.randrange(2, 12))
        assert_buffer_sizes(term)
    # This is wider than any line, also if new text continues in old text
    term.set_size(400, 5)
    for row in all_rows(term):
        assert row[term.ATTRIBUTES][-1] == constants.DEFAULTSGR


# Alternate screen with mode ?1049

ENTER, LEAVE = b'\x1b[?1049h', b'\x1b[?1049l'
# Changes the text, the colors, the cursor, the character set, origin mode, and autowrap
PROGRAM = b'\x1b[0;1;44m\x1b(B\x0f\x1b[2Jprogram\x1b[?6h\x1b[?7l\x1b[3;3H'
DEFAULT_STATE = (constants.DEFAULTSGR, 0, [0, 0], True, False)


def saved_state(term):
    """Return everything except for the position that DECSC saves."""
    return (term.attr, term.vt100_charset_g_sel, term.vt100_charset_g[:],
            term.vt100_mode_autowrap, term.vt100_mode_origin)


def everything(term):
    """Return a copy of the shown screen, the position, and the state that DECSC saves."""
    return [cells[:] for cells in term.screen], (term.cy, term.cx), saved_state(term)


def assert_blank(term):
    assert set(term.screen[term.CHARACTERS]) == {0x20}
    assert set(term.screen[term.ATTRIBUTES]) == {constants.DEFAULTSGR}


def test_1049_shows_a_blank_screen_and_restores_the_main_screen(rows_term, feed):
    rows_term.write(b'\x1b[31m\x1b)0\x0e\x1b[2;4H')
    screen, position, state = everything(rows_term)
    feed(rows_term, ENTER)
    assert_blank(rows_term)
    assert ((rows_term.cy, rows_term.cx), saved_state(rows_term)) == (position, state)
    feed(rows_term, PROGRAM)
    assert saved_state(rows_term) != state
    feed(rows_term, LEAVE)
    assert everything(rows_term) == (screen, position, state)
    # The graphical character set is active again too
    rows_term.write(b'q')
    assert row_text(rows_term, 1) == 'r1 \u2014'
    assert cell_attr(rows_term, 1, 3) == RED


def test_1049_removes_old_text_with_the_default_colors(rows_term):
    rows_term.write(b'\x1b[?47h\x1b[41m\x1b[2Jold\x1b[?47l\x1b[44m' + ENTER)
    assert_blank(rows_term)


@ALTERNATE_MODES
def test_leaving_with_1049_clears_the_alternate_screen(rows_term, mode):
    # The background color of the program must not stay either
    rows_term.write(mode + b'h' + PROGRAM + LEAVE)
    assert text_rows(rows_term) == ([], ['r0', 'r1', 'r2', 'r3', 'r4'])
    rows_term.write(b'\x1b[?47h')
    assert_blank(rows_term)


@pytest.mark.parametrize('modes', ['?1;1049', '?1049;1'])
def test_1049_combined_with_another_mode(rows_term, feed, modes):
    feed(rows_term, b'\x1b[%sh' % modes.encode())
    assert_blank(rows_term)
    assert rows_term.vt100_mode_cursorkey
    feed(rows_term, PROGRAM + b'\x1b[%sl' % modes.encode())
    assert text_rows(rows_term) == ([], ['r0', 'r1', 'r2', 'r3', 'r4'])
    assert (rows_term.cy, rows_term.cx) == (4, 2)
    assert not rows_term.vt100_mode_cursorkey


def test_1049_with_the_terminfo_strings(rows_term, feed):
    # smcup and rmcup of xterm-256color
    before = everything(rows_term)
    feed(rows_term, b'\x1b[?1049h\x1b[22;0;0t')
    assert_blank(rows_term)
    feed(rows_term, PROGRAM + b'\x1b[?1049l\x1b[23;0;0t')
    assert everything(rows_term) == before
    assert rows_term.read() == b''


def test_1049_keeps_pending_wrap(rows_term):
    rows_term.write(b'\x1b[2;1H' + b'x' * 10 + ENTER + b'\x1b[H' + LEAVE + b'y')
    assert text_rows(rows_term)[1] == ['r0', 'x' * 10, 'y2', 'r3', 'r4']
    assert marked_rows(rows_term) == [1]


@pytest.mark.parametrize('before, inside, autowrap, origin', [
    (b'\x1b[?6h\x1b[?7l', b'\x1b[?6l\x1b[?7h', False, True),
    (b'', b'\x1b[?6h\x1b[?7l', True, False),
])
def test_1049_restores_origin_mode_and_autowrap(rows_term, before, inside, autowrap, origin):
    rows_term.write(before + ENTER + inside + LEAVE)
    assert (rows_term.vt100_mode_autowrap, rows_term.vt100_mode_origin) == (autowrap, origin)


@ALTERNATE_MODES
def test_entering_with_1049_on_the_alternate_screen_does_nothing(rows_term, mode):
    rows_term.write(mode + b'h' + PROGRAM)
    before = everything(rows_term)
    rows_term.write(ENTER)
    assert everything(rows_term) == before
    rows_term.write(LEAVE)
    assert text_rows(rows_term)[1] == ['r0', 'r1', 'r2', 'r3', 'r4']
    assert (rows_term.cy, rows_term.cx) == (4, 2)


@pytest.mark.parametrize('start', [b'', b'\x1b7', ENTER + LEAVE],
                         ids=['nothing saved', 'DECSC', 'second time'])
def test_leaving_with_1049_on_the_main_screen_does_nothing(rows_term, start):
    rows_term.write(start + b'\x1b[31m\x1b[2;4Hnew')
    before = everything(rows_term)
    rows_term.write(LEAVE)
    assert everything(rows_term) == before


# The cursor is at (4, 2) and red when the main screen is left for the last time
@pytest.mark.parametrize('data, position, attr', [
    (ENTER + PROGRAM + b'\x1b[?47l\x1b8', (4, 2), RED),
    (b'\x1b[?47h' + PROGRAM + LEAVE, (4, 2), constants.DEFAULTSGR),
    (b'\x1b[32m\x1b[2;4H' + ENTER + LEAVE + b'\x1b[31m\x1b[5;3H\x1b[?47h' + PROGRAM + LEAVE,
     (1, 3), GREEN),
    (b'\x1b[32m\x1b[2;4H\x1b7\x1b[31m\x1b[5;3H\x1b[?47h' + PROGRAM + LEAVE, (1, 3), GREEN),
    (b'\x1b[32m\x1b[2;4H\x1b7\x1b[31m\x1b[5;3H' + ENTER + PROGRAM + LEAVE + b'\x1b[H\x1b[m\x1b8',
     (4, 2), RED),
    (ENTER + PROGRAM + b'\x1b7' + LEAVE, (4, 2), RED),
    (ENTER + PROGRAM + b'\x1b7' + LEAVE + b'\x1b[H\x1b[m\x1b8', (4, 2), RED),
    (ENTER + PROGRAM + b'\x1b[!p' + LEAVE, (4, 2), constants.DEFAULTSGR),
], ids=['1049h 47l DECRC', '47h 1049l', '1049h 1049l 47h 1049l', 'DECSC 47h 1049l',
        'DECSC 1049h 1049l DECRC', 'DECSC inside', 'DECSC inside and DECRC after',
        'soft reset'])
def test_position_and_colors_after_leaving(rows_term, feed, data, position, attr):
    rows_term.write(b'\x1b[31m')
    feed(rows_term, data)
    assert text_rows(rows_term) == ([], ['r0', 'r1', 'r2', 'r3', 'r4'])
    assert ((rows_term.cy, rows_term.cx), rows_term.attr) == (position, attr)


@pytest.mark.parametrize('data', [b'\x1b[?47h' + PROGRAM, ENTER + PROGRAM + b'\x1b[!p\x1b[H'],
                         ids=['47h', 'soft reset'])
def test_leaving_with_1049_without_a_saved_position_resets_the_state(rows_term, data):
    rows_term.write(b'\x1b[31m\x1b)0\x0e\x1b[?6h\x1b[?7l\x1b[2;4H' + data)
    # The program turns everything on that has to be reset
    rows_term.write(b'\x1b[42m\x1b)0\x0e\x1b[?6h\x1b[?7l' + LEAVE + b'q')
    assert saved_state(rows_term) == DEFAULT_STATE
    assert (rows_term.cy, rows_term.cx) == (1, 4)
    assert row_text(rows_term, 1) == 'r1 q'


def test_region_stays_active_after_leaving_with_1049(rows_term):
    rows_term.write(ENTER + b'\x1b[2;4r' + LEAVE)
    assert (rows_term.scroll_area_y0, rows_term.scroll_area_y1) == (1, 4)


@pytest.mark.parametrize('sizes, rows, position', [
    ([(3, 4)], ['abc', 'def', 'g', '>'], (3, 1)),
    ([(3, 3), (5, 2), (8, 4)], ['abcdefg', '>', '', ''], (1, 1)),
])
def test_cursor_moves_with_its_text_until_leaving_with_1049(sizes, rows, position):
    term = resized('abcdefg\r\n>\x1b[?1049h\x1b[Hprogram\x1b[H', *sizes)
    term.write(LEAVE)
    assert text_rows(term) == ([], rows)
    assert (term.cy, term.cx) == position


def test_main_cursor_moves_with_its_text_if_no_position_is_saved():
    term = resized('abcdefg\r\n>\x1b[?47h\x1b[Hprogram\x1b[H', (3, 4))
    term.write(LEAVE)
    assert text_rows(term) == ([], ['abc', 'def', 'g', '>'])
    assert (term.cy, term.cx) == (3, 1)


@ALTERNATE_MODES
def test_leaving_with_1049_after_a_resize_without_keeping_the_text(mode):
    term = Terminal(10, 5, keep_text_on_resize=False)
    term.write(b'\x1b[5;9Hx' + mode + b'htext')
    term.set_size(4, 3)
    assert_blank(term)
    term.write(LEAVE)
    assert_blank(term)
    assert 0 <= term.cx < 4 and 0 <= term.cy < 3
    term.write(b'ab')
    assert_buffer_sizes(term)


def test_output_with_1049_is_not_in_the_scrollback(rows_term):
    rows_term.write(ENTER + b'line\r\n' * 20 + LEAVE)
    assert text_rows(rows_term) == ([], ['r0', 'r1', 'r2', 'r3', 'r4'])
    rows_term.write(b'\n')
    assert history_text(rows_term) == ['r0']


def test_leaving_with_1049_after_a_hard_reset_does_nothing(rows_term):
    rows_term.write(ENTER + PROGRAM + b'\x1bcnew\x1b[31m')
    before = everything(rows_term)
    rows_term.write(LEAVE)
    assert everything(rows_term) == before


def test_mode_47_saves_and_restores_nothing(rows_term):
    rows_term.write(b'\x1b[32m\x1b[2;4H\x1b7\x1b[31m\x1b[5;3H\x1b[?47h')
    assert ((rows_term.cy, rows_term.cx), rows_term.attr) == ((4, 2), RED)
    rows_term.write(PROGRAM)
    _, position, state = everything(rows_term)
    rows_term.write(b'\x1b[?47l')
    assert ((rows_term.cy, rows_term.cx), saved_state(rows_term)) == (position, state)
    rows_term.write(b'\x1b8')
    assert ((rows_term.cy, rows_term.cx), rows_term.attr) == ((1, 3), GREEN)


def test_changed_screen_is_logged(caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    term = Terminal(80, 24)
    term.write(b'\x1b[?47l' + LEAVE + b'\x1b[!p\x1bc')
    assert caplog.records == []
    term.write(ENTER + ENTER + b'\x1b[?47h\x1b[!psecret' + LEAVE + LEAVE + b'\x1b[?47l')
    term.write(b'\x1b[?47h\x1b[?47l' + ENTER + b'\x1bc\x1bc')
    to_alternate = 'Switched to the alternate screen'
    to_main = 'Switched to the main screen'
    assert [record.getMessage() for record in caplog.records] == [to_alternate, to_main] * 3


# Mouse modes

@pytest.mark.parametrize('data, tracking, mouse_format', [
    (b'\x1b[?1000h', 1000, 0),
    (b'\x1b[?1002h', 1002, 0),
    (b'\x1b[?1006h', 0, 1006),
    (b'\x1b[?1006;1000h', 1000, 1006),
    (b'\x1b[?1000h\x1b[?1002h', 1002, 0),
    (b'\x1b[?1002h\x1b[?1000h', 1000, 0),
    (b'\x1b[?1000h\x1b[?1000l', 0, 0),
    (b'\x1b[?1002h\x1b[?1002l', 0, 0),
    (b'\x1b[?1002h\x1b[?1000l', 0, 0),
    (b'\x1b[?1000h\x1b[?1002l', 0, 0),
    (b'\x1b[?1002;1006h\x1b[?1002l', 0, 1006),
    (b'\x1b[?1002;1006h\x1b[?1006l', 1002, 0),
    (b'\x1b[?1002;1006h\x1bc', 0, 0),
    (b'\x1b[?1002;1006h\x1b[!p', 0, 0),
    (b'\x1b[?1003h', 1003, 0),
    (b'\x1b[?1000h\x1b[?1003h', 1003, 0),
    (b'\x1b[?1002h\x1b[?1003h', 1003, 0),
    (b'\x1b[?1003h\x1b[?1002h', 1002, 0),
    (b'\x1b[?1000h\x1b[?1003l', 0, 0),
    (b'\x1b[?1002h\x1b[?1003l', 0, 0),
    (b'\x1b[?1003h\x1b[?1003l', 0, 0),
    (b'\x1b[?1003h\x1b[?1000l', 0, 0),
    (b'\x1b[?1003h\x1b[?1002l', 0, 0),
    (b'\x1b[?1003;1006h\x1bc', 0, 0),
    (b'\x1b[?1003;1006h\x1b[!p', 0, 0),
])
def test_mouse_modes(term, feed, data, tracking, mouse_format):
    feed(term, data)
    assert (term.vt100_mode_mouse, term.vt100_mode_mouse_format) == (tracking, mouse_format)
    assert row_text(term) == ''
    assert term.read() == b''


def test_changed_mouse_tracking_is_logged(caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    term = Terminal(80, 24)
    term.write(b'\x1b[?1000l\x1b[!p\x1bc')
    assert caplog.records == []
    term.write(b'\x1b[?1000h\x1b[?1000h\x1b[?1002h\x1b[?1002l\x1b[?1002l')
    term.write(b'\x1b[?1000h\x1b[!p\x1b[?1000h\x1bc')
    term.write(b'\x1b[?1003h\x1b[?1003h\x1b[?1003l\x1b[?1003l')
    modes = [record.args[0] for record in caplog.records]
    assert modes == [1000, 1002, 0, 1000, 0, 1000, 0, 1003, 0]


@pytest.mark.parametrize('data, mouse_format', [
    (b'\x1b[?1005h', 1005),
    (b'\x1b[?1005l', 0),
    (b'\x1b[?1005h\x1b[?1005l', 0),
    (b'\x1b[?1005h\x1b[?1006h', 1006),
    (b'\x1b[?1006h\x1b[?1005h', 1005),
    (b'\x1b[?1006h\x1b[?1005l', 1006),
    (b'\x1b[?1005h\x1b[?1006l', 1005),
    # Emacs turns these on if xterm-mouse-utf-8 is set, and needs the SGR format
    (b'\x1b[?1000h\x1b[?1003h\x1b[?1005h\x1b[?1006h', 1006),
    (b'\x1b[?1000;1005h\x1b[?1000l', 1005),
    (b'\x1b[?1005h\x1bc', 0),
    (b'\x1b[?1005h\x1b[!p', 0),
    (b'\x1b[?1015h', 1015),
    (b'\x1b[?1015h\x1b[?1015l', 0),
    # prompt_toolkit turns these on, and needs the SGR format
    (b'\x1b[?1015;1006h', 1006),
    (b'\x1b[?1006;1015h', 1015),
    (b'\x1b[?1005;1015h', 1015),
    (b'\x1b[?1015;1005h', 1005),
    (b'\x1b[?1006h\x1b[?1015l', 1006),
    (b'\x1b[?1015h\x1b[?1006l', 1015),
    (b'\x1b[?1015h\x1bc', 0),
    (b'\x1b[?1015h\x1b[!p', 0),
    (b'\x1b[?1016h', 1016),
    (b'\x1b[?1016h\x1b[?1016l', 0),
    (b'\x1b[?1006;1016h', 1016),
    (b'\x1b[?1016;1006h', 1006),
    (b'\x1b[?1016h\x1b[?1006l', 1016),
    (b'\x1b[?1006h\x1b[?1016l', 1006),
    (b'\x1b[?1016h\x1bc', 0),
    (b'\x1b[?1016h\x1b[!p', 0),
])
def test_mouse_formats(term, feed, data, mouse_format):
    feed(term, data)
    assert term.vt100_mode_mouse_format == mouse_format
    assert row_text(term) == ''
    assert term.read() == b''


def test_changed_mouse_format_is_logged(caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    term = Terminal(80, 24)
    term.write(b'\x1b[?1005l\x1b[!p\x1bc')
    assert caplog.records == []
    term.write(b'\x1b[?1005h\x1b[?1005h\x1b[?1006l\x1b[?1006h\x1b[!p\x1b[?1005h\x1bc')
    term.write(b'\x1b[?1015h\x1b[?1015l')
    expected = [f'Mouse report format is now {n}' for n in [1005, 1006, 0, 1005, 0, 1015, 0]]
    assert [record.getMessage() for record in caplog.records] == expected


# Mouse reports

SGR = b'\x1b[?1006h'
UTF8 = b'\x1b[?1005h'
URXVT = b'\x1b[?1015h'
PIXELS = b'\x1b[?1016h'


@pytest.fixture
def wide_term():
    return Terminal(300, 300)


@pytest.mark.parametrize('button, code', [
    (constants.MOUSE_LEFT, 0), (constants.MOUSE_MIDDLE, 1), (constants.MOUSE_RIGHT, 2),
    (constants.MOUSE_WHEEL_UP, 64), (constants.MOUSE_WHEEL_DOWN, 65),
])
def test_mouse_press(term, button, code):
    term.write(b'\x1b[?1000h')
    assert term.mouse_report('press', button, 4, 2) == b'\x1b[M' + bytes([32 + code, 37, 35])
    term.write(SGR)
    assert term.mouse_report('press', button, 4, 2) == b'\x1b[<%d;5;3M' % code
    assert term.read() == b''


@pytest.mark.parametrize('button', [0, 1, 2])
def test_mouse_release_and_move(term, button):
    term.write(b'\x1b[?1002h')
    assert term.mouse_report('release', button, 0, 0) == b'\x1b[M#!!'
    assert term.mouse_report('move', button, 0, 0) == b'\x1b[M' + bytes([64 + button, 33, 33])
    term.write(SGR)
    assert term.mouse_report('release', button, 0, 0) == b'\x1b[<%d;1;1m' % button
    assert term.mouse_report('move', button, 0, 0) == b'\x1b[<%d;1;1M' % (32 + button)


@pytest.mark.parametrize('modifiers', [
    constants.MOUSE_SHIFT, constants.MOUSE_ALT, constants.MOUSE_CTRL,
    constants.MOUSE_SHIFT + constants.MOUSE_ALT + constants.MOUSE_CTRL,
])
def test_mouse_modifiers(term, modifiers):
    term.write(b'\x1b[?1002h')
    codes = {'press': 2, 'release': 3, 'move': 34}
    for action, code in codes.items():
        expected = b'\x1b[M' + bytes([32 + code + modifiers, 33, 33])
        assert term.mouse_report(action, 2, 0, 0, modifiers) == expected
    term.write(SGR)
    assert term.mouse_report('release', 2, 0, 0, modifiers) == b'\x1b[<%d;1;1m' % (2 + modifiers)


@pytest.mark.parametrize('mouse_format', [b'', SGR, UTF8, URXVT])
def test_unwanted_mouse_events(term, mouse_format):
    term.write(mouse_format)
    for action in ['press', 'release', 'move']:
        assert term.mouse_report(action, 0, 1, 1) == b''
    term.write(b'\x1b[?1000h')
    assert term.mouse_report('press', 0, 1, 1) != b''
    assert term.mouse_report('release', 0, 1, 1) != b''
    assert term.mouse_report('move', 0, 1, 1) == b''


@pytest.mark.parametrize('mouse_format', [b'', SGR, UTF8, URXVT])
@pytest.mark.parametrize('mode, clicks, drags, moves', [
    (b'', False, False, False),
    (b'\x1b[?1000h', True, False, False),
    (b'\x1b[?1002h', True, True, False),
    (b'\x1b[?1003h', True, True, True),
])
def test_events_of_each_mouse_mode(term, mouse_format, mode, clicks, drags, moves):
    term.write(mouse_format + mode)
    for button in [constants.MOUSE_LEFT, constants.MOUSE_MIDDLE, constants.MOUSE_RIGHT]:
        assert bool(term.mouse_report('press', button, 1, 1)) is clicks
        assert bool(term.mouse_report('release', button, 1, 1)) is clicks
        assert bool(term.mouse_report('move', button, 1, 1)) is drags
    for button in [constants.MOUSE_WHEEL_UP, constants.MOUSE_WHEEL_DOWN]:
        assert bool(term.mouse_report('press', button, 1, 1)) is clicks
    assert bool(term.mouse_report('move', constants.MOUSE_NONE, 1, 1)) is moves


@pytest.mark.parametrize('modifiers', [
    0, constants.MOUSE_SHIFT, constants.MOUSE_ALT, constants.MOUSE_CTRL,
])
def test_move_without_a_button(term, modifiers):
    term.write(b'\x1b[?1003h')
    legacy = b'\x1b[M' + bytes([ord('C') + modifiers]) + b'%#'
    assert term.mouse_report('move', constants.MOUSE_NONE, 4, 2, modifiers) == legacy
    term.write(SGR)
    expected = b'\x1b[<%d;5;3M' % (35 + modifiers)
    assert term.mouse_report('move', constants.MOUSE_NONE, 4, 2, modifiers) == expected


def test_move_without_a_button_is_limited(term, wide_term):
    none = constants.MOUSE_NONE
    for mode in [b'\x1b[?1003h', SGR, UTF8, URXVT]:
        term.write(mode)
        assert term.mouse_report('move', none, -5, -1) == term.mouse_report('move', none, 0, 0)
        assert term.mouse_report('move', none, 80, 500) == term.mouse_report('move', none, 79, 23)
    wide_term.write(b'\x1b[?1003h')
    assert wide_term.mouse_report('move', none, 222, 222) == b'\x1b[MC\xff\xff'
    assert wide_term.mouse_report('move', none, 223, 299) == b'\x1b[MC\xff\xff'
    wide_term.write(SGR)
    assert wide_term.mouse_report('move', none, 223, 299) == b'\x1b[<35;224;300M'


@pytest.mark.parametrize('action', ['press', 'release', 'move'])
def test_mouse_outside_the_screen(term, action):
    for mode in [b'\x1b[?1002h', SGR, UTF8, URXVT]:
        term.write(mode)
        assert term.mouse_report(action, 0, -5, -1) == term.mouse_report(action, 0, 0, 0)
        assert term.mouse_report(action, 0, 80, 500) == term.mouse_report(action, 0, 79, 23)


# Columns and rows are counted from 1 here, as in the report
@pytest.mark.parametrize('col, row, reported', [
    (95, 96, (95, 96)), (96, 95, (96, 95)), (223, 223, (223, 223)),
    (224, 1, None), (1, 224, None), (300, 300, None),
])
def test_legacy_mouse_limit(wide_term, col, row, reported):
    wide_term.write(b'\x1b[?1002h')
    limited = bytes([32 + min(col, 223), 32 + min(row, 223)])
    press = wide_term.mouse_report('press', 0, col - 1, row - 1)
    assert press == (b'\x1b[M ' + limited if reported else b'')
    wheel = wide_term.mouse_report('press', 64, col - 1, row - 1)
    assert wheel == (b'\x1b[M`' + limited if reported else b'')
    assert wide_term.mouse_report('move', 0, col - 1, row - 1) == b'\x1b[M@' + limited
    assert wide_term.mouse_report('release', 0, col - 1, row - 1) == b'\x1b[M#' + limited


def test_sgr_mouse_has_no_limit(wide_term):
    wide_term.write(b'\x1b[?1002h' + SGR)
    assert wide_term.mouse_report('press', 0, 223, 299) == b'\x1b[<0;224;300M'


@pytest.mark.parametrize('action, button, col, row, modifiers, expected', [
    ('press', 0, 4, 2, 0, b'\x1b[M %#'),
    ('press', 0, 94, 0, 0, b'\x1b[M \x7f!'),
    ('press', 0, 95, 0, 0, b'\x1b[M \xc2\x80!'),
    ('press', 0, 223, 299, 0, b'\x1b[M \xc4\x80\xc5\x8c'),
    ('press', 65, 4, 2, 28, b'\x1b[M}%#'),
    ('release', 2, 4, 2, 0, b'\x1b[M#%#'),
    ('release', 2, 4, 2, 28, b'\x1b[M?%#'),
    ('move', 0, 4, 2, 0, b'\x1b[M@%#'),
    ('move', 3, 4, 2, 0, b'\x1b[MC%#'),
])
def test_utf8_mouse_report(wide_term, action, button, col, row, modifiers, expected):
    wide_term.write(b'\x1b[?1003h' + UTF8)
    assert wide_term.mouse_report(action, button, col, row, modifiers) == expected


@pytest.mark.parametrize('action, button, modifiers, expected', [
    ('press', constants.MOUSE_LEFT, 0, b'\x1b[<0;31;41M'),
    ('press', constants.MOUSE_WHEEL_DOWN, 28, b'\x1b[<93;31;41M'),
    ('release', constants.MOUSE_RIGHT, 0, b'\x1b[<2;31;41m'),
    ('move', constants.MOUSE_LEFT, 0, b'\x1b[<32;31;41M'),
    ('move', constants.MOUSE_NONE, 16, b'\x1b[<51;31;41M'),
])
def test_pixel_mouse_report(term, action, button, modifiers, expected):
    term.write(b'\x1b[?1003h' + PIXELS)
    assert term.mouse_report(action, button, 4, 2, modifiers, pixel=(30, 40)) == expected


def test_pixel_mouse_position(term):
    term.write(b'\x1b[?1003h' + PIXELS)
    assert term.mouse_report('press', 0, 0, 0, pixel=(0, 0)) == b'\x1b[<0;1;1M'
    assert term.mouse_report('press', 0, 0, 0, pixel=(-5, -1)) == b'\x1b[<0;1;1M'
    assert term.mouse_report('press', 0, 79, 23, pixel=(5000, 3000)) == b'\x1b[<0;5001;3001M'


def test_pixel_mouse_report_needs_the_pixel(term):
    term.write(b'\x1b[?1003h' + PIXELS)
    for action in ['press', 'release', 'move']:
        assert term.mouse_report(action, 0, 4, 2) == b''


@pytest.mark.parametrize('mouse_format', [b'', SGR, UTF8, URXVT])
def test_other_mouse_formats_ignore_the_pixel(term, mouse_format):
    term.write(b'\x1b[?1003h' + mouse_format)
    for action in ['press', 'release', 'move']:
        report = term.mouse_report(action, 0, 4, 2)
        assert report and term.mouse_report(action, 0, 4, 2, pixel=(30, 40)) == report


@pytest.mark.parametrize('mode, reported', [
    (b'', []), (b'\x1b[?1000h', ['press', 'release']),
    (b'\x1b[?1002h', ['press', 'release', 'move']),
])
def test_events_in_the_pixel_format(term, mode, reported):
    term.write(PIXELS + mode)
    actions = ['press', 'release', 'move']
    assert [a for a in actions if term.mouse_report(a, 0, 1, 1, pixel=(9, 9))] == reported
    assert term.mouse_report('move', constants.MOUSE_NONE, 1, 1, pixel=(9, 9)) == b''


def test_utf8_mouse_limit():
    term = Terminal(2100, 24)
    term.write(b'\x1b[?1003h' + UTF8)
    assert term.mouse_report('press', 0, 2014, 0) == b'\x1b[M \xdf\xbf!'
    assert term.mouse_report('press', 0, 2015, 0) == b''
    assert term.mouse_report('move', 0, 2015, 0) == b'\x1b[M@\xdf\xbf!'
    assert term.mouse_report('release', 0, 2015, 0) == b'\x1b[M#\xdf\xbf!'


@pytest.mark.parametrize('action, button, col, row, modifiers, expected', [
    ('press', 0, 4, 2, 0, b'\x1b[32;5;3M'),
    ('press', 0, 223, 299, 0, b'\x1b[32;224;300M'),
    ('press', 65, 4, 2, 28, b'\x1b[125;5;3M'),
    ('release', 2, 4, 2, 0, b'\x1b[35;5;3M'),
    ('release', 2, 4, 2, 28, b'\x1b[63;5;3M'),
    ('move', 0, 4, 2, 0, b'\x1b[64;5;3M'),
    ('move', 3, 4, 2, 0, b'\x1b[67;5;3M'),
])
def test_urxvt_mouse_report(wide_term, action, button, col, row, modifiers, expected):
    wide_term.write(b'\x1b[?1003h' + URXVT)
    assert wide_term.mouse_report(action, button, col, row, modifiers) == expected


# Bracketed paste

PASTE_ON = b'\x1b[?2004h'


@pytest.fixture(params=[False, True])
def pasted(request):
    """Return the pasted bytes, without the markers, with the mode off and on."""
    def pasted(text, setup=b''):
        term = Terminal(80, 24)
        term.write(setup)
        if not request.param:
            return term.paste(text)
        term.write(PASTE_ON)
        data = term.paste(text)
        assert data.startswith(b'\x1b[200~') and data.endswith(b'\x1b[201~')
        return data[6:-6]
    return pasted


@pytest.mark.parametrize('data, enabled', [
    (b'', False),
    (PASTE_ON, True),
    (b'\x1b[?2004;1h', True),
    (b'\x1b[?1;2004h', True),
    (PASTE_ON + b'\x1b[?2004l', False),
    (PASTE_ON + b'\x1b[?1l', True),
    (PASTE_ON + b'\x1b[!p', False),
    (PASTE_ON + b'\x1bc', False),
])
def test_bracketed_paste_mode(term, feed, data, enabled):
    feed(term, data)
    assert term.vt100_mode_bracketed_paste is enabled
    assert term.paste('a') == (b'\x1b[200~a\x1b[201~' if enabled else b'a')
    assert row_text(term) == ''
    assert term.read() == b''


@pytest.mark.parametrize('text', [
    'a~b \u00e9', '~A~~', '\tone\n\ttwo\r', 'no-break\u00a0space', 'smile \U0001f600',
])
def test_paste_keeps_text(pasted, text):
    assert pasted(text) == text.encode()


def test_paste_removes_control_characters(pasted):
    controls = [chr(c) for c in [*range(0x20), *range(0x7f, 0xa0)] if chr(c) not in '\t\n\r']
    assert len(controls) == 62
    for char in controls:
        assert pasted(f'a{char}b') == b'ab', repr(char)


@pytest.mark.parametrize('char', ['\ud800', '\udbff', '\udc00', '\udfff'])
def test_paste_removes_lone_surrogates(pasted, char):
    assert pasted(f'a{char}b') == b'ab'


@pytest.mark.parametrize('text, expected', [
    ('safe\x1b[201~\nrun', b'safe[201~\nrun'),
    ('safe\x9b201~\nrun', b'safe201~\nrun'),
    ('safe\x03\nrun', b'safe\nrun'),
])
def test_text_cannot_end_the_paste(pasted, text, expected):
    assert pasted(text) == expected


@pytest.mark.parametrize('text, expected', [
    ('a\r\nb\r\n', b'a\nb\n'),
    ('a\nb\rc\n\rd', b'a\nb\rc\n\rd'),
    ('a\r\x00\nb', b'a\nb'),
    ('a\r\r\nb', b'a\r\nb'),
])
def test_paste_line_breaks(pasted, text, expected):
    assert pasted(text) == expected


def test_paste_in_new_line_mode(pasted):
    assert pasted('a\rb', setup=b'\x1b[20h') == b'a\rb'


@pytest.mark.parametrize('setup', [b'', PASTE_ON])
@pytest.mark.parametrize('text', ['', '\x1b', '\x00\x03\x7f\ud800'])
def test_paste_without_visible_text(term, setup, text):
    term.write(setup)
    assert term.paste(text) == b''


def test_changed_bracketed_paste_is_logged(caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    term = Terminal(80, 24)
    term.write(b'\x1b[?2004l\x1b[!p\x1bc')
    assert caplog.records == []
    term.write(PASTE_ON * 2 + b'\x1b[?2004l' * 2 + PASTE_ON + b'\x1b[!p' + PASTE_ON + b'\x1bc')
    states = [record.args[0] for record in caplog.records]
    assert states == ['on', 'off'] * 3


def test_removed_characters_are_logged_without_text(term, caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    term.paste('secret\r\n')
    assert caplog.records == []
    term.paste('secret\x1b\x03')
    assert [record.args for record in caplog.records] == [(2,)]
    assert 'secret' not in caplog.text


# Encoding of the input

ENCODE_INPUT = '''
import sys
from aqterm.vt100 import Terminal

term = Terminal(80, 24)
print(sys.getfilesystemencoding())
print(ascii(term.pipe('\\u20ac \\u00e9')))
print(ascii(term.paste('\\u20ac \\u00e9')))
'''


def test_input_is_utf8_in_any_locale():
    # Python chooses the encoding of the locale when it starts, so this needs a new process
    env = {**os.environ, 'LC_ALL': 'C', 'PYTHONUTF8': '0', 'PYTHONCOERCECLOCALE': '0'}
    result = subprocess.run([sys.executable, '-c', ENCODE_INPUT], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    encoding, typed, pasted = result.stdout.splitlines()
    assert encoding != 'utf-8'
    assert typed == pasted == repr('\u20ac \u00e9'.encode())


@pytest.mark.parametrize('char', ['\ud800', '\udbff', '\udc00', '\udfff'])
def test_lone_surrogates_are_not_sent(term, char):
    assert term.pipe(f'a{char}\U0001f600b') == 'a\U0001f600b'.encode()
    assert term.pipe(char) == b''


def test_dropped_surrogates_are_logged_without_text(term, caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    term.pipe('secret \U0001f600')
    assert caplog.records == []
    term.pipe('secret\ud83d\ude00')
    assert [record.args for record in caplog.records] == [(2,)]
    assert 'secret' not in caplog.text


# Special keys with modifiers

SHIFT, ALT, CTRL = constants.KEY_SHIFT, constants.KEY_ALT, constants.KEY_CTRL

# The numbers of xterm for the modifiers
MODIFIER_NUMBERS = [
    (SHIFT, b'2'), (ALT, b'3'), (SHIFT | ALT, b'4'), (CTRL, b'5'), (SHIFT | CTRL, b'6'),
    (ALT | CTRL, b'7'), (SHIFT | ALT | CTRL, b'8'),
]

# "m" stands for the number of the modifiers
MODIFIED_KEYS = {
    'A': b'\x1b[1;mA', 'B': b'\x1b[1;mB', 'C': b'\x1b[1;mC', 'D': b'\x1b[1;mD',
    'H': b'\x1b[1;mH', 'F': b'\x1b[1;mF',
    '1': b'\x1b[5;m~', '2': b'\x1b[6;m~', '3': b'\x1b[2;m~', '4': b'\x1b[3;m~',
    'a': b'\x1b[1;mP', 'b': b'\x1b[1;mQ', 'c': b'\x1b[1;mR', 'd': b'\x1b[1;mS',
    'e': b'\x1b[15;m~', 'f': b'\x1b[17;m~', 'g': b'\x1b[18;m~', 'h': b'\x1b[19;m~',
    'i': b'\x1b[20;m~', 'j': b'\x1b[21;m~', 'k': b'\x1b[23;m~', 'l': b'\x1b[24;m~',
}

cursor_key_modes = pytest.mark.parametrize('mode', [b'\x1b[?1l', b'\x1b[?1h'])


def test_all_special_keys_are_tested(term):
    assert MODIFIED_KEYS.keys() | {'Z', '~'} == term.vt100_keyfilter_ansikeys.keys()
    assert MODIFIED_KEYS.keys() | {'Z', '~'} == term.vt100_keyfilter_appkeys.keys()


@cursor_key_modes
@pytest.mark.parametrize('modifiers, number', MODIFIER_NUMBERS)
def test_special_keys_with_modifiers(term, mode, modifiers, number):
    term.write(mode)
    sent = {code: term.special_key(code, modifiers) for code in MODIFIED_KEYS}
    assert sent == {code: keys.replace(b'm', number) for code, keys in MODIFIED_KEYS.items()}


@cursor_key_modes
@pytest.mark.parametrize('code', [*MODIFIED_KEYS, 'Z'])
def test_special_keys_without_modifiers(term, mode, code):
    term.write(mode)
    assert term.special_key(code) == term.pipe('~' + code) != b''


@cursor_key_modes
@pytest.mark.parametrize('modifiers', range(8))
def test_backtab_ignores_modifiers(term, mode, modifiers):
    term.write(mode)
    assert term.special_key('Z', modifiers) == b'\x1b[Z'


@pytest.mark.parametrize('modifiers', [0, CTRL])
@pytest.mark.parametrize('code', ['~', '?', '', 'AB'])
def test_unknown_special_keys_are_ignored(term, caplog, code, modifiers):
    caplog.set_level('DEBUG')
    assert term.special_key(code, modifiers) == b''
    # The message must not contain the code
    assert [record.args for record in caplog.records] == [()]
    assert 'unknown special key' in caplog.text


@pytest.mark.parametrize('modifiers', [0, SHIFT])
def test_special_keys_do_not_break_an_unfinished_key_code(term, modifiers):
    assert term.pipe('~') == b''
    term.special_key('B', modifiers)
    assert term.pipe('A') == b'\x1b[A'


def test_known_special_keys_are_not_logged(term, caplog):
    caplog.set_level('DEBUG')
    term.special_key('A')
    term.special_key('A', CTRL)
    assert caplog.records == []


# Alternate scroll mode

SCROLL_OFF = b'\x1b[?1007l'
ALTERNATE_SCREENS = [b'\x1b[?1049h', b'\x1b[?47h']


@pytest.mark.parametrize('data, enabled', [
    (b'', True),
    (SCROLL_OFF, False),
    (b'\x1b[?1007;1l', False),
    (b'\x1b[?1;1007l', False),
    (SCROLL_OFF + b'\x1b[?1007h', True),
    (SCROLL_OFF + b'\x1b[?1;1007h', True),
    (SCROLL_OFF + b'\x1b[?1h', False),
    (SCROLL_OFF + b'\x1b[!p', True),
    (SCROLL_OFF + b'\x1bc', True),
])
def test_alternate_scroll_mode(term, feed, data, enabled):
    feed(term, data)
    assert term.vt100_mode_alternate_scroll is enabled
    term.write(b'\x1b[?1l\x1b[?1049h')
    assert term.scroll_keys(1) == (b'\x1b[B' if enabled else b'')
    assert row_text(term) == ''
    assert term.read() == b''


@pytest.mark.parametrize('screen', ALTERNATE_SCREENS)
@pytest.mark.parametrize('cursor_keys, prefix', [(b'', b'\x1b['), (b'\x1b[?1h', b'\x1bO')])
def test_scroll_keys(term, screen, cursor_keys, prefix):
    term.write(screen + cursor_keys)
    assert term.scroll_keys(-2) == (prefix + b'A') * 2
    assert term.scroll_keys(3) == (prefix + b'B') * 3
    assert term.scroll_keys(0) == b''


@pytest.mark.parametrize('data', [
    b'', b'\x1b[?1049h\x1b[?1049l', b'\x1b[?47h\x1b[?47l', b'\x1b[?1049h\x1bc',
])
def test_no_scroll_keys_on_the_main_screen(term, data):
    term.write(data)
    assert term.scroll_keys(-3) == term.scroll_keys(3) == b''


def test_scroll_keys_do_not_break_an_unfinished_key_code(term):
    term.write(b'\x1b[?1049h')
    assert term.pipe('~') == b''
    assert term.scroll_keys(2) == b'\x1b[B' * 2
    assert term.pipe('A') == b'\x1b[A'


def test_changed_alternate_scroll_is_logged(caplog):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    term = Terminal(80, 24)
    term.write(b'\x1b[?1007h\x1b[!p\x1bc')
    assert caplog.records == []
    term.write(SCROLL_OFF * 2 + b'\x1b[?1007h' * 2 + SCROLL_OFF + b'\x1b[!p' + SCROLL_OFF
               + b'\x1bc')
    states = [record.args[0] for record in caplog.records]
    assert states == ['off', 'on'] * 3
