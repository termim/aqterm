#!/usr/bin/env python
# -*- coding: utf-8 -*-

# This code is based on the source of pyqterm from Henning Schroeder (henning.schroeder@gmail.com)
# License: GPL2
# http://www.frexx.de/xterm-256-notes/
# http://www.calmar.ws/vim/256-xterm-24bit-rgb-color-chart.html
# http://vim.wikia.com/wiki/Xterm256_color_names_for_console_Vim
# http://shallowsky.com/blog/2011/Jan/18/

import array
import bisect
import collections
import functools
import itertools
import logging
import re
import sys
import unicodedata
from typing import Optional

from . import constants

logger = logging.getLogger(__name__)

# A screen line: text alternates with (foreground, background, flags) tuples
Line = list[str | tuple[int, int, int]]
# The characters and the attributes of the cells in a row
Row = tuple[array.array, array.array]
# The row and the column of a cell
Position = tuple[int, int]

# No character below this one is wide
FIRST_WIDE_CHARACTER = 0x1100


@functools.lru_cache(maxsize=4096)
def is_wide(char: str) -> bool:
    """Return True if the character takes two columns."""
    return unicodedata.east_asian_width(char) in ('W', 'F')


def text_width(text: str) -> int:
    """Return the number of columns that the text takes."""
    return len(text) if text.isascii() else len(text) + sum(map(is_wide, text))


class _Parser:
    """Decodes the output of a program, and splits it into characters and sequences.

    It knows how sequences are built, but not what they mean. Subclasses define the methods
    that it calls for them: _print(), _execute(), _dispatch_esc(), and _dispatch_csi().
    """

    # Longer sequences are discarded
    MAX_SEQUENCE_LENGTH = 256

    # CSI sequences starting with one of these prefixes have a private meaning. Only
    # the functions listed here support them.
    CSI_PRIVATE_PREFIXES = ('<', '=', '?')
    CSI_PRIVATE_FUNCTIONS = ('h', 'l', 'n', 'c')

    def __init__(self) -> None:
        # UTF-8 decoder. A reset must not touch it: the rest of the chunk is
        # already decoded and may end inside a character.
        self.utf8_units_count = 0
        self.utf8_units_received = 0
        self.utf8_char = 0
        # The last character that was not part of a sequence
        self.vt100_lastchar = 0
        self._vt100_parse_reset()

    # Methods for subclasses
    def _print(self, char: int) -> None:
        """Show a character."""
        raise NotImplementedError

    def _execute(self, char: int) -> None:
        """Handle a control character. These are below 32. ESC never gets here."""
        raise NotImplementedError

    def _dispatch_esc(self, func: str) -> None:
        """Handle an escape sequence, such as "7" or "(0". Ignore unknown ones.

        Some start a longer sequence or a string, such as "[". Call _esc_CSI() for this one,
        or the similar method for the others.
        """
        raise NotImplementedError

    def _dispatch_csi(self, func: str, params: str) -> None:
        """Handle a control sequence, such as "H" or "!p". Ignore unknown ones."""
        raise NotImplementedError

    # Input
    def _feed(self, data: bytes) -> None:
        """Process output of the program. It can end inside a character or a sequence."""
        for c in self._utf8_decode(data):
            char = ord(c)
            if self._vt100_write(char):
                continue
            if char < 32:
                self._execute(char)
            else:
                self._print(char)

    def _utf8_decode(self, d):
        o = ''
        for char in d:
            #char = ord(c)
            if self.utf8_units_count:
                if (char & 0xc0) == 0x80:
                    self.utf8_char = (self.utf8_char << 6) | (char & 0x3f)
                    self.utf8_units_received += 1
                    if self.utf8_units_count == self.utf8_units_received:
                        if self.utf8_char <= sys.maxunicode:
                            o += chr(self.utf8_char)
                        self.utf8_units_count = self.utf8_units_received = 0
                    continue
                # Interrupted sequence: report it, then process this byte normally
                o += '?'
                self.utf8_units_count = self.utf8_units_received = 0
            if (char & 0x80) == 0x00:
                o += chr(char)
            elif (char & 0xe0) == 0xc0:
                self.utf8_units_count = 1
                self.utf8_char = char & 0x1f
            elif (char & 0xf0) == 0xe0:
                self.utf8_units_count = 2
                self.utf8_char = char & 0x0f
            elif (char & 0xf8) == 0xf0:
                self.utf8_units_count = 3
                self.utf8_char = char & 0x07
            else:
                o += '?'
        return o

    def _vt100_write(self, char):
        if char < 32:
            if char == 27:
                self._vt100_parse_reset('esc')
                return True
        elif (char & 0xffe0) == 0x0080:
            self._vt100_parse_reset('esc')
            self.vt100_parse_func = chr(char - 0x40)
            self._vt100_parse_process()
            return True

        if self.vt100_parse_state:
            if self.vt100_parse_state == 'str':
                if char >= 32:
                    return True
                self._vt100_parse_reset()
            else:
                if char < 32:
                    if char == 24 or char == 26:
                        self._vt100_parse_reset()
                        return True
                else:
                    self.vt100_parse_len += 1
                    if self.vt100_parse_len > self.MAX_SEQUENCE_LENGTH:
                        # Discard the rest, through the final byte
                        if self.vt100_parse_len == self.MAX_SEQUENCE_LENGTH + 1:
                            logger.debug("Ignored a sequence over %d characters",
                                         self.MAX_SEQUENCE_LENGTH)
                        if char >= (0x40 if self.vt100_parse_state == 'csi' else 0x30):
                            self._vt100_parse_reset()
                        return True
                    else:
                        char_msb = char & 0xf0
                        if char_msb == 0x20 or (char == 0x3e and self.vt100_parse_state == 'csi'):
                            # Intermediate bytes (added to function)
                            self.vt100_parse_func += chr(char)
                        elif char_msb == 0x30 and self.vt100_parse_state == 'csi':
                            # Parameter byte
                            self.vt100_parse_param += chr(char)
                        else:
                            # Function byte
                            self.vt100_parse_func += chr(char)
                            self._vt100_parse_process()
                        return True
        self.vt100_lastchar = char
        return False

    def _vt100_parse_process(self):
        if self.vt100_parse_state == 'esc':
            # ESC mode
            self._dispatch_esc(self.vt100_parse_func)
            if self.vt100_parse_state == 'esc':
                self._vt100_parse_reset()
        else:
            # CSI mode
            f = self.vt100_parse_func
            p = self.vt100_parse_param
            if p.startswith(self.CSI_PRIVATE_PREFIXES) and f not in self.CSI_PRIVATE_FUNCTIONS:
                logger.debug("Ignored private sequence: CSI %s", f)
            else:
                self._dispatch_csi(f, p)
            if self.vt100_parse_state == 'csi':
                self._vt100_parse_reset()

    def _vt100_parse_reset(self, vt100_parse_state = ""):
        self.vt100_parse_state = vt100_parse_state
        self.vt100_parse_len = 0
        self.vt100_parse_func = ""
        self.vt100_parse_param = ""

    def _vt100_parse_params(self, p, d, to_int = True):
        # Process parameters (params p with defaults d)
        # Add prefix to all parameters
        prefix = ''
        if len(p) > 0:
            if p[0] >= '<' and p[0] <= '?':
                prefix = p[0]
                p = p[1:]
            p = p.split(';')
        else:
            p = ''
        # Process parameters
        n = max(len(p), len(d))
        o = []
        for i in range(n):
            value = 0
            value_def = False
            if i < len(p):
                value = prefix + p[i]
                value_def = True
                if to_int:
                    try:
                        value = int(value)
                    except ValueError:
                        value = 0
                        value_def = False
            if (not value_def) and i < len(d):
                value = d[i]
            o.append(value)
        return o

    # Sequences that only change the state of the parser
    def _esc_CSI(self):
        # CSI start sequence
        self._vt100_parse_reset('csi')

    def _esc_DCS(self):
        # Device control string
        self._vt100_parse_reset('str')

    def _esc_SOS(self):
        # Start of string
        self._vt100_parse_reset('str')

    def _esc_OSC(self):
        # Operating system command
        self._vt100_parse_reset('str')

    def _esc_PM(self):
        # Privacy message
        self._vt100_parse_reset('str')

    def _esc_APC(self):
        # Application program command
        self._vt100_parse_reset('str')


class _Screen(_Parser):
    """The state of the terminal, such as its cells, cursor, modes, and scrollback.

    It also has the handlers of the control sequences that change this state. Terminal adds
    the public methods. Nothing in this class may call them.
    """

    CHARACTERS = 0
    ATTRIBUTES = 1

    # The kinds of extended colors, and how many numbers follow: a palette color, or red,
    # green, and blue
    COLOR_SIZES = {5: 1, 2: 3}

    # Each cell of the character array is one UTF-32 code unit
    CELL_ENCODING = 'utf-32-le' if sys.byteorder == 'little' else 'utf-32-be'

    # The second cell of a wide character. Programs cannot write this character.
    WIDE_TAIL = 0

    def __init__(self, w, h, history_lines=1000, keep_text_on_resize=True):
        super().__init__()
        self.w = w
        self.h = h
        # If this is off, set_size() clears the screens. It can be changed at any time.
        self.keep_text_on_resize = keep_text_on_resize
        self.vt100_charset_graph = [
            0x25ca, 0x2026, 0x2022, 0x3f,
            0xb6, 0x3f, 0xb0, 0xb1,
            0x3f, 0x3f, 0x2b, 0x2b,
            0x2b, 0x2b, 0x2b, 0xaf,
            0x2014, 0x2014, 0x2014, 0x5f,
            0x2b, 0x2b, 0x2b, 0x2b,
            0x7c, 0x2264, 0x2265, 0xb6,
            0x2260, 0xa3, 0xb7, 0x7f
        ]
        self.vt100_esc = {
            '#8':       self._esc_DECALN,
            '(A':       self._esc_G0_0,
            '(B':       self._esc_G0_1,
            '(0':       self._esc_G0_2,
            '(1':       self._esc_G0_3,
            '(2':       self._esc_G0_4,
            ')A':       self._esc_G1_0,
            ')B':       self._esc_G1_1,
            ')0':       self._esc_G1_2,
            ')1':       self._esc_G1_3,
            ')2':       self._esc_G1_4,
            '7':        self._esc_DECSC,
            '8':        self._esc_DECRC,
            '=':        self._esc_DECKPAM,
            '>':        self._esc_DECKPNM,
            'D':        self._esc_IND,
            'E':        self._esc_NEL,
            'H':        self._esc_HTS,
            'M':        self._esc_RI,
            'N':        self._esc_SS2,
            'O':        self._esc_SS3,
            'P':        self._esc_DCS,
            'X':        self._esc_SOS,
            'Z':        self._esc_DECID,
            '[':        self._esc_CSI,
            '\\':       self._esc_ST,
            ']':        self._esc_OSC,
            '^':        self._esc_PM,
            '_':        self._esc_APC,
            'c':        self._reset_hard,
        }
        self.vt100_csi = {
            '@':        self._csi_ICH,
            'A':        self._csi_CUU,
            'B':        self._csi_CUD,
            'C':        self._csi_CUF,
            'D':        self._csi_CUB,
            'E':        self._csi_CNL,
            'F':        self._csi_CPL,
            'G':        self._csi_CHA,
            'H':        self._csi_CUP,
            'I':        self._csi_CHT,
            'J':        self._csi_ED,
            'K':        self._csi_EL,
            'L':        self._csi_IL,
            'M':        self._csi_DL,
            'P':        self._csi_DCH,
            'S':        self._csi_SU,
            'T':        self._csi_SD,
            'W':        self._csi_CTC,
            'X':        self._csi_ECH,
            'Z':        self._csi_CBT,
            '`':        self._csi_HPA,
            'a':        self._csi_HPR,
            'b':        self._csi_REP,
            'c':        self._csi_DA,
            'd':        self._csi_VPA,
            'e':        self._csi_VPR,
            'f':        self._csi_HVP,
            'g':        self._csi_TBC,
            'h':        self._csi_SM,
            'l':        self._csi_RM,
            'm':        self._csi_SGR,
            'n':        self._csi_DSR,
            'r':        self._csi_DECSTBM,
            's':        self._csi_SCP,
            'u':        self._csi_RCP,
            'x':        self._csi_DECREQTPARM,
            '!p':       self._csi_DECSTR,
        }
        self.vt100_keyfilter_ansikeys = {
            '~':'~',
            'A':'\x1b[A',
            'B':'\x1b[B',
            'C':'\x1b[C',
            'D':'\x1b[D',
            'F':'\x1b[F',
            'H':'\x1b[H',
            'Z':'\x1b[Z',
            '1':'\x1b[5~',
            '2':'\x1b[6~',
            '3':'\x1b[2~',
            '4':'\x1b[3~',
            'a':'\x1bOP',
            'b':'\x1bOQ',
            'c':'\x1bOR',
            'd':'\x1bOS',
            'e':'\x1b[15~',
            'f':'\x1b[17~',
            'g':'\x1b[18~',
            'h':'\x1b[19~',
            'i':'\x1b[20~',
            'j':'\x1b[21~',
            'k':'\x1b[23~',
            'l':'\x1b[24~',
        }
        self.vt100_keyfilter_appkeys = {
            '~':'~',
            'A':'\x1bOA',
            'B':'\x1bOB',
            'C':'\x1bOC',
            'D':'\x1bOD',
            'F':'\x1bOF',
            'H':'\x1bOH',
            'Z':'\x1b[Z',
            '1':'\x1b[5~',
            '2':'\x1b[6~',
            '3':'\x1b[2~',
            '4':'\x1b[3~',
            'a':'\x1bOP',
            'b':'\x1bOQ',
            'c':'\x1bOR',
            'd':'\x1bOS',
            'e':'\x1b[15~',
            'f':'\x1b[17~',
            'g':'\x1b[18~',
            'h':'\x1b[19~',
            'i':'\x1b[20~',
            'j':'\x1b[21~',
            'k':'\x1b[23~',
            'l':'\x1b[24~',
        }
        # Replies for the host. A reset must not discard replies that are waiting.
        self.vt100_out = ""
        # Rows that left the top of the main screen, as returned by _peek(). A reset must
        # not discard them.
        self._history = collections.deque(maxlen=history_lines)
        # Number of these rows that take_history() has not returned yet
        self._history_new = 0
        # Mouse events that the program wants: 0 for none, 1000 for buttons, 1002 for buttons
        # and drags, or 1003 for buttons and all movement. A reset compares this with the
        # new mode.
        self.vt100_mode_mouse = 0
        # Number of changes of this mode, so that the widget notices each new program
        self.mouse_mode_changes = 0
        # Format of the mouse reports: 0 for legacy, 1005 for UTF-8, 1006 for SGR, 1015 for
        # urxvt, or 1016 for SGR in pixels. A reset compares this too.
        self.vt100_mode_mouse_format = 0
        # Whether the program wants markers around pasted text. A reset compares this too.
        self.vt100_mode_bracketed_paste = False
        # Whether the wheel sends arrow keys on the alternate screen. A reset turns this on,
        # and compares it too.
        self.vt100_mode_alternate_scroll = True
        # Whether the alternate screen is shown. A hard reset logs if this changes.
        self.vt100_mode_alt_screen = False
        self._reset_hard()

    # Reset functions
    def _reset_hard(self):
        # constants.py describes the bits
        self.attr = constants.DEFAULTSGR
        # Key filter
        self.vt100_keyfilter_escape = False
        # Last char
        self.vt100_lastchar = 0
        # A sequence that caused this reset ends here
        self._vt100_parse_reset()
        if self.vt100_mode_alt_screen:
            logger.debug("Switched to the main screen")
        # A soft reset keeps the current screen, so it must not change this mode
        self.vt100_mode_alt_screen = False
        # Invoke other resets
        self._reset_screen()
        self._reset_soft()

    def _reset_soft(self):
        self.attr = constants.DEFAULTSGR
        # Scroll parameters
        self.scroll_area_y0 = 0
        self.scroll_area_y1 = self.h
        self._scrolled_down = self._scrolled_up = 0
        # Character sets
        self.vt100_charset_is_single_shift = False
        self.vt100_charset_is_graphical = False
        self.vt100_charset_g_sel = 0
        self.vt100_charset_g = [0, 0]
        # Modes
        self.vt100_mode_insert = False
        self.vt100_mode_lfnewline = False
        self.vt100_mode_cursorkey = False
        self.vt100_mode_column_switch = False
        self.vt100_mode_inverse = False
        self.vt100_mode_origin = False
        self.vt100_mode_autowrap = True
        self.vt100_mode_cursor = True
        self.vt100_mode_backspace = False
        self._set_mouse_tracking(0)
        self._set_mouse_format(0)
        self._set_bracketed_paste(False)
        self._set_alternate_scroll(True)
        # Init SCP state
        self.vt100_saved_cx = 0
        self.vt100_saved_cy = 0
        # Init DECSC state
        self._esc_DECSC()
        self.vt100_saved2 = self.vt100_saved
        self._esc_DECSC()
        # A resize only moves positions that a program has saved
        self.vt100_saved['by_program'] = self.vt100_saved2['by_program'] = False
        # The screen on which SCP saved the position (True: alternate), or None
        self._scp_alt_screen = None

    def _reset_screen(self):
        # Screens. Unlike _clear(), do not use the current color: it may belong to a program
        # on the alternate screen, and would stay on the main screen after its end.
        self.screen = (array.array('i', [ 0x20 ] * self.w * self.h),
                    array.array('q', [ constants.DEFAULTSGR ] * self.w * self.h))
        self.screen2 = (array.array('i', [ 0x20 ] * self.w * self.h),
                    array.array('q', [ constants.DEFAULTSGR ] * self.w * self.h))
        self._unmark_history()
        # Cursor position
        self.cx = 0
        self.cy = 0
        # The cursor position on the main screen when a program left it
        self._main_cursor = (0, 0)
        self._reset_layout()

    def _reset_layout(self):
        """Reset everything that depends on the size, except for the screens."""
        # Scroll parameters
        self.scroll_area_y0 = 0
        self.scroll_area_y1 = self.h
        # Tab stops
        self.tab_stops = list(range(0, self.w, 8))

    @staticmethod
    def _is_wide(char: int) -> bool:
        # Most characters need no lookup
        return char >= FIRST_WIDE_CHARACTER and is_wide(chr(char))

    # Low-level terminal functions
    def _peek(self, y0, x0, y1, x1):
        return self.screen[self.CHARACTERS][self.w * y0 + x0:self.w * (y1 - 1) + x1], self.screen[self.ATTRIBUTES][self.w * y0 + x0:self.w * (y1 - 1) + x1]

    def _poke(self, y, x, c, a):
        """Change cells. A wide character that loses one of its two cells becomes blank."""
        if not c:
            return
        chars = self.screen[self.CHARACTERS]
        start = self.w * y + x
        end = start + len(c)
        # Around the changed cells. A row never starts with a second cell.
        if chars[start] == self.WIDE_TAIL:
            chars[start - 1] = 0x20
        if end < len(chars) and chars[end] == self.WIDE_TAIL:
            chars[end] = 0x20
        chars[start:end] = c
        self.screen[self.ATTRIBUTES][start:end] = a
        # The new cells can start or end with half of a character
        if c[0] == self.WIDE_TAIL:
            chars[start] = 0x20
        if self._is_wide(c[-1]):
            chars[end - 1] = 0x20

    def _fill(self, y0, x0, y1, x1, char, attr):
        n = self.w * (y1 - y0 - 1) + (x1 - x0)
        self._poke(y0, x0,
            array.array('i', [ char ] * n),
            array.array('q', [ attr ] * n))

    def _clear(self, y0, x0, y1, x1, attr=None):
        """Clear cells with the current background color, unless attr is given.

        All other current attributes are ignored, including inverse.
        """
        if attr is None:
            attr = constants.SGR39 | self.attr & constants.BACKGROUND
        self._fill(y0, x0, y1, x1, 0x20, attr)

    def _erase(self, y0, x0, y1, x1):
        """Clear cells for a program.

        A line no longer continues on a row that lost its first cell.
        """
        self._clear(y0, x0, y1, x1)
        if x0 == 0:
            self._unmark_row(y0 - 1)
        if y1 - y0 > 1:
            self._unmark_row(y0)

    # Marks of rows that continue on the next row
    @staticmethod
    def _remove_marks(attrs):
        # The mark is the highest bit, so a marked cell has the highest value
        while (attr := max(attrs, default=0)) >= constants.WRAPPED:
            attrs[attrs.index(attr)] = attr ^ constants.WRAPPED

    def _end_line(self, attrs):
        """The row no longer continues on the next row. Its last cell is still text."""
        if attrs[-1] >= constants.WRAPPED:
            attrs[-1] |= constants.TEXT_END
        self._remove_marks(attrs)

    def _unmark_history(self):
        """The first row of the main screen no longer continues the scrollback."""
        if self._history:
            self._end_line(self._history[-1][self.ATTRIBUTES])

    def _unmark_row(self, y):
        """Row y no longer continues on the next row. Row -1 is the last scrollback row."""
        if y >= 0:
            start = self.w * y
            attrs = self.screen[self.ATTRIBUTES][start:start + self.w]
            self._end_line(attrs)
            self.screen[self.ATTRIBUTES][start:start + self.w] = attrs
        elif not self.vt100_mode_alt_screen:
            self._unmark_history()

    # Resizing functions
    def _fitting_cells(self, chars: array.array, w: int) -> int:
        """Return how many of the cells fit into w columns without splitting a character."""
        if len(chars) <= w:
            return len(chars)
        return w - 1 if chars[w] == self.WIDE_TAIL else w

    def _row_fill(self, row: Row) -> int:
        """Return the attribute that new cells at the end of the row get.

        A background color that reaches the right edge fills the row in any width.
        """
        chars, attrs = row
        # The last cell has no other attributes, and no mark that it belongs to the text
        if chars[-1] == 0x20 and attrs[-1] & ~constants.BACKGROUND == constants.SGR39:
            return attrs[-1]
        return constants.DEFAULTSGR

    def _text_length(self, row: Row) -> int:
        """Return the number of cells without the blank cells that fill the row."""
        chars, attrs = row
        text = chars.tobytes().decode(self.CELL_ENCODING, 'surrogatepass')
        n = len(text.rstrip(' '))
        # Usually, all blank cells at the end have the same colors
        blank = attrs[n:]
        fill = self._row_fill(row)
        if blank.count(fill) == len(blank):
            return n
        return max(x for x, attr in enumerate(attrs) if attr != fill) + 1

    def _is_marked(self, row: Row) -> bool:
        return max(row[self.ATTRIBUTES]) >= constants.WRAPPED

    def _fit_row(self, row: Row, w: int, fill: int, continues: bool = False) -> Row:
        """Return a copy with w cells, cut or filled up with blank cells."""
        n = self._fitting_cells(row[self.CHARACTERS], w)
        chars, attrs = (cells[:n] for cells in row)
        if n:
            attrs[-1] &= ~constants.TEXT_END
        if continues and not self._is_marked((chars, attrs)):
            attrs[-1] |= constants.WRAPPED
        chars.extend([0x20] * (w - n))
        attrs.extend([fill] * (w - n))
        if self._row_fill((chars, attrs)) not in (fill, constants.DEFAULTSGR):
            # The color of the text ends at the edge only in this width
            attrs[-1] |= constants.TEXT_END
        return chars, attrs

    def _rewrap_line(self, rows: list[Row], w: int) -> tuple[list[Row], list[int], list[int]]:
        """Wrap the rows of one line at another width.

        Also return where the text of each old and each new row starts in the line. The
        first list has one more item, the length of the line.
        """
        chars, attrs = array.array('i'), array.array('q')
        old_starts = [0]
        for row in rows:
            n = self._text_length(row)
            chars += row[self.CHARACTERS][:n]
            attrs += row[self.ATTRIBUTES][:n]
            old_starts.append(len(chars))
        self._remove_marks(attrs)
        fill = self._row_fill(rows[-1])
        new_rows: list[Row] = []
        new_starts: list[int] = []
        start = 0
        while start < len(chars) or not new_rows:
            end = start + self._fitting_cells(chars[start:start + w + 1], w)
            new_rows.append(self._fit_row((chars[start:end], attrs[start:end]), w, fill,
                                          continues=end < len(chars)))
            new_starts.append(start)
            start = end
        return new_rows, old_starts, new_starts

    def _rewrap(self, rows: list[Row], w: int, cursor_row: int,
                positions: list[Position]) -> tuple[list[Row], list[Position]]:
        """Wrap all lines at another width, and move the positions with their text.

        The shell redraws the line with the cursor itself and expects the same number of
        rows, so these rows are only cut or filled up.
        """
        new_rows: list[Row] = []
        moved = {}
        first = 0
        while first < len(rows):
            last = first
            while last < len(rows) - 1 and self._is_marked(rows[last]):
                last += 1
            line = rows[first:last + 1]
            inside = [(y, x) for y, x in positions if first <= y <= last]
            if first <= cursor_row <= last:
                for y, x in inside:
                    moved[y, x] = (len(new_rows) + y - first, x if x <= w else w - 1)
                new_rows += [self._fit_row(row, w, self._row_fill(row), self._is_marked(row))
                             for row in line]
            else:
                wrapped, old_starts, new_starts = self._rewrap_line(line, w)
                for y, x in inside:
                    # Do not go past the text of the row
                    offset = min(old_starts[y - first] + x, old_starts[y - first + 1])
                    row = bisect.bisect_right(new_starts, offset) - 1
                    moved[y, x] = (len(new_rows) + row, offset - new_starts[row])
                new_rows += wrapped
            first = last + 1
        # The other positions are in the blank rows below the text
        below = len(new_rows) - len(rows)
        return new_rows, [moved.get((y, x), (y + below, x)) for y, x in positions]

    def _screen_rows(self, screen: Row) -> list[Row]:
        return [(screen[self.CHARACTERS][start:start + self.w],
                 screen[self.ATTRIBUTES][start:start + self.w])
                for start in range(0, self.w * self.h, self.w)]

    def _create_screen(self, rows: list[Row], w: int, h: int,
                       fill: int = constants.DEFAULTSGR) -> Row:
        """Return a screen with the first h rows, and blank rows below them."""
        if len(rows) >= h:
            # No row follows the last one
            self._end_line(rows[h - 1][self.ATTRIBUTES])
        chars, attrs = array.array('i'), array.array('q')
        for row in rows[:h]:
            chars += row[self.CHARACTERS]
            attrs += row[self.ATTRIBUTES]
        blank = w * h - len(chars)
        chars.extend([0x20] * blank)
        attrs.extend([fill] * blank)
        return chars, attrs

    def _resize_main_screen(self, screen: Row, w: int, h: int, cursor: Position,
                            saved: list[Position]) -> tuple[Row, Position, list[Position]]:
        """Return the main screen in the new size, its cursor, and its saved positions.

        This also replaces the scrollback.
        """
        top = len(self._history)
        rows = list(self._history) + self._screen_rows(screen)
        cursor_row = top + cursor[0]
        # Remove the blank rows at the bottom. A band in another color above them stays.
        fill = self._row_fill(rows[-1])
        while (len(rows) - 1 > cursor_row and not self._text_length(rows[-1])
               and self._row_fill(rows[-1]) == fill):
            rows.pop()
        was_full = len(rows) == top + self.h
        if was_full:
            # The bottom row has text or the cursor. Its color must not spread.
            fill = constants.DEFAULTSGR
        # A saved position can be above the screen, but not above the scrollback
        positions = [(cursor_row, cursor[1]), (top, 0)]
        positions += [(max(0, top + y), x) for y, x in saved]
        if any(len(row[self.CHARACTERS]) != w for row in rows):
            rows, positions = self._rewrap(rows, w, cursor_row, positions)
        (cursor_row, cursor_col), (top, _), *saved = positions
        # Without free rows below the text, lines come back from the scrollback
        top = max(0, len(rows) - h) if was_full else max(top, len(rows) - h)
        # The cursor must stay visible, even if text below it is lost then
        top = min(top, cursor_row)
        self._history.clear()
        self._history.extend(rows[:top])
        self._history_new = len(self._history)
        return (self._create_screen(rows[top:], w, h, fill), (cursor_row - top, cursor_col),
                [(y - top, x) for y, x in saved])

    def _resize_screens(self, w: int, h: int) -> None:
        alt = self.vt100_mode_alt_screen
        main_screen, alt_screen = (self.screen2, self.screen) if alt else (self.screen, self.screen2)
        # Only positions that a program has saved on the main screen move with the text
        decsc = self.vt100_saved2 if alt else self.vt100_saved
        saved = []
        if decsc['by_program']:
            saved.append((decsc['cy'], decsc['cx']))
        if self._scp_alt_screen is False:
            saved.append((self.vt100_saved_cy, self.vt100_saved_cx))

        cursor = self._main_cursor if alt else (self.cy, self.cx)
        main_screen, cursor, saved = self._resize_main_screen(main_screen, w, h, cursor, saved)
        # Programs redraw the alternate screen
        rows = [self._fit_row(row, w, self._row_fill(row))
                for row in self._screen_rows(alt_screen)]
        alt_screen = self._create_screen(rows, w, h)

        if self._scp_alt_screen is False:
            self.vt100_saved_cy, self.vt100_saved_cx = saved.pop()
        if decsc['by_program']:
            decsc['cy'], decsc['cx'] = saved.pop()
        self.w, self.h = w, h
        self._reset_layout()
        if alt:
            self.screen, self.screen2 = alt_screen, main_screen
            self._main_cursor = cursor
            self._cursor_restore(self.cy, self.cx)
        else:
            self.screen, self.screen2 = main_screen, alt_screen
            self.cy, self.cx = cursor

    # Scrolling functions
    def _scroll_area_up(self, y0, y1, n = 1, attr = None):
        n = min(y1-y0, n)
        self._poke(y0, 0, *self._peek(y0 + n, 0, y1, self.w))
        self._clear(y1-n, 0, y1, self.w, attr)
        self._scrolled_up += n

    def _scroll_up(self, n = 1, wrapping = False):
        """Scroll the region up, and save the lines that leave the top of the main screen.

        Set wrapping if the last row of the region continues on the new row.
        """
        y0, y1 = self.scroll_area_y0, self.scroll_area_y1
        if y0 > 0:
            self._unmark_row(y0 - 1)
        if not wrapping and y1 < self.h:
            # The row may have continued below the region. Do this before saving it. The
            # last row of the screen never has an old mark. Skipping it saves much time.
            self._unmark_row(y1 - 1)
        if y0 == 0 and not self.vt100_mode_alt_screen:
            for y in range(min(n, y1)):
                self._history.append(self._peek(y, 0, y + 1, self.w))
                self._history_new = min(self._history_new + 1, len(self._history))
        # Wrapped text only colors its own cells
        self._scroll_area_up(y0, y1, n, constants.DEFAULTSGR if wrapping else None)

    def _scroll_area_down(self, y0, y1, n = 1):
        n = min(y1-y0, n)
        self._poke(y0 + n, 0, *self._peek(y0, 0, y1-n, self.w))
        self._clear(y0, 0, y0 + n, self.w)
        self._unmark_row(y0 - 1)
        self._unmark_row(y1 - 1)
        self._scrolled_down += n

    def _scroll_area_set(self, y0, y1):
        y0 = max(0, min(self.h-1, y0))
        y1 = max(1, min(self.h, y1))
        if y1 > y0:
            self.scroll_area_y0 = y0
            self.scroll_area_y1 = y1

    def _scroll_line_right(self, y, x, n = 1):
        if x < self.w:
            n = min(self.w-self.cx, n)
            self._poke(y, x + n, *self._peek(y, x, y + 1, self.w - n))
            self._clear(y, x, y + 1, x + n)

    def _scroll_line_left(self, y, x, n = 1):
        if x < self.w:
            n = min(self.w - self.cx, n)
            self._poke(y, x, *self._peek(y, x + n, y + 1, self.w))
            self._clear(y, self.w - n, y + 1, self.w)

    # Cursor functions
    def _cursor_up(self, n = 1):
        # The top margin only stops a cursor that starts at or below it
        top = self.scroll_area_y0 if self.cy >= self.scroll_area_y0 else 0
        self.cy = max(top, self.cy - n)

    def _cursor_down(self, n = 1):
        # The bottom margin only stops a cursor that starts at or above it
        bottom = self.scroll_area_y1 if self.cy < self.scroll_area_y1 else self.h
        self.cy = min(bottom - 1, self.cy + n)

    def _cursor_left(self, n = 1):
        self.cx = max(0, self.cx - n)

    def _cursor_right(self, n = 1):
        self.cx = min(self.w - 1, self.cx + n)

    def _cursor_set_x(self, x):
        self.cx = max(0, min(self.w - 1, x))

    def _cursor_set_y(self, y):
        self.cy = max(0, min(self.h - 1, y))

    def _cursor_set(self, y, x):
        self._cursor_set_x(x)
        self._cursor_set_y(y)

    def _cursor_restore(self, y, x):
        # The screen may have been resized since the position was saved. A column equal
        # to the width is valid: the next character wraps.
        self.cx = x if x <= self.w else self.w - 1
        self._cursor_set_y(y)

    # Methods that the parser calls
    def _dispatch_esc(self, func: str) -> None:
        handler = self.vt100_esc.get(func)
        if handler:
            handler()

    def _dispatch_csi(self, func: str, params: str) -> None:
        handler = self.vt100_csi.get(func)
        if handler:
            handler(params)

    # Dumb terminal
    def _ctrl_BS(self):
        if self.cx > 0:
            self._cursor_left()
        else:
            # Wrap back to the end of the previous line
            self._cursor_up()
            self._cursor_set_x(self.w - 1)

    def _ctrl_HT(self, n = 1):
        # Move n tab stops forward, or backward if n is negative
        if n < 0:
            stops = [x for x in self.tab_stops if x < self.cx]
            self._cursor_set_x(stops[n] if -n <= len(stops) else 0)
            return
        if self.cx >= self.w:
            return
        stops = [x for x in self.tab_stops if x > self.cx]
        self._cursor_set_x(stops[n - 1] if n <= len(stops) else self.w - 1)

    def _ctrl_LF(self):
        if self.vt100_mode_lfnewline:
            self._ctrl_CR()
        if self.cy == self.scroll_area_y1 - 1:
            self._scroll_up()
        else:
            self._cursor_down()

    def _ctrl_CR(self):
        self._cursor_set_x(0)

    def _execute(self, char: int) -> None:
        if char == 8:
            self._ctrl_BS()
        elif char == 9:
            self._ctrl_HT()
        elif char >= 10 and char <= 12:
            self._ctrl_LF()
        elif char == 13:
            self._ctrl_CR()
        elif char == 14:
            self._ctrl_SO()
        elif char == 15:
            self._ctrl_SI()

    def _wrap(self):
        """Continue the line on the next row, and mark this row."""
        scrolls = self.cy == self.scroll_area_y1 - 1
        # On the last row below a region, the text continues on the same row
        if scrolls or self.cy < self.h - 1:
            self.screen[self.ATTRIBUTES][self.w * self.cy + self.cx - 1] |= constants.WRAPPED
        self._ctrl_CR()
        if scrolls:
            self._scroll_up(wrapping=True)
        else:
            self._cursor_down()

    def _print(self, char: int) -> None:
        width = 2 if self._is_wide(char) else 1
        # Check right bound
        if self.cx + width > self.w:
            if self.vt100_mode_autowrap:
                # The last cell does not change if a wide character does not fit
                self._wrap()
            else:
                # Overwrite the last cells
                self.cx = self.w - width
        if self.vt100_mode_insert:
            self._scroll_line_right(self.cy, self.cx, width)
        if self.vt100_charset_is_single_shift:
            self.vt100_charset_is_single_shift = False
        elif self.vt100_charset_is_graphical and (char & 0xffe0) == 0x0060:
            # This only replaces narrow characters with narrow ones
            char = self.vt100_charset_graph[char - 0x60]
        cells = [char, self.WIDE_TAIL] if width == 2 else [char]
        self._poke(self.cy, self.cx,
            array.array('i', cells),
            array.array('q', [ self.attr ] * width))
        # After the last column, cx equals the width: the next character wraps
        self.cx += width

    # VT100 CTRL, ESC, CSI handlers
    def _vt100_charset_update(self):
        self.vt100_charset_is_graphical = (
            self.vt100_charset_g[self.vt100_charset_g_sel] == 2)

    def _vt100_charset_set(self, g):
        # Invoke active character set
        self.vt100_charset_g_sel = g
        self._vt100_charset_update()

    def _vt100_charset_select(self, g, charset):
        # Select charset
        self.vt100_charset_g[g] = charset
        self._vt100_charset_update()

    def _vt100_setmode(self, p, state):
        # Set VT100 mode
        p = self._vt100_parse_params(p, [], False)
        for m in p:
            if m == '4':
                # Insertion replacement mode
                self.vt100_mode_insert = state
            elif m == '20':
                # Linefeed/new line mode
                self.vt100_mode_lfnewline = state
            elif m == '?1':
                # Cursor key mode
                self.vt100_mode_cursorkey = state
            elif m == '?3':
                # Column mode
                if self.vt100_mode_column_switch:
                    if state:
                        self.w = 132
                    else:
                        self.w = 80
                    self._reset_screen()
            elif m == '?5':
                # Screen mode
                self.vt100_mode_inverse = state
            elif m == '?6':
                # Region origin mode
                self.vt100_mode_origin = state
                if state:
                    self._cursor_set(self.scroll_area_y0, 0)
                else:
                    self._cursor_set(0, 0)
            elif m == '?7':
                # Autowrap mode
                self.vt100_mode_autowrap = state
            elif m == '?25':
                # Text cursor enable mode
                self.vt100_mode_cursor = state
            elif m == '?40':
                # Column switch control
                self.vt100_mode_column_switch = state
            elif m == '?47':
                # Alternate screen mode
                self._switch_screen(state)
            elif m == '?67':
                # Backspace/delete
                self.vt100_mode_backspace = state
            elif m in ('?1000', '?1002', '?1003'):
                # Mouse tracking. The last mode applies, and resetting any turns it off.
                self._set_mouse_tracking(int(m[1:]) if state else 0)
            elif m in ('?1005', '?1006', '?1015', '?1016'):
                # Format of mouse reports. The last mode applies, and resetting another one
                # changes nothing.
                mode = int(m[1:])
                if state:
                    self._set_mouse_format(mode)
                elif self.vt100_mode_mouse_format == mode:
                    self._set_mouse_format(0)
            elif m == '?1007':
                # Alternate scroll mode: the wheel sends arrow keys on the alternate screen
                self._set_alternate_scroll(state)
            elif m == '?1049':
                # Alternate screen mode that also saves the cursor and clears the screen
                if state:
                    self._enter_alternate_screen()
                else:
                    self._leave_alternate_screen()
            elif m == '?2004':
                # Bracketed paste mode
                self._set_bracketed_paste(state)

    def _switch_screen(self, alternate: bool) -> None:
        """Show the alternate or the main screen. The cursor does not move."""
        if alternate == self.vt100_mode_alt_screen:
            return
        if alternate:
            self._main_cursor = (self.cy, self.cx)
        self.screen, self.screen2 = self.screen2, self.screen
        # Each screen has its own DECSC position
        self.vt100_saved, self.vt100_saved2 = self.vt100_saved2, self.vt100_saved
        self.vt100_mode_alt_screen = alternate
        logger.debug("Switched to the %s screen", "alternate" if alternate else "main")

    def _enter_alternate_screen(self) -> None:
        """Save the cursor like DECSC, and show a blank alternate screen."""
        if self.vt100_mode_alt_screen:
            return
        self._esc_DECSC()
        self._switch_screen(True)
        self._clear(0, 0, self.h, self.w, constants.DEFAULTSGR)

    def _leave_alternate_screen(self) -> None:
        """Clear the alternate screen, show the main screen, and restore the cursor."""
        if not self.vt100_mode_alt_screen:
            return
        # Mode ?47 does not clear the screen, so it would show the old text again
        self._clear(0, 0, self.h, self.w, constants.DEFAULTSGR)
        self._switch_screen(False)
        # Without a position from a program, this resets the colors and modes
        self._esc_DECRC()
        if not self.vt100_saved['by_program']:
            self._cursor_restore(*self._main_cursor)

    def _set_mouse_tracking(self, mode: int) -> None:
        if mode != self.vt100_mode_mouse:
            logger.debug("Mouse tracking mode is now %d", mode)
            self.mouse_mode_changes += 1
        self.vt100_mode_mouse = mode

    def _set_mouse_format(self, mode: int) -> None:
        if mode != self.vt100_mode_mouse_format:
            logger.debug("Mouse report format is now %d", mode)
        self.vt100_mode_mouse_format = mode

    def _set_bracketed_paste(self, state: bool) -> None:
        if state != self.vt100_mode_bracketed_paste:
            logger.debug("Bracketed paste is now %s", "on" if state else "off")
        self.vt100_mode_bracketed_paste = state

    def _set_alternate_scroll(self, state: bool) -> None:
        if state != self.vt100_mode_alternate_scroll:
            logger.debug("Alternate scroll is now %s", "on" if state else "off")
        self.vt100_mode_alternate_scroll = state

    def _ctrl_SO(self):
        # Shift out
        self._vt100_charset_set(1)

    def _ctrl_SI(self):
        # Shift in
        self._vt100_charset_set(0)

    def _esc_DECALN(self):
        # Screen alignment display
        self._fill(0, 0, self.h, self.w, 0x45, constants.DEFAULTSGR)
        self._unmark_row(-1)

    def _esc_G0_0(self):
        self._vt100_charset_select(0, 0)

    def _esc_G0_1(self):
        self._vt100_charset_select(0, 1)

    def _esc_G0_2(self):
        self._vt100_charset_select(0, 2)

    def _esc_G0_3(self):
        self._vt100_charset_select(0, 3)

    def _esc_G0_4(self):
        self._vt100_charset_select(0, 4)

    def _esc_G1_0(self):
        self._vt100_charset_select(1, 0)

    def _esc_G1_1(self):
        self._vt100_charset_select(1, 1)

    def _esc_G1_2(self):
        self._vt100_charset_select(1, 2)

    def _esc_G1_3(self):
        self._vt100_charset_select(1, 3)

    def _esc_G1_4(self):
        self._vt100_charset_select(1, 4)

    def _esc_DECSC(self):
        # Store cursor
        self.vt100_saved = {}
        self.vt100_saved['cx'] = self.cx
        self.vt100_saved['cy'] = self.cy
        self.vt100_saved['attr'] = self.attr
        self.vt100_saved['charset_g_sel'] = self.vt100_charset_g_sel
        self.vt100_saved['charset_g'] = self.vt100_charset_g[:]
        self.vt100_saved['mode_autowrap'] = self.vt100_mode_autowrap
        self.vt100_saved['mode_origin'] = self.vt100_mode_origin
        self.vt100_saved['by_program'] = True

    def _esc_DECRC(self):
        # Retore cursor
        self._cursor_restore(self.vt100_saved['cy'], self.vt100_saved['cx'])
        self.attr = self.vt100_saved['attr']
        self.vt100_charset_g_sel = self.vt100_saved['charset_g_sel']
        self.vt100_charset_g = self.vt100_saved['charset_g'][:]
        self._vt100_charset_update()
        self.vt100_mode_autowrap = self.vt100_saved['mode_autowrap']
        self.vt100_mode_origin = self.vt100_saved['mode_origin']

    def _esc_DECKPAM(self):
        # Application keypad mode
        pass

    def _esc_DECKPNM(self):
        # Numeric keypad mode
        pass

    def _esc_IND(self):
        # Index
        self._ctrl_LF()

    def _esc_NEL(self):
        # Next line
        self._ctrl_CR()
        self._ctrl_LF()

    def _esc_HTS(self):
        # Character tabulation set
        self._csi_CTC('0')

    def _esc_RI(self):
        # Reverse line feed
        if self.cy == self.scroll_area_y0:
            self._scroll_area_down(self.scroll_area_y0, self.scroll_area_y1)
        else:
            self._cursor_up()

    def _esc_SS2(self):
        # Single-shift two
        self.vt100_charset_is_single_shift = True

    def _esc_SS3(self):
        # Single-shift three
        self.vt100_charset_is_single_shift = True

    def _esc_DECID(self):
        # Identify terminal
        self._csi_DA('0')

    def _esc_ST(self):
        # String terminator
        pass

    def _csi_ICH(self, p):
        # Insert character
        p = self._vt100_parse_params(p, [1])
        self._scroll_line_right(self.cy, self.cx, p[0])

    def _csi_CUU(self, p):
        # Cursor up
        p = self._vt100_parse_params(p, [1])
        self._cursor_up(max(1, p[0]))

    def _csi_CUD(self, p):
        # Cursor down
        p = self._vt100_parse_params(p, [1])
        self._cursor_down(max(1, p[0]))

    def _csi_CUF(self, p):
        # Cursor right
        p = self._vt100_parse_params(p, [1])
        self._cursor_right(max(1, p[0]))

    def _csi_CUB(self, p):
        # Cursor left
        p = self._vt100_parse_params(p, [1])
        self._cursor_left(max(1, p[0]))

    def _csi_CNL(self, p):
        # Cursor next line
        self._csi_CUD(p)
        self._ctrl_CR()

    def _csi_CPL(self, p):
        # Cursor preceding line
        self._csi_CUU(p)
        self._ctrl_CR()

    def _csi_CHA(self, p):
        # Cursor character absolute
        p = self._vt100_parse_params(p, [1])
        self._cursor_set_x(p[0] - 1)

    def _csi_CUP(self, p):
        # Set cursor position
        p = self._vt100_parse_params(p, [1, 1])
        if self.vt100_mode_origin:
            self._cursor_set(self.scroll_area_y0 + p[0] - 1, p[1] - 1)
        else:
            self._cursor_set(p[0] - 1, p[1] - 1)

    def _csi_CHT(self, p):
        # Cursor forward tabulation
        p = self._vt100_parse_params(p, [1])
        self._ctrl_HT(max(1, p[0]))

    def _csi_ED(self, p):
        # Erase in display
        p = self._vt100_parse_params(p, ['0'], False)
        if p[0] == '0':
            self._erase(self.cy, self.cx, self.h, self.w)
        elif p[0] == '1':
            self._erase(0, 0, self.cy + 1, min(self.cx + 1, self.w))
        elif p[0] == '2':
            self._erase(0, 0, self.h, self.w)

    def _csi_EL(self, p):
        # Erase in line
        p = self._vt100_parse_params(p, ['0'], False)
        if p[0] == '0':
            self._erase(self.cy, self.cx, self.cy + 1, self.w)
        elif p[0] == '1':
            self._erase(self.cy, 0, self.cy + 1, min(self.cx + 1, self.w))
        elif p[0] == '2':
            self._erase(self.cy, 0, self.cy + 1, self.w)

    def _csi_IL(self, p):
        # Insert line
        p = self._vt100_parse_params(p, [1])
        if (self.cy >= self.scroll_area_y0 and self.cy < self.scroll_area_y1):
            self._scroll_area_down(self.cy, self.scroll_area_y1, max(1, p[0]))

    def _csi_DL(self, p):
        # Delete line
        p = self._vt100_parse_params(p, [1])
        if (self.cy >= self.scroll_area_y0 and self.cy < self.scroll_area_y1):
            self._unmark_row(self.cy - 1)
            self._unmark_row(self.scroll_area_y1 - 1)
            self._scroll_area_up(self.cy, self.scroll_area_y1, max(1, p[0]))

    def _csi_DCH(self, p):
        # Delete characters
        p = self._vt100_parse_params(p, [1])
        self._scroll_line_left(self.cy, self.cx, max(1, p[0]))

    def _csi_SU(self, p):
        # Scroll up
        p = self._vt100_parse_params(p, [1])
        self._scroll_up(max(1, p[0]))

    def _csi_SD(self, p):
        # Scroll down
        p = self._vt100_parse_params(p, [1])
        self._scroll_area_down(self.scroll_area_y0, self.scroll_area_y1, max(1, p[0]))

    def _csi_CTC(self, p):
        # Cursor tabulation control
        p = self._vt100_parse_params(p, ['0'], False)
        # After a full line, cx is one past the last column
        cx = min(self.cx, self.w - 1)
        for m in p:
            if m == '0':
                if cx not in self.tab_stops:
                    self.tab_stops.append(cx)
                    self.tab_stops.sort()
            elif m == '2':
                if cx in self.tab_stops:
                    self.tab_stops.remove(cx)
            elif m == '5':
                self.tab_stops = [0]

    def _csi_ECH(self, p):
        # Erase character
        p = self._vt100_parse_params(p, [1])
        n = min(self.w - self.cx, max(1, p[0]))
        self._erase(self.cy, self.cx, self.cy + 1, self.cx + n)

    def _csi_CBT(self, p):
        # Cursor backward tabulation
        p = self._vt100_parse_params(p, [1])
        self._ctrl_HT(-max(1, p[0]))

    def _csi_HPA(self, p):
        # Character position absolute
        p = self._vt100_parse_params(p, [1])
        self._cursor_set_x(p[0] - 1)


    def _csi_HPR(self, p):
        # Character position forward
        self._csi_CUF(p)

    def _csi_REP(self, p):
        # Repeat
        p = self._vt100_parse_params(p, [1])
        if self.vt100_lastchar < 32:
            return
        n = min(2000, max(1, p[0]))
        while n:
            self._print(self.vt100_lastchar)
            n -= 1
        self.vt100_lastchar = 0

    def _csi_DA(self, p):
        # Device attributes
        p = self._vt100_parse_params(p, ['0'], False)
        if p[0] == '0':
            self.vt100_out += "\x1b[?1;2c"
        elif p[0] == '>0' or p[0] == '>':
            self.vt100_out += "\x1b[>0;184;0c"

    def _csi_VPA(self, p):
        # Line position absolute
        p = self._vt100_parse_params(p, [1])
        self._cursor_set_y(p[0] - 1)

    def _csi_VPR(self, p):
        # Line position forward
        self._csi_CUD(p)

    def _csi_HVP(self, p):
        # Character and line position
        self._csi_CUP(p)

    def _csi_TBC(self, p):
        # Tabulation clear
        p = self._vt100_parse_params(p, ['0'], False)
        if p[0] == '0':
            self._csi_CTC('2')
        elif p[0] == '3':
            self._csi_CTC('5')

    def _csi_SM(self, p):
        # Set mode
        self._vt100_setmode(p, True)

    def _csi_RM(self, p):
        # Reset mode
        self._vt100_setmode(p, False)

    def _set_foreground(self, color, flag=0):
        self.attr = self.attr & ~constants.FOREGROUND | color << constants.FG_SHIFT | flag

    def _set_background(self, color, flag=0):
        self.attr = self.attr & ~constants.BACKGROUND | color | flag

    def _set_extended_color(self, code, kind, numbers):
        """Set the foreground (38) or background (48) if all numbers are valid."""
        if (len(numbers) != self.COLOR_SIZES.get(kind)
                or not all(isinstance(n, int) and n <= 255 for n in numbers)):
            logger.debug("Ignored an incomplete or invalid color: CSI m")
            return
        color = numbers[0]
        if kind == 2:
            color = numbers[0] << 16 | numbers[1] << 8 | numbers[2]
        # The underline color (58) is not supported
        if code == 38:
            self._set_foreground(color, constants.FG_RGB if kind == 2 else 0)
        elif code == 48:
            self._set_background(color, constants.BG_RGB if kind == 2 else 0)

    def _set_color_with_colons(self, p):
        """Handle 38:5:n, 38:2:r:g:b, 38:2:<color space>:r:g:b, and the same for 48."""
        code, *numbers = self._sgr_numbers(p.split(':'))
        # Others, such as "4:3", are not supported
        if code not in (38, 48):
            return
        kind, *numbers = numbers
        if kind == 2 and len(numbers) > 3:
            # The color space, which is usually empty
            del numbers[0]
        self._set_extended_color(code, kind, numbers[:self.COLOR_SIZES.get(kind, 0)])

    @staticmethod
    def _sgr_numbers(p):
        """Convert numbers. An empty one means 0, and anything else stays a string."""
        return [int(m) if m.isdigit() else m or 0 for m in p]

    def _csi_SGR(self, p):
        # Select graphic rendition
        p = self._vt100_parse_params(p, [], False)
        if not p:
            self.attr = constants.DEFAULTSGR
        p = self._sgr_numbers(p)
        while p:
            m = p.pop(0)
            if isinstance(m, str):
                self._set_color_with_colons(m)
            elif m in (38, 48, 58):
                # Extended foreground, background, or underline color: 5;n or 2;r;g;b.
                # Always skip the color numbers, so they do not act as attributes.
                kind = p[0] if p else None
                size = 1 + self.COLOR_SIZES[kind] if kind in self.COLOR_SIZES else 0
                self._set_extended_color(m, kind, p[1:size])
                del p[:size]
            elif m == 0:
                # Reset
                self.attr = constants.DEFAULTSGR
            elif m == 1:
                # Bright
                self.attr |= constants.SGR1
            elif m == 4:
                # Underlined
                self.attr |= constants.SGR4
            elif m == 7:
                # Negative
                self.attr |= constants.SGR7
            elif m == 8:
                # Concealed
                self.attr |= constants.SGR8
            elif m == 24:
                # Not underlined
                self.attr &= ~constants.SGR4
            elif m == 27:
                # Positive
                self.attr &= ~constants.SGR7
            elif m == 28:
                # Revealed
                self.attr &= ~constants.SGR8
            elif m >= 30 and m <= 37:
                # Foreground
                self._set_foreground(m - 30)
            elif m == 39:
                # Default fg color
                self._set_foreground(0, constants.SGR39)
            elif m >= 40 and m <= 47:
                # Background
                self._set_background(m - 40)
            elif m == 49:
                # Default bg color
                self._set_background(0, constants.SGR49)
            elif m >= 90 and m <= 97:
                # Bright foreground, the same as 38;5;8 to 38;5;15
                self._set_foreground(m - 90 + 8)
            elif m >= 100 and m <= 107:
                # Bright background, the same as 48;5;8 to 48;5;15
                self._set_background(m - 100 + 8)

    def _csi_DSR(self, p):
        # Device status report
        p = self._vt100_parse_params(p, ['0'], False)
        # After a full line, cx is one past the last column
        x = min(self.cx + 1, self.w)
        y = self.cy + 1
        if p[0] == '5':
            self.vt100_out += "\x1b[0n"
        elif p[0] == '6':
            self.vt100_out += '\x1b[%d;%dR' % (y, x)
        elif p[0] == '?6':
            self.vt100_out += '\x1b[?%d;%dR' % (y, x)
        elif p[0] == '?15':
            self.vt100_out += '\x1b[?13n'
        elif p[0] == '?25':
            self.vt100_out += '\x1b[?20n'
        elif p[0] == '?26':
            self.vt100_out += '\x1b[?27;1n'
        elif p[0] == '?53':
            self.vt100_out += '\x1b[?53n'

    def _csi_DECSTBM(self, p):
        # Set top and bottom margins
        p = self._vt100_parse_params(p, [1, self.h])
        self._scroll_area_set(p[0] - 1, p[1])
        if self.vt100_mode_origin:
            self._cursor_set(self.scroll_area_y0, 0)
        else:
            self._cursor_set(0, 0)

    def _csi_SCP(self, p):
        # Save cursor position
        self.vt100_saved_cx = self.cx
        self.vt100_saved_cy = self.cy
        self._scp_alt_screen = self.vt100_mode_alt_screen

    def _csi_RCP(self, p):
        # Restore cursor position
        if p:
            return
        self._cursor_restore(self.vt100_saved_cy, self.vt100_saved_cx)

    def _csi_DECREQTPARM(self, p):
        # Request terminal parameters
        p = self._vt100_parse_params(p, ['0'], False)
        if p[0] in ('', '0'):
            self.vt100_out += "\x1b[2;1;1;112;112;1;0x"
        elif p[0] == '1':
            self.vt100_out += "\x1b[3;1;1;112;112;1;0x"

    def _csi_DECSTR(self, p):
        # Soft terminal reset
        self._reset_soft()


class Terminal(_Screen):
    """A terminal without a user interface.

    write() takes the output of the program, and dump() returns the screen. The methods for
    keys, the mouse, and pasted text return the bytes that must be sent to the program.
    """

    # The attributes that dump() returns as flags
    FLAGS_MASK = ~(constants.BG_MASK | constants.FG_MASK | constants.TEXT_END)

    # Limits for the number of columns and rows
    MIN_SIZE = 2
    MAX_SIZE = 1024

    # Legacy mouse reports send 32 plus the column or row as one byte
    LEGACY_MOUSE_LIMIT = 223
    # With mode ?1005, they send it as a UTF-8 character of at most two bytes
    UTF8_MOUSE_LIMIT = 2015

    # Characters that paste() removes: control characters except tab, line feed, and carriage
    # return, because they could end the paste or run commands, and lone surrogates, which
    # cannot be encoded
    PASTE_REMOVED = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]')

    def _utf8_encode(self, d):
        try:
            return d.encode(constants.ENCODING)
        except UnicodeEncodeError:
            # Only lone surrogates, such as half of an emoji, cannot be encoded
            kept = d.encode(constants.ENCODING, 'ignore')
            logger.debug("Dropped %d characters that cannot be encoded",
                         len(d) - len(kept.decode(constants.ENCODING)))
            return kept

    def set_size(self, w: int, h: int) -> bool:
        """Change the size. Return False if the size is not supported.

        With keep_text_on_resize, all lines are wrapped again. After a changed size,
        take_history() then returns all lines again, because their number can be different.
        Replace all older lines with them, or use history().

        Without it, a changed size clears the screens and does not change the scrollback.
        """
        if not (self.MIN_SIZE <= w <= self.MAX_SIZE and self.MIN_SIZE <= h <= self.MAX_SIZE):
            return False
        if (w, h) != (self.w, self.h):
            old_size = (self.w, self.h)
            if self.keep_text_on_resize:
                self._resize_screens(w, h)
            else:
                self.w, self.h = w, h
                self._reset_screen()
            logger.debug("Resized the terminal from %dx%d to %dx%d, %d lines are in the scrollback",
                         *old_size, w, h, len(self._history))
        return True

    def read(self) -> bytes:
        d = self.vt100_out
        self.vt100_out = ""
        return self._utf8_encode(d)

    def write(self, d: bytes) -> bool:
        self._feed(d)
        return True

    def pipe(self, d: str) -> bytes:
        o = ''
        for c in d:
            char = ord(c)
            if self.vt100_keyfilter_escape:
                self.vt100_keyfilter_escape = False
                try:
                    if self.vt100_mode_cursorkey:
                        o += self.vt100_keyfilter_appkeys[c]
                    else:
                        o += self.vt100_keyfilter_ansikeys[c]
                except KeyError:
                    pass
            elif c == '~':
                self.vt100_keyfilter_escape = True
            elif char == 127:
                if self.vt100_mode_backspace:
                    o += chr(8)
                else:
                    o += chr(127)
            else:
                o += c
                if self.vt100_mode_lfnewline and char == 13:
                    o += chr(10)
        return self._utf8_encode(o)

    def special_key(self, code: str, modifiers: int = 0) -> bytes:
        """Return the bytes of a special key that is pressed with modifiers.

        The code is the character that follows "~" in pipe(), such as "A" for the Up key. The
        modifiers are KEY_ constants. Shift+Tab ("Z") is the same with all modifiers.

        The result is empty if the code is unknown. Send it as is: pipe() would change it.
        """
        # Not pipe(), because it may still wait for the rest of a special key code
        keys = (self.vt100_keyfilter_appkeys if self.vt100_mode_cursorkey
                else self.vt100_keyfilter_ansikeys)
        if code == '~' or code not in keys:
            logger.debug("Ignored an unknown special key")
            return b''
        if not modifiers or code == 'Z':
            return self._utf8_encode(keys[code])
        # The sequence is ESC [ or ESC O, sometimes a number, and a final character. With
        # modifiers, it always starts with ESC [, also for application cursor keys.
        sequence = self.vt100_keyfilter_ansikeys[code]
        number = sequence[2:-1] or '1'
        return self._utf8_encode(f'\x1b[{number};{1 + modifiers}{sequence[-1]}')

    def mouse_report(self, action: str, button: int, col: int, row: int,
                     modifiers: int = 0, pixel: Optional[tuple[int, int]] = None) -> bytes:
        """Return the bytes that tell the program about a mouse event.

        The action is 'press', 'release', or 'move'. The button and the modifiers are MOUSE_
        constants. A move is a drag, or a movement without a button if the button is
        MOUSE_NONE. The column and row start at 0, and are limited to the screen.

        The pixel is the x and y position in the text area, starting at 0. Only mode ?1016
        uses it. The engine does not know the size of a cell, so the caller must limit it.

        The result is empty if the program does not want the event, if the format cannot
        express the position of a press, or if mode ?1016 is on and the pixel is missing.
        Send it as is: pipe() would change it.
        """
        if not self.vt100_mode_mouse:
            return b''
        if action == 'move' and not self._wants_mouse_move(button):
            return b''
        x = max(0, min(col, self.w - 1)) + 1
        y = max(0, min(row, self.h - 1)) + 1
        code = button + modifiers + (32 if action == 'move' else 0)
        if self.vt100_mode_mouse_format == 1016:
            if pixel is None:
                return b''
            x, y = max(0, pixel[0]) + 1, max(0, pixel[1]) + 1
        if self.vt100_mode_mouse_format in (1006, 1016):
            return b'\x1b[<%d;%d;%d%c' % (code, x, y, b'm' if action == 'release' else b'M')

        if action == 'release':
            # The other formats do not tell which button was released
            code = 3 + modifiers
        if self.vt100_mode_mouse_format == 1015:
            return b'\x1b[%d;%d;%dM' % (32 + code, x, y)

        utf8 = self.vt100_mode_mouse_format == 1005
        limit = self.UTF8_MOUSE_LIMIT if utf8 else self.LEGACY_MOUSE_LIMIT
        if action == 'press' and max(x, y) > limit:
            return b''
        values = [32 + code, 32 + min(x, limit), 32 + min(y, limit)]
        if utf8:
            return b'\x1b[M' + self._utf8_encode(''.join(map(chr, values)))
        return b'\x1b[M' + bytes(values)

    def _wants_mouse_move(self, button: int) -> bool:
        if self.vt100_mode_mouse == 1002:
            return button != constants.MOUSE_NONE
        return self.vt100_mode_mouse == 1003

    def scroll_keys(self, lines: int) -> bytes:
        """Return the arrow keys that scroll a full-screen program. Negative numbers mean up.

        The result is empty on the main screen, or if the program turned this mode off.
        """
        if not (self.vt100_mode_alt_screen and self.vt100_mode_alternate_scroll):
            return b''
        # Not pipe(), because it may still wait for the rest of a special key code
        keys = (self.vt100_keyfilter_appkeys if self.vt100_mode_cursorkey
                else self.vt100_keyfilter_ansikeys)
        return self._utf8_encode(keys['A' if lines < 0 else 'B'] * abs(lines))

    def paste(self, text: str) -> bytes:
        """Return the bytes that send pasted text to the program.

        Control characters except tab and line breaks are removed, and "\\r\\n" becomes one
        line break. If the program turned on bracketed paste, the text is between markers.

        The result is empty if no text is left. Send it as is: pipe() would change it.
        """
        text, removed = self.PASTE_REMOVED.subn('', text)
        if removed:
            logger.debug("Removed %d characters from the pasted text", removed)
        # Only now, because removing a character can create a new "\r\n"
        data = self._utf8_encode(text.replace('\r\n', '\n'))
        if data and self.vt100_mode_bracketed_paste:
            return b'\x1b[200~' + data + b'\x1b[201~'
        return data

    def _dump_line(self, chars: array.array, attrs: array.array) -> Line:
        # A saved row may be wider or narrower than the screen
        w = len(chars)
        text = chars.tobytes().decode(self.CELL_ENCODING, 'surrogatepass')
        attrs = attrs[:]
        self._remove_marks(attrs)
        attrs[-1] &= ~constants.TEXT_END
        # Most lines have only one attribute, and counting it is faster than grouping
        if attrs.count(attrs[0]) == w:
            runs = [(attrs[0], w)]
        else:
            runs = [(attr, len(list(group))) for attr, group in itertools.groupby(attrs)]
        line: Line = [""]
        start = 0
        for attr, length in runs:
            if start:
                line.append("")
            bg = attr & constants.BG_MASK
            fg = (attr & constants.FG_MASK) >> constants.FG_SHIFT
            # A program can move the end of the text into the row
            flags = attr & self.FLAGS_MASK
            line.append((fg, bg, flags))
            line.append(text[start:start + length].replace(chr(self.WIDE_TAIL), ''))
            start += length
        return line

    def take_history(self) -> list[Line]:
        """Return the lines that left the top of the main screen, oldest first.

        Each line is returned once. Only the newest lines are kept until then, up to the
        history_lines argument of the constructor.
        """
        start = len(self._history) - self._history_new
        self._history_new = 0
        return [self._dump_line(*row) for row in itertools.islice(self._history, start, None)]

    def history(self) -> list[Line]:
        """Return all lines that are kept, oldest first. They count as taken then."""
        self._history_new = 0
        return [self._dump_line(*row) for row in self._history]

    def dump(self) -> tuple[tuple[int, int, int, int], list[Line]]:
        cx, cy = min(self.cx, self.w - 1), self.cy
        screen = [self._dump_line(*self._peek(y, 0, y + 1, self.w)) for y in range(self.h)]

        # Scroll values
        su, sd = self._scrolled_up, self._scrolled_down
        self._scrolled_up = self._scrolled_down = 0
        return (cx, cy, su, sd), screen
