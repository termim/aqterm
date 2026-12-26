#!/usr/bin/env python
# -*- coding: utf-8 -*-

# This code is based on AjaxTerm/Web-Shell which included a fairly complete
# vt100 implementation as well as a stable process multiplexer.
# I made some small fixes, improved some small parts and added a Session class
# which can be used by the widget.
# License: GPL2

import collections
import functools
import itertools
import logging
import math
import sys
import time
import unicodedata

logger = logging.getLogger(__name__)

from qtpy import QtGui, QtCore, QtWidgets

from aqterm import constants
from aqterm.schemes import ColorScheme
from aqterm.vt100 import Terminal, is_wide, text_width

DEBUG = False


def _close_deleted_session(session, timer):
    logger.debug("Widget was deleted, closing its session")
    timer.deleteLater()
    session.close()


class TerminalWidget(QtWidgets.QWidget):

    keymap = {
       QtCore.Qt.Key.Key_Backspace: chr(127),
       QtCore.Qt.Key.Key_Escape: chr(27),
       QtCore.Qt.Key.Key_AsciiTilde: "~~",
       QtCore.Qt.Key.Key_Backtab: "~Z",
       QtCore.Qt.Key.Key_Up: "~A",
       QtCore.Qt.Key.Key_Down: "~B",
       QtCore.Qt.Key.Key_Left: "~D",
       QtCore.Qt.Key.Key_Right: "~C",
       QtCore.Qt.Key.Key_PageUp: "~1",
       QtCore.Qt.Key.Key_PageDown: "~2",
       QtCore.Qt.Key.Key_Home: "~H",
       QtCore.Qt.Key.Key_End: "~F",
       QtCore.Qt.Key.Key_Insert: "~3",
       QtCore.Qt.Key.Key_Delete: "~4",
       QtCore.Qt.Key.Key_F1: "~a",
       QtCore.Qt.Key.Key_F2: "~b",
       QtCore.Qt.Key.Key_F3:  "~c",
       QtCore.Qt.Key.Key_F4:  "~d",
       QtCore.Qt.Key.Key_F5:  "~e",
       QtCore.Qt.Key.Key_F6:  "~f",
       QtCore.Qt.Key.Key_F7:  "~g",
       QtCore.Qt.Key.Key_F8:  "~h",
       QtCore.Qt.Key.Key_F9:  "~i",
       QtCore.Qt.Key.Key_F10:  "~j",
       QtCore.Qt.Key.Key_F11:  "~k",
       QtCore.Qt.Key.Key_F12:  "~l",
    }

    # The buttons that can be reported to the program
    MOUSE_BUTTONS = {
        QtCore.Qt.MouseButton.LeftButton: constants.MOUSE_LEFT,
        QtCore.Qt.MouseButton.MiddleButton: constants.MOUSE_MIDDLE,
        QtCore.Qt.MouseButton.RightButton: constants.MOUSE_RIGHT,
    }

    # Qt reports a normal step of the mouse wheel as this number of units
    WHEEL_STEP = 120
    # Lines that a wheel step scrolls, in the history or in a full-screen program
    WHEEL_LINES = 3

    sessionClosed = QtCore.Signal()

    # Output is processed in slices, so that Qt can handle other events in between
    SLICE_SECONDS = 0.008
    # The time is checked after each piece of this many bytes
    PIECE_SIZE = 512
    # The screen is refreshed at most once in this time
    FRAME_SECONDS = 0.016
    # Reading pauses above the first number of waiting bytes, and resumes below the second
    PAUSE_SIZE = 32 * 1024
    RESUME_SIZE = 8 * 1024
    # Number of wide characters that are kept ready for painting
    MAX_PREPARED_CHARACTERS = 4096

    def __init__(self, session, scheme = None, parent=None, keep_text_on_resize=True,
                 mouse_reporting=True, alternate_scroll=True):
        QtWidgets.QWidget.__init__(self, parent)

        self.parent().setTabOrder(self, self)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.WheelFocus)
        self.setAutoFillBackground(False)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setCursor(QtCore.Qt.CursorShape.IBeamCursor)
        # Programs can ask for movement without a pressed button
        self.setMouseTracking(True)

        self._last_update = None
        self._screen = []
        self._screen_history = []
        self._history_index = 0
        self._history_lines = 1000
        self._text = []
        self._cursor_rect = None
        self._cursor_col = 0
        self._cursor_row = 0
        self._press_pos = None
        self._selection = None
        # Wide characters that are ready for painting, by font and character. Each value is
        # the QStaticText, its width, and the distance from its top to its baseline.
        self._prepared_characters = {}
        # Send the mouse to programs that ask for it. This can be changed at any time.
        self.mouse_reporting = mouse_reporting
        # Let the wheel send arrow keys to full-screen programs that do not ask for the mouse.
        # This can be changed at any time.
        self.alternate_scroll = alternate_scroll
        self._reported_buttons = []       # held buttons that the program knows about
        # The last cell and pixel, and the last sent report, of a drag or of a movement without
        # a button
        self._reported_position = None
        self._reported_move = b''
        self._seen_mode_changes = 0       # changes of the mouse mode before that movement
        self._program_got_right_press = False
        self._wheel_rest = 0              # part of a wheel step that is not sent yet
        self._clipboard = QtWidgets.QApplication.clipboard()
        self._has_layout = False

        # Output that is not processed yet
        self._waiting = collections.deque()
        self._waiting_size = 0
        self._waiting_offset = 0   # processed bytes of the first chunk
        self._processing = False
        self._reading_paused = False
        self._close_pending = False   # sessionClosed is sent after the waiting output
        self._process_timer = self._create_timer(self._process_output)
        self._refresh_time = -math.inf
        self._refresh_timer = self._create_timer(self._refresh_screen)

        #Session
        self.session = session
        self.session.dataReceived.connect(self.on_dataReceived)
        self.session.sessionClosed.connect(self.on_sessionClosed)
        self._deletion_timer = self._create_deletion_timer()

        # Scroll
        self.scrollBar = QtWidgets.QScrollBar(self)
        self.scrollBar.setCursor( QtCore.Qt.ArrowCursor )
        self.scrollBar.setMinimum(0)
        self.scrollBar.setMaximum(0)
        self.scrollBar.setValue(0)
        self.scrollBar.valueChanged.connect(self.on_scrollBar_valueChanged)

        # Font
        font = QtGui.QFont("Monospace", 9)
        #font.setStyleStrategy(font.styleStrategy() | QtGui.QFont.ForceIntegerMetrics)
        # The rest of self.setFont() needs the engine, which does not exist yet
        QtWidgets.QWidget.setFont(self, font)
        self._update_metrics()

        # Scheme
        self.scheme = scheme or ColorScheme.default()

        # The host gets its first size from resizeEvent(). Before that, the widget does not
        # have its real size.
        self._calculate_size()

        self.terminal = Terminal(self._columns, self._rows,
                                 history_lines=self._history_lines,
                                 keep_text_on_resize=keep_text_on_resize)


    @property
    def keep_text_on_resize(self):
        """Wrap the text again when the size changes, instead of clearing the screen."""
        return self.terminal.keep_text_on_resize

    @keep_text_on_resize.setter
    def keep_text_on_resize(self, keep):
        self.terminal.keep_text_on_resize = keep


    def on_sessionClosed(self, status):
        self.session = None
        self._forget_deletion()
        # A session can close while a reply is sent to it, before the output is shown
        if self._waiting or self._processing:
            logger.debug("Session closed, %d bytes are waiting", self._waiting_size)
            self._close_pending = True
        else:
            self._report_closed()


    def _create_deletion_timer(self):
        """Return a timer that closes the session after the widget was deleted.

        Qt sends no close event to a widget that is deleted with its window. Do not connect
        Python code to the destroyed signal: PyQt6 can crash then. This timer belongs to the
        application, and only starts when the widget is destroyed.
        """
        timer = QtCore.QTimer(QtWidgets.QApplication.instance())
        timer.setSingleShot(True)
        timer.timeout.connect(functools.partial(_close_deleted_session, self.session, timer))
        self.destroyed.connect(timer.start)
        return timer


    def _create_timer(self, slot):
        timer = QtCore.QTimer(self)
        timer.setSingleShot(True)
        # Other timers may fire early, which would refresh the screen too often
        timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        timer.timeout.connect(slot)
        return timer


    def on_dataReceived(self, data):
        if not data:
            return
        self._waiting.append(data)
        self._waiting_size += len(data)
        self._pause_reading()
        # The timer is also active after a slice without a rest. A session can send many
        # small chunks in one call, and Qt must be able to handle events between them.
        if not self._processing and not self._process_timer.isActive():
            self._process_output()
        elif len(self._waiting) == 1:
            logger.debug("%d bytes wait until Qt has handled other events", len(data))


    def _process_output(self):
        """Process waiting output for a short time, and schedule the rest."""
        if not self._waiting and not self._close_pending:
            return
        self._processing = True
        try:
            self._parse_slice()
        finally:
            # After an exception, later output must still be processed
            self._processing = False
            # Even if nothing is waiting, output that arrives before the timer must wait
            self._process_timer.start(0)
            self._request_refresh()
            # This can send more data at once
            self._resume_reading()
            if self._close_pending and not self._waiting:
                self._report_closed()


    def _report_closed(self):
        self._close_pending = False
        if self._refresh_timer.isActive():
            logger.debug("Showing the last output before reporting the closed session")
            self._refresh_screen()
        self.sessionClosed.emit()


    def _parse_slice(self):
        end = time.perf_counter() + self.SLICE_SECONDS
        while self._waiting:
            self.terminal.write(self._next_piece())
            # Send replies to requests, such as the cursor position, back to the host
            reply = self.terminal.read()
            if reply:
                logger.debug("Sending terminal reply: %d bytes", len(reply))
                self._write(reply)
            if time.perf_counter() >= end:
                break


    def _next_piece(self):
        # Cutting the piece off the chunk would copy the rest of a large chunk every time
        chunk = self._waiting[0]
        piece = chunk[self._waiting_offset:self._waiting_offset + self.PIECE_SIZE]
        self._waiting_offset += len(piece)
        self._waiting_size -= len(piece)
        if self._waiting_offset >= len(chunk):
            self._waiting.popleft()
            self._waiting_offset = 0
        return piece


    def _pause_reading(self):
        if self._reading_paused or self._waiting_size <= self.PAUSE_SIZE:
            return
        # Sessions do not have to support this
        if not (hasattr(self.session, 'pause_reading')
                and hasattr(self.session, 'resume_reading')):
            return
        logger.debug("Pausing the session, %d bytes are waiting", self._waiting_size)
        self._reading_paused = True
        self.session.pause_reading()


    def _resume_reading(self):
        if not self._reading_paused or self._waiting_size >= self.RESUME_SIZE:
            return
        self._reading_paused = False
        if self.session is not None:
            logger.debug("Resuming the session, %d bytes are waiting", self._waiting_size)
            self.session.resume_reading()


    def _request_refresh(self):
        """Refresh the screen now, or when the current frame is over."""
        if self._refresh_timer.isActive():
            return
        remaining = self._refresh_time + self.FRAME_SECONDS - time.perf_counter()
        if remaining <= 0:
            self._refresh_screen()
        else:
            self._refresh_timer.start(math.ceil(remaining * 1000))


    def _refresh_screen(self):
        self._refresh_timer.stop()
        lines = self.terminal.take_history()
        # Storing lines moves the view to the newest line, so skip it if there are none
        if lines:
            self.store_history(lines)
        (self._cursor_col, self._cursor_row, _, _), self._screen = self.terminal.dump()
        self._update_cursor_rect()
        self.update()
        self._refresh_time = time.perf_counter()


    def on_scrollBar_valueChanged(self, value):
        self._history_index = value
        self.update()


    # ------------------ Colors
    def setColorScheme(self, scheme):
        self.scheme = scheme
        self.update()

    @staticmethod
    def _rgb_color(rgb):
        return QtGui.QColor(rgb >> 16, rgb >> 8 & 0xff, rgb & 0xff)

    def backgroundColor(self, index = None, attrs = constants.DEFAULTSGR):
        if index is None:
            return self.scheme.background()
        if attrs & constants.SGR49:
            return self.scheme.background()
        if attrs & constants.BG_RGB:
            return self._rgb_color(index)
        return self.scheme.color(index)

    def foregroundColor(self, index = None, attrs = constants.DEFAULTSGR):
        if index is None:
             return self.scheme.foreground()
        if attrs & constants.SGR39:
            return self.scheme.foreground(intense = bool(attrs & constants.SGR1))
        if attrs & constants.FG_RGB:
            return self._rgb_color(index)
        return self.scheme.color(index, intense = bool(attrs & constants.SGR1))

    def mapToStyle(self, foregroundIndex, backgroundIndex, attrs = constants.DEFAULTSGR):
        foregroundColor = self.foregroundColor(foregroundIndex, attrs)
        backgroundColor = self.backgroundColor(backgroundIndex, attrs)
        font = self.font()
        font.setLetterSpacing(QtGui.QFont.SpacingType.AbsoluteSpacing, self._letter_spacing)
        if attrs & constants.SGR7:
            foregroundColor, backgroundColor = backgroundColor, foregroundColor
        if attrs & constants.SGR8:
            # Hidden text only shows its background. It can still be selected and copied.
            foregroundColor = backgroundColor
        if attrs & constants.SGR4:
            font.setUnderline(True)
        if attrs & constants.SGR1:
            font.setBold(True)
        return (foregroundColor, backgroundColor, font)

    def send(self, s):
        """Send text that may contain special key codes, such as "~A" for the Up key."""
        self._write(self.terminal.pipe(s))

    def send_text(self, text):
        """Send text as is, without interpreting special key codes."""
        self.send(text.replace("~", "~~"))

    def _write(self, data):
        if self.session is None:
            logger.debug("Session is closed, dropped %d bytes", len(data))
            return
        self.session.write(data)

    def _paste(self, mode):
        text = self._clipboard.text(mode)
        if text:
            logger.debug("Pasting %d characters", len(text))
            data = self.terminal.paste(text)
            if data:
                self._write(data)

    def stop(self):
        self._discard_waiting()
        self._forget_deletion()
        if self.session is not None:
            self.session.close()

    def _forget_deletion(self):
        """Do not close the session again when the widget is deleted."""
        if self._deletion_timer is not None:
            self._deletion_timer.timeout.disconnect()
            self._deletion_timer.deleteLater()
            self._deletion_timer = None

    def _discard_waiting(self):
        if not self._waiting:
            return
        logger.debug("Discarded %d bytes of waiting output", self._waiting_size)
        self._waiting.clear()
        self._waiting_size = 0
        self._waiting_offset = 0
        self._process_timer.stop()
        if self._close_pending:
            # Report the closed session later, because that can remove this widget
            self._process_timer.start(0)

    def setFont(self, font):
        QtWidgets.QWidget.setFont(self, font)
        self._reset()

    def focusNextPrevChild(self, next):
        # Send Tab and Shift+Tab to the session instead of moving the focus
        return False

    def focusInEvent(self, event):
        self.update()

    def _calculate_size(self):
        size = self._pixel2cell(self.width() - self.scrollBar.width(), self.height())
        # The engine rejects other sizes, and the host must use the same size
        limited = tuple(max(Terminal.MIN_SIZE, min(Terminal.MAX_SIZE, n)) for n in size)
        if limited != size:
            logger.debug("Limited terminal size from %dx%d to %dx%d", *size, *limited)
        self._columns, self._rows = limited

    def updateGeometry(self):
        self._calculate_size()
        if self.session is not None:
            # Programs divide the pixel size by the columns and rows to get the cell size, so
            # it must not include the scroll bar and the unused edge
            self.session.resize(self._columns, self._rows,
                                *self._pos2pixel(self._columns, self._rows))

    def resizeEvent(self, event):
        self._has_layout = True
        # The scroll bar width affects the number of columns, so set it first
        self.scrollBar.setGeometry(QtCore.QRect(self.width() - 16, 0, 16, self.height()))
        self._update_size()

    def _update_size(self):
        self.updateGeometry()
        if (self._columns, self._rows) == (self.terminal.w, self.terminal.h):
            return
        if not self.keep_text_on_resize:
            # Get the last output before the engine clears the screen
            if self._refresh_timer.isActive():
                self._refresh_screen()
            self.terminal.set_size(self._columns, self._rows)
            return
        self.terminal.set_size(self._columns, self._rows)
        # The engine has wrapped all lines again, so their number can be different
        self._screen_history = self.terminal.history()
        self._show_newest_line()
        # The selected text has moved
        self._selection = None
        self._refresh_screen()

    def closeEvent(self, event):
        self.stop()

    def store_history(self, lines):
        self._screen_history.extend(lines)

        if len(self._screen_history) > self._history_lines:
            index = len(self._screen_history) - self._history_lines
            logger.debug("Added %d lines to the history, dropped %d old lines",
                         len(lines), index)
            self._screen_history = self._screen_history[index:]

        self._show_newest_line()

    def _show_newest_line(self):
        self._history_index = len(self._screen_history)
        self.scrollBar.setMaximum(self._history_index)
        self.scrollBar.setValue(self._history_index)

    def _update_metrics(self):
        fm = self.fontMetrics()
        self._char_height = fm.height()
        # maxWidth() can be larger than a cell in fonts with wide characters
        self._char_width = max(1, fm.horizontalAdvance('M'))
        # The real width of a character may be a fraction. mapToStyle() adds the
        # difference to each character, so that text stays aligned with the cells.
        exact_width = QtGui.QFontMetricsF(self.font()).horizontalAdvance('M')
        self._letter_spacing = self._char_width - exact_width
        self._prepared_characters.clear()
        logger.debug("Cell size is %dx%d pixels, letter spacing is %.3f pixels",
                     self._char_width, self._char_height, self._letter_spacing)

    def _update_cursor_rect(self):
        cx, cy = self._pos2pixel(self._cursor_col, self._cursor_row)
        width = self._char_width
        if self._cursor_row < len(self._screen):
            line = self._line_text(self._screen[self._cursor_row])
            index, start = self._find_column(line, self._cursor_col)
            if start == self._cursor_col and is_wide(line[index:index + 1] or ' '):
                width *= 2
        self._cursor_rect = QtCore.QRect(cx, cy, width, self._char_height)

    def _reset(self):
        self._update_metrics()
        self._update_cursor_rect()
        # Before the first layout, the size is not known yet
        if self._has_layout:
            self._update_size()
        self.update()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        #painter.begin(self)
        self._paint_screen(painter)
        if self._cursor_rect is not None and self.scrollBar.maximum() == self._history_index:
            self._paint_cursor(painter)
        if self._selection:
            self._paint_selection(painter)
        painter.end()

    def _pixel2cell(self, x, y):
        """Return the column and row of the cell that contains a pixel."""
        return x // self._char_width, y // self._char_height


    def _pixel2pos(self, x, y):
        """Return the nearest edge between characters, for selecting by dragging."""
        col = int(round(x / self._char_width))
        row = int(round(y / self._char_height))
        return col, row


    def _pos2pixel(self, col, row):
        x = col * self._char_width
        y = row * self._char_height
        return x, y


    # Lines contain each wide character once, but it takes two columns
    @staticmethod
    def _line_text(line):
        return ''.join(item for item in line if isinstance(item, str))

    @staticmethod
    def _find_column(line, col):
        """Return the index of the character in a column, and its first column.

        After the last character, the index is the length of the line.
        """
        if line.isascii():
            index = min(col, len(line))
            return index, index
        start = 0
        for index, char in enumerate(line):
            end = start + text_width(char)
            if col < end:
                return index, start
            start = end
        return len(line), start

    def _cut_columns(self, line, start_col, end_col):
        """Return the characters that start between two columns."""
        start, first_col = self._find_column(line, start_col)
        end, last_col = self._find_column(line, end_col)
        return line[start + (first_col < start_col):end + (last_col < end_col)]

    def _whole_characters(self, row, start_col, end_col):
        """Extend a range of columns, so that it does not split a wide character."""
        line = self._text[row]
        _, first_col = self._find_column(line, start_col)
        index, last_col = self._find_column(line, end_col)
        if index < len(line) and last_col < end_col:
            end_col = last_col + 2
        return min(start_col, first_col), end_col

    def _paint_cursor(self, painter):
        painter.setPen(QtGui.QPen(self.foregroundColor()))
        if self.hasFocus():
            painter.fillRect(self._cursor_rect, QtGui.QBrush(self.foregroundColor()))
        else:
            painter.drawRect(self._cursor_rect)


    def _paint_screen(self, painter):
        # Speed hacks: local name lookups are faster
        vars().update(QColor=QtGui.QColor, QBrush=QtGui.QBrush, QPen=QtGui.QPen, QRect=QtCore.QRect)

        char_width = self._char_width
        char_height = self._char_height
        painter_drawText = painter.drawText
        painter_fillRect = painter.fillRect
        painter_setPen = painter.setPen
        painter_setFont = painter.setFont
        align = QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft
        # set defaults
        brush = QtGui.QBrush(self.scheme.background())
        painter_fillRect(self.rect(), brush)
        pen = QtGui.QPen(self.scheme.foreground())
        painter_setPen(pen)
        y = 0
        text = []
        hidden = False
        # Calculate viewscreen
        viewscreen = (self._screen_history + self._screen)[self._history_index:self._history_index + len(self._screen)]
        for row, line in enumerate(viewscreen):
            col = 0
            text_line = ""
            for item in line:
                if isinstance(item, (list, tuple)):
                    foreground_color_idx, background_color_idx, flags = item
                    foregroundColor, backgroundColor, font = self.mapToStyle(
                        foreground_color_idx,
                        background_color_idx,
                        flags)
                    pen = QtGui.QPen(foregroundColor)
                    brush = QtGui.QBrush(backgroundColor)
                    painter_setFont(font)
                    painter_setPen(pen)
                    hidden = bool(flags & constants.SGR8)
                else:
                    x = col * char_width
                    length = text_width(item)
                    rect = QtCore.QRect(x, y, x + char_width * length, y + char_height)
                    painter_fillRect(rect, brush)
                    # Emoji have their own colors, so the pen does not hide them
                    if not hidden:
                        if length == len(item):
                            painter_drawText(rect, align, item)
                        else:
                            self._paint_wide_text(painter, x, y, item)
                    col += length
                    text_line += item
            # Clear last column
            rect = QtCore.QRect(col * char_width, y, self.width(), y + char_height)
            brush = QtGui.QBrush(self.backgroundColor())
            painter_fillRect(rect, brush)

            y += char_height
            text.append(text_line)

        # Store text
        self._text = text

        # Clear last lines
        rect = QtCore.QRect(0, y, self.width(), self.height())
        brush = QtGui.QBrush(self.backgroundColor())
        painter_fillRect(rect, brush)


    def _paint_wide_text(self, painter, x, y, text):
        """Paint text that contains wide characters, each centered in its two cells."""
        font = painter.font()
        font_key = font.key()
        # A whole number, as for other text
        baseline = y + painter.fontMetrics().ascent()
        for wide, chars in itertools.groupby(text, is_wide):
            part = ''.join(chars)
            if not wide:
                painter.drawText(QtCore.QPointF(x, baseline), part)
                x += len(part) * self._char_width
                continue
            width = 2 * self._char_width
            if font.underline():
                # Without gaps between the characters
                painter.drawText(QtCore.QPointF(x, baseline), ' ' * 2 * len(part))
            for char in part:
                prepared = self._prepared_characters.get((font_key, char))
                if prepared is None:
                    prepared = self._prepare_character(font, char)
                static_text, char_width, ascent = prepared
                offset = (width - char_width) / 2
                painter.drawStaticText(QtCore.QPointF(x + offset, baseline - ascent), static_text)
                x += width

    def _prepare_character(self, font, char):
        """Prepare a wide character for painting, and keep it for the next time.

        Without this, Qt creates the picture of an emoji again each time.
        """
        if len(self._prepared_characters) >= self.MAX_PREPARED_CHARACTERS:
            logger.debug("Removing %d prepared characters", len(self._prepared_characters))
            self._prepared_characters.clear()
        # Other fonts often provide these characters, with another width and height
        layout = QtGui.QTextLayout(char, font)
        layout.beginLayout()
        line = layout.createLine()
        layout.endLayout()
        # Before endLayout(), the ascent is still zero
        ascent = line.ascent()
        static_text = QtGui.QStaticText(char)
        static_text.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        static_text.setPerformanceHint(QtGui.QStaticText.PerformanceHint.AggressiveCaching)
        static_text.prepare(font=font)
        prepared = static_text, QtGui.QFontMetricsF(font).horizontalAdvance(char), ascent
        self._prepared_characters[font.key(), char] = prepared
        return prepared

    def _paint_selection(self, painter):
        pcol = QtGui.QColor(200, 200, 200, 50)
        pen = QtGui.QPen(pcol)
        bcol = QtGui.QColor(230, 230, 230, 50)
        brush = QtGui.QBrush(bcol)
        painter.setPen(pen)
        painter.setBrush(brush)
        for (start_col, start_row, end_col, end_row) in self._selection:
            x, y = self._pos2pixel(start_col, start_row)
            width, height = self._pos2pixel(end_col - start_col, end_row - start_row)
            rect = QtCore.QRect(x, y, width, height)
            #painter.drawRect(rect)
            painter.fillRect(rect, brush)

    FONT_MAX_SIZE = 32
    FONT_MIN_SIZE = 6
    def zoom_in(self):
        font = self.font()
        size = font.pointSize()
        if size >= self.FONT_MAX_SIZE:
            return
        size += 1
        font.setPointSize(size)
        self.setFont(font)

    def zoom_out(self):
        font = self.font()
        size = font.pointSize()
        if size <= self.FONT_MIN_SIZE:
            return
        size -= 1
        font.setPointSize(size)
        self.setFont(font)

    return_pressed = QtCore.Signal()

    def keyPressEvent(self, event):
        text = event.text()
        key = event.key()
        modifiers = event.modifiers()
        ctrl = QtCore.Qt.KeyboardModifier.ControlModifier
        shift = QtCore.Qt.KeyboardModifier.ShiftModifier
        ctrl_shift = modifiers == ctrl | shift
        # The keys of the numeric keypad have an additional modifier
        zoom_modifiers = modifiers & ~QtCore.Qt.KeyboardModifier.KeypadModifier
        # On many keyboards, such as the US layout, "+" needs Shift
        if key == QtCore.Qt.Key.Key_Plus and zoom_modifiers in (ctrl, ctrl | shift):
            self.zoom_in()
        elif key == QtCore.Qt.Key.Key_Minus and zoom_modifiers == ctrl:
            self.zoom_out()
        elif ctrl_shift and key == QtCore.Qt.Key.Key_C:
            if self._selection:
                self._clipboard.setText(self.text_selection(), QtGui.QClipboard.Clipboard)
        elif ctrl_shift and key == QtCore.Qt.Key.Key_V:
            self._paste(QtGui.QClipboard.Clipboard)
        else:
            if self.scrollBar.maximum() != self._history_index:
                self.scrollBar.setValue(self.scrollBar.maximum())
            self._send_key(key, modifiers, text)
        event.accept()
        if key in (QtCore.Qt.Key.Key_Enter, QtCore.Qt.Key.Key_Return):
            self.return_pressed.emit()

    def _send_key(self, key, modifiers, text):
        # Special keys may also have a text, such as "\x7f" for Delete
        s = self.keymap.get(key)
        # Applications can change the keymap, so other entries can have any text
        is_key_code = s and len(s) == 2 and s[0] == "~" and s != "~~"
        held = self._sum_modifiers(modifiers, constants.KEY_SHIFT, constants.KEY_ALT,
                                   constants.KEY_CTRL)
        if is_key_code and held:
            self._write(self.terminal.special_key(s[1], held))
        elif self._alt_sends_escape(modifiers, s or text):
            data = self.terminal.pipe(s or text.replace("~", "~~"))
            if data:
                self._write(b"\x1b" + data)
        # Subclasses may override send() and send_text() to see these keys
        elif s:
            self.send(s)
        elif text:
            self.send_text(text)
        elif DEBUG:
            names = [k.name for k in QtCore.Qt.Key if k == key]
            logger.debug("Unknown key combination: modifiers %s, key %s %s",
                         modifiers, key, names)

    @staticmethod
    def _sum_modifiers(modifiers, shift, alt, ctrl):
        """Return the sum of the given numbers for the modifiers that are held."""
        result = 0
        if modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier:
            result += shift
        if modifiers & QtCore.Qt.KeyboardModifier.AltModifier:
            result += alt
        if modifiers & QtCore.Qt.KeyboardModifier.ControlModifier:
            result += ctrl
        return result

    @staticmethod
    def _alt_sends_escape(modifiers, text):
        """Return True if Alt is held, and not only to type another character."""
        if not text or not modifiers & QtCore.Qt.KeyboardModifier.AltModifier:
            return False
        # Not isprintable(), which is also False for a no-break space
        if any(unicodedata.category(char) == "Cc" for char in text):
            return True
        if sys.platform == "darwin":
            # Option types other characters
            return False
        # Windows reports AltGr as Ctrl+Alt
        ctrl = modifiers & QtCore.Qt.KeyboardModifier.ControlModifier
        return not (sys.platform == "win32" and ctrl)

    def _wheel_steps(self, event):
        """Return the number of full wheel steps, positive for up, and keep the rest."""
        delta = event.angleDelta().y()
        if delta * self._wheel_rest < 0:
            # The direction has changed
            self._wheel_rest = 0
        # Touchpads can send many small steps
        self._wheel_rest += delta
        steps = int(self._wheel_rest / self.WHEEL_STEP)   # rounds toward zero
        self._wheel_rest -= steps * self.WHEEL_STEP
        return steps

    def _report_wheel(self, event):
        steps = self._wheel_steps(event)
        button = constants.MOUSE_WHEEL_UP if steps > 0 else constants.MOUSE_WHEEL_DOWN
        report = self._mouse_report('press', button, self._event_position(event),
                                    self._mouse_modifiers(event))
        for _ in range(abs(steps)):
            self._send_mouse_report(report)

    def _send_wheel_keys(self, event):
        # Negative lines mean up
        keys = self.terminal.scroll_keys(-self._wheel_steps(event) * self.WHEEL_LINES)
        if keys:
            self._write(keys)

    def wheelEvent(self, event):
        zoom = event.modifiers() == QtCore.Qt.ControlModifier
        if not zoom and self._mouse_belongs_to_program(event):
            self._report_wheel(event)
            event.accept()
            return
        if not zoom and self._wheel_sends_keys(event):
            self._send_wheel_keys(event)
            event.accept()
            return
        self._wheel_rest = 0
        if zoom:
            delta = event.angleDelta().y()
            if delta > 0:
                self.zoom_in()
            elif delta < 0:
                self.zoom_out()
            event.ignore()
        else:
            delta = event.angleDelta().y()
            if delta > 0:
                self.scrollBar.setValue(self.scrollBar.value() - self.WHEEL_LINES)
            elif delta < 0:
                self.scrollBar.setValue(self.scrollBar.value() + self.WHEEL_LINES)
            event.accept()

    # ------------------ Mouse reporting
    def _mouse_belongs_to_program(self, event):
        """Decide who gets a new press, a wheel step, or a movement without a button."""
        if not (self.mouse_reporting and self.terminal.vt100_mode_mouse):
            return False
        return not self._user_keeps_mouse(event)

    def _wheel_sends_keys(self, event):
        """Decide if the wheel sends arrow keys. Check mouse reports first."""
        if not (self.alternate_scroll and self.terminal.vt100_mode_alt_screen
                and self.terminal.vt100_mode_alternate_scroll):
            return False
        return not self._user_keeps_mouse(event)

    def _user_keeps_mouse(self, event):
        """Return True if the mouse is for the user, whatever the program wants."""
        # A program can end without turning its modes off
        if self.session is None:
            return True
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier:
            return True
        if self.scrollBar.maximum() != self._history_index:
            return True
        # The scroll bar passes some presses on to this widget
        return self.scrollBar.geometry().contains(event.position().toPoint())

    def _event_position(self, event):
        """Return the cell and the pixel under the mouse, both limited to the screen."""
        width, height = self._pos2pixel(self.terminal.w, self.terminal.h)
        # event.pos() can round to the next cell
        pos = event.position()
        x = max(0, min(math.floor(pos.x()), width - 1))
        y = max(0, min(math.floor(pos.y()), height - 1))
        return self._pixel2cell(x, y), (x, y)

    def _mouse_report(self, action, button, position, modifiers):
        cell, pixel = position
        return self.terminal.mouse_report(action, button, *cell, modifiers, pixel)

    def _mouse_modifiers(self, event):
        return self._sum_modifiers(event.modifiers(), constants.MOUSE_SHIFT,
                                   constants.MOUSE_ALT, constants.MOUSE_CTRL)

    def _send_mouse_report(self, report):
        # The session can end during a drag. _write() would log each movement then.
        if report and self.session is not None:
            self._write(report)

    def _report_press(self, event):
        """Send a press to the program. Return False if it belongs to the user."""
        self._report_lost_releases(event)
        qt_button = event.button()
        button = self.MOUSE_BUTTONS.get(qt_button)
        to_program = button is not None and self._mouse_belongs_to_program(event)
        if qt_button == QtCore.Qt.MouseButton.RightButton:
            self._program_got_right_press = to_program
        if not to_program:
            return False

        self._press_pos = None
        if self._selection:
            self._selection = None
            self.update()
        position = self._event_position(event)
        report = self._mouse_report('press', button, position, self._mouse_modifiers(event))
        # Without a press, the program must not get the rest of the click either
        if report:
            self._reported_buttons.append(qt_button)
            self._reported_position = position
            self._reported_move = b''
            self._send_mouse_report(report)
        return True

    def _report_release(self, qt_button, position, modifiers=0):
        self._reported_buttons.remove(qt_button)
        button = self.MOUSE_BUTTONS[qt_button]
        self._send_mouse_report(self._mouse_report('release', button, position, modifiers))

    def _report_lost_releases(self, event):
        """Release buttons that are not held any more, before a press or a movement.

        The widget gets no release if a dialog opens while a button is held.
        """
        for qt_button in list(self._reported_buttons):
            # A button that is pressed now cannot have been held before
            if qt_button == event.button() or not event.buttons() & qt_button:
                self._report_release(qt_button, self._reported_position)

    def _report_free_move(self, event):
        """Report a movement without a button."""
        # After a mode change, the program may not know the last position. During a drag, it
        # does, and a lost release still needs the position.
        if self._seen_mode_changes != self.terminal.mouse_mode_changes:
            self._seen_mode_changes = self.terminal.mouse_mode_changes
            self._reported_position = None
            self._reported_move = b''
        self._report_move(event, constants.MOUSE_NONE)

    def _report_move(self, event, button):
        position = self._event_position(event)
        if self._is_reported(position):
            return
        self._reported_position = position
        report = self._mouse_report('move', button, position, self._mouse_modifiers(event))
        # The legacy format gives the same position for all cells past its limit
        if report != self._reported_move:
            self._reported_move = report
            self._send_mouse_report(report)

    def _is_reported(self, position):
        """Return True if the program knows this cell, or this pixel with mode ?1016."""
        if self._reported_position is None:
            return False
        part = 1 if self.terminal.vt100_mode_mouse_format == 1016 else 0
        return position[part] == self._reported_position[part]

    def event(self, event):
        # Besides contextMenuEvent(), Qt can emit a signal or ask the parent for a menu
        if (event.type() == QtCore.QEvent.Type.ContextMenu and self._program_got_right_press
                and event.reason() == QtGui.QContextMenuEvent.Reason.Mouse):
            event.accept()
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        if self._report_press(event):
            return
        button = event.button()
        if button == QtCore.Qt.RightButton:
            ctx_event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, event.pos())
            self.contextMenuEvent(ctx_event)
            self._press_pos = None
        elif button == QtCore.Qt.LeftButton:
            self._press_pos = event.pos()
            self._selection = None
            self.update()
        elif button == QtCore.Qt.MiddleButton:
            self._press_pos = None
            self._selection = None
            self._paste(QtGui.QClipboard.Selection)
            #self.update()

    def mouseReleaseEvent(self, event):
        if event.button() in self._reported_buttons:
            self._report_release(event.button(), self._event_position(event),
                                 self._mouse_modifiers(event))
        self.update()

    def _selection_rects(self, start_pos, end_pos):
        sx, sy = start_pos.x(), start_pos.y()
        start_col, start_row = self._pixel2pos(sx, sy)
        ex, ey = end_pos.x(), end_pos.y()
        end_col, end_row = self._pixel2pos(ex, ey)
        # Rounding can give a position past the last row or column
        rows = len(self._text)
        start_row, end_row = min(start_row, rows), min(end_row, rows)
        start_col, end_col = min(start_col, self._columns), min(end_col, self._columns)
        if start_row == end_row:
            if (ey > sy and end_row < rows) or end_row == 0:
                end_row += 1
            else:
                end_row -= 1
        if start_col == end_col:
            if (ex > sx and end_col < self._columns) or end_col == 0:
                end_col += 1
            else:
                end_col -= 1
        if start_row > end_row:
            start_row, end_row = end_row, start_row
        if start_col > end_col:
            start_col, end_col = end_col, start_col
        if end_row - start_row == 1:
            start_col, end_col = self._whole_characters(start_row, start_col, end_col)
            return [ (start_col, start_row, end_col, end_row) ]
        else:
            start_col, _ = self._whole_characters(start_row, start_col, self._columns)
            _, end_col = self._whole_characters(end_row - 1, 0, end_col)
            return [
             (start_col, start_row, self._columns, start_row + 1),
             (0, start_row + 1, self._columns, end_row - 1),
             (0, end_row - 1, end_col, end_row)
             ]

    def text(self, rect=None):
        if rect is None:
            return "\n".join(self._text)
        else:
            text = []
            (start_col, start_row, end_col, end_row) = rect
            for row in range(start_row, end_row):
                text.append(self._cut_columns(self._text[row], start_col, end_col))
            return text

    def text_selection(self):
        text = []
        for (start_col, start_row, end_col, end_row) in self._selection:
            # The text may have changed since it was selected
            for row in range(start_row, min(end_row, len(self._text))):
                text.append(self._cut_columns(self._text[row], start_col, end_col))
        return "\n".join(text)

    def column_count(self):
        return self._columns

    def row_count(self):
        return self._rows

    def mouseMoveEvent(self, event):
        self._report_lost_releases(event)
        if self._reported_buttons:
            self._report_move(event, self.MOUSE_BUTTONS[self._reported_buttons[-1]])
            return
        if event.buttons() == QtCore.Qt.MouseButton.NoButton:
            if self._mouse_belongs_to_program(event):
                self._report_free_move(event)
            return
        # Only the left button selects text
        if not event.buttons() & QtCore.Qt.MouseButton.LeftButton:
            return
        if self._press_pos and self._text and self.rect().contains(event.pos()):
            move_pos = event.pos()
            self._selection = self._selection_rects(self._press_pos, move_pos)

            sel = self.text_selection()
            if DEBUG:
                logger.debug("%d characters copied to xselection", len(sel))
            self._clipboard.setText(sel, QtGui.QClipboard.Selection)

            self.update()

    def mouseDoubleClickEvent(self, event):
        # For the program, this is the second press
        if self._report_press(event):
            return
        self._press_pos = None
        if not self._text:
            return
        # double clicks create a selection for the word under the cursor
        pos = event.pos()
        x, y = pos.x(), pos.y()
        col, row = self._pixel2cell(x, y)
        # The unused space at the edges is past the last cell
        row = min(row, len(self._text) - 1)
        line = self._text[row]
        index, _ = self._find_column(line, col)
        col = min(index, len(line) - 1)
        # find start of word
        start_col = col
        found_left = 0
        while start_col > 0:
            char = line[start_col]
            if not char.isalnum() and char not in ("_",):
                found_left = 1
                break
            start_col -= 1
        # find end of word
        end_col = col
        while end_col < len(line):
            char = line[end_col]
            if not char.isalnum() and char not in ("_",):
                break
            end_col += 1
        self._selection = [(text_width(line[:start_col + found_left]), row,
                            text_width(line[:end_col]), row + 1)]

        sel = self.text_selection()
        if DEBUG:
            logger.debug("%d characters copied to xselection", len(sel))
        self._clipboard.setText(sel, QtGui.QClipboard.Selection)

        self.update()
