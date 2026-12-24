import pytest

from aqterm.vt100 import Terminal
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


def row_text(term, y=0):
    start = term.w * y
    chars = term.screen[term.CHARACTERS][start:start + term.w]
    return ''.join(map(chr, chars)).rstrip()


def cell_attr(term, y, x):
    return term.screen[term.ATTRIBUTES][term.w * y + x]


def foreground(attr):
    return (attr & 0x0000ff00) >> 8


def test_init(term):
    assert term.w == 80
    assert term.h == 24
    assert term.cx == 0
    assert term.cy == 0
    assert term.attr == constants.DEFAULTSGR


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
    fg = (term.attr & 0x0000FF00) >> 8
    assert fg == 1


def test_csi_sgr_background(term):
    term.write(b"\x1b[42m")
    bg = term.attr & 0x000000FF
    assert bg == 2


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
