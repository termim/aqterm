[← Getting Started](getting-started.md) · [Back to README](../README.rst) · [Terminal Support →](terminal-support.md)

# API and Shortcuts

## Keyboard and mouse

| Input                     | Action                                             |
|---------------------------|----------------------------------------------------|
| Ctrl+Shift+C              | Copy the selection to the clipboard                |
| Ctrl+Shift+V              | Paste from the clipboard                           |
| Middle-click              | Paste from the primary selection                   |
| Ctrl++ / Ctrl+-           | Zoom in / out                                      |
| Ctrl+mouse wheel          | Zoom in / out                                      |
| Mouse wheel               | Scroll through the history                         |
| Drag with the left button | Select text and copy it to the primary selection   |
| Double-click              | Select a word and copy it to the primary selection |

Other keys go to the program, also with Alt, and special keys also with Shift or Ctrl. For
example, Alt+B moves back one word in `bash`, and Shift+Page Up does not scroll through
the history. If Alt with a letter opens a menu of your application, the menu gets the key.
[Terminal support](terminal-support.md#keys-with-shift-alt-and-ctrl) lists what is sent.

While a program uses the mouse, clicks, drags, and the wheel go to that program. Programs
that ask for it also get movement without a pressed button. Hold Shift to use the mouse as
in the table. Ctrl+mouse wheel always zooms. While you are scrolled back in the history,
the mouse also works as in the table.

In full-screen programs that do not use the mouse, such as `less`, the wheel sends arrow
keys, which move the text or the cursor. Shift+mouse wheel scrolls through the history
instead. In `tmux` without its mouse option, the program inside gets the arrow keys, so a
shell shows its earlier commands.

Programs that support bracketed paste, such as recent versions of `bash`, do not run
pasted lines before you press Enter. Other programs cannot tell them from typed text, so a
shell may run each line at once. Control characters except tab and line breaks are removed
from pasted text, and `\r\n` becomes one line break.

If `+` needs Shift on your keyboard, as in the US layout, press Ctrl+Shift++. Zoom out
with Ctrl+- without Shift: Ctrl+Shift+- is Ctrl+_ on US keyboards, which means undo in
`bash`. The `+` and `-` keys of the numeric keypad also zoom with Ctrl.

The primary selection is available on systems that support it, such as Linux with X11.

Tab and Shift+Tab go to the session, so that shell completion works. They do not move the
focus to another widget.

## `TerminalWidget`

```python
from aqterm.terminal import TerminalWidget

widget = TerminalWidget(session, scheme=None, parent=parent, keep_text_on_resize=True,
                        mouse_reporting=True, alternate_scroll=True)
```

| Member                          | Description                                              |
|---------------------------------|----------------------------------------------------------|
| `send(text)`                    | Sends text to the session as keyboard input              |
| `send_text(text)`               | Sends text exactly as written                            |
| `stop()`                        | Closes the session                                       |
| `setColorScheme(scheme)`        | Changes the colors                                       |
| `setFont(font)`                 | Changes the font. Use a monospaced font                  |
| `zoom_in()`, `zoom_out()`       | Changes the font size, from 6 to 32 points               |
| `text()`                        | Returns the visible text                                 |
| `text_selection()`              | Returns the selected text. Requires an active selection  |
| `column_count()`, `row_count()` | Returns the size in characters                           |
| `keep_text_on_resize`           | Turns keeping the text on or off, see below              |
| `mouse_reporting`               | Turns sending the mouse to programs on or off, see below |
| `alternate_scroll`              | Turns arrow keys from the wheel on or off, see below     |
| `sessionClosed` (signal)        | Sent when the session has ended and its output is shown  |
| `return_pressed` (signal)       | Sent when the user presses Enter                         |

In `send()`, `~` starts a special key code, such as `~A` for the Up arrow. To send a tilde
character, write `~~`, or use `send_text()`, which has no special codes. `send_text()` is
not a paste: it does not mark the text for bracketed paste, and does not remove control
characters. Both methods drop characters that UTF-8 cannot encode, such as half of an
emoji. The history keeps up to 1000 lines.

When the size changes, the widget keeps the text and wraps it at the new width. With
`keep_text_on_resize=False`, the screen is cleared until the program draws it again, and
the history is not wrapped. You can also change this attribute later. It applies from the
next resize.

With `mouse_reporting=False`, programs never get the mouse, even if they ask for it. You
can also change this attribute later. It applies from the next click, wheel step, or
movement without a button.

With `alternate_scroll=False`, the wheel never sends arrow keys, and scrolls through the
history in full-screen programs too. You can also change this attribute later. The two
options are independent: with only `mouse_reporting=False`, the wheel sends arrow keys to
full-screen programs, even if they ask for the mouse.

## `ShellClientSession`

Runs a shell, or any other program, on this computer. It needs POSIX terminals, so it does
not work on Windows. It is tested on Linux.

```python
from aqterm.shellsession import ShellClientSession

session = await ShellClientSession.create_session(
    program='bash',
    term_type='xterm-256color',
    term_size=None,
    cwd=None,
    env=None,
)
widget = TerminalWidget(session, parent=parent)
```

The values shown are the defaults. Create the widget right after the session, without
another `await` in between. Output that arrives earlier is lost.

| Argument    | Description                                                                                 |
|-------------|---------------------------------------------------------------------------------------------|
| `program`   | A name or path, or a list with the program and its arguments                                |
| `term_type` | The value of the `TERM` variable. `xterm-color` suits programs that do not know the default |
| `term_size` | The first size, as columns and rows. By default, the size of the widget, see below          |
| `cwd`       | The folder to start in. By default, the current one of the application                      |
| `env`       | Replaces the environment variables. By default, those of the application                    |

A string is not split at spaces: use `['bash', '-l']`, not `'bash -l'`. A program or
folder that does not exist raises `FileNotFoundError`.

The session sets the variable `COLORTERM` to `truecolor`, so that programs use 24-bit
colors. To change this, pass `env` with another value:
`env={**os.environ, 'COLORTERM': ''}`.

Without `term_size`, the program is held for up to 0.3 seconds, until the widget is shown
and has its size. Otherwise, a program such as `vi` could prepare its screen for the wrong
size. If the widget is shown later, the program starts with 80 columns and 24 rows. With
`term_size`, the program starts at once.

The session ends when the shell exits, even if a background program still uses the
terminal. Closing the session sends the shell a hangup signal (`SIGHUP`), and kills it if
it still runs after 2 seconds. If the application quits earlier, a shell that ignores the
signal keeps running.

## `SSHClientSession`

```python
from aqterm.asyncsshsession import SSHClientSession

session = await SSHClientSession.create_session(
    host='localhost',
    program='/usr/bin/bash',
    term_type='xterm-256color',
    term_size=(80, 24),
)
```

The values shown for `program`, `term_type`, and `term_size` are the defaults. Connection
problems raise `OSError` or `asyncssh.Error`. If `program` is a full-screen program such
as `vi`, set `term_size` to the size that the widget will have. The program starts before
the widget can change the size.

`COLORTERM` is not sent to the host. For 24-bit colors, type
`export COLORTERM=truecolor` in the shell there.

## Custom sessions

`TerminalWidget` works with any object that has this interface:

```python
from qtpy import QtCore


class MySession(QtCore.QObject):
    dataReceived = QtCore.Signal(object)   # emit bytes from the program
    sessionClosed = QtCore.Signal(object)  # emit an exception, or None

    def write(self, data): ...             # receives typed bytes, replies, mouse reports
    def resize(self, width, height, pixwidth=0, pixheight=0): ...
    def close(self): ...

    # Optional, see below
    def pause_reading(self): ...           # stop emitting dataReceived
    def resume_reading(self): ...          # emit it again, starting with delayed output
```

Pass the bytes from `write()` on without decoding them. Mouse reports in the legacy format
may not be valid UTF-8.

`resize()` gets the number of columns and rows, and the size of the text area in pixels.
Pass on the pixels too if you can: programs need them for mouse mode `?1016`.

The widget processes a lot of output in small steps, so that it can still react to the
user. If more than 32 KiB are waiting, it calls `pause_reading()`, and later
`resume_reading()`. Without these two methods, the amount of waiting output has no limit.
`close()` must also work while reading is paused.

If a session ends while output is waiting, the widget shows that output first and sends
its own `sessionClosed` signal afterwards. Calling `stop()` or closing the widget discards
the waiting output.

Deleting the widget, for example together with its window, also closes the session.
Closing a window without deleting it does not: Qt sends no close event to the widgets
inside it.

## Color schemes

The built-in schemes are Breeze, Monokai, Oxygen, Solarized Dark, Solarized Light, Tango
Original, and Wolfcore. Without a scheme, the widget uses white text on black. In Breeze,
bold text without its own color is blue, as in Konsole.

```python
from aqterm.schemes import ColorScheme

schemes = dict(ColorScheme.list_schemes())
widget.setColorScheme(ColorScheme.load_schema(schemes['Monokai']))
```

To use your own `.colorscheme` file, pass its path to `load_schema()`. The file needs a
`[General]` section with a `description`, and a section for each color. Copy a built-in
file as a starting point.

## Using the engine without Qt

```python
from aqterm.vt100 import Terminal

term = Terminal(80, 24)
term.write(b'Hello, \x1b[1mworld\x1b[0m')
(cx, cy, scrolled_up, scrolled_down), lines = term.dump()
new_lines = term.take_history()
all_lines = term.history()
```

Each line alternates text with `(foreground, background, flags)` tuples. The flags are
constants such as `SGR1` for bold, from `aqterm.constants`. Use their names, because the
values can change. They also tell what the two color numbers mean:

| Flag in `flags`      | Color                                       |
|----------------------|---------------------------------------------|
| `SGR39` or `SGR49`   | Default foreground or background            |
| `FG_RGB` or `BG_RGB` | 24-bit foreground or background, `0xRRGGBB` |
| None of these        | One of the 256 colors, 0-255                |

A line contains each wide character once, although it takes two columns. The function
`text_width(text)` from `aqterm.vt100` returns the number of columns of a text.

`take_history()` returns the lines that scrolled off the top of the main screen since the
last call, oldest first. Lines from the alternate screen, deleted lines, and lines from a
scroll region that starts below the top row are not saved.

`history()` returns all lines that the engine keeps, and counts them as taken. The engine
keeps the newest 1000 lines, also after you have taken them. To change this limit, pass
`history_lines` to `Terminal()`.

`set_size(columns, rows)` changes the size and keeps the text. It returns `False` if a
number is not between 2 and 1024. Lines are wrapped at the new width, so their number can
change, and lines can move between the screen and the history. After a changed size,
replace your copy of the lines with `history()`. Do not add to it: `take_history()` would
also return all lines again.

With `Terminal(80, 24, keep_text_on_resize=False)`, a changed size clears the screen
instead. The history does not change then, so your copy stays valid.

`mouse_report(action, button, col, row, modifiers=0, pixel=None)` returns the bytes that
tell the program about a mouse event. Send them to the program unchanged.

```python
from aqterm import constants

term.write(b'\x1b[?1000;1006h')   # the program asks for the mouse
term.mouse_report('press', constants.MOUSE_LEFT, 4, 2)   # b'\x1b[<0;5;3M'
```

The action is `'press'`, `'release'`, or `'move'`. A move with a button is a drag. For
movement without a button, use `constants.MOUSE_NONE`. A wheel step is a press without a
release. The column and row start at 0. The result is empty if the program did not ask for
the event, or if the format cannot express the position of a press.

Mode `?1016` reports pixels instead of cells. For this mode, also pass the position in the
text area as `pixel=(x, y)`, starting at 0. Other modes ignore it. If your application
calls `mouse_report()` without `pixel`, programs that turn on `?1016` get no mouse
reports.

`special_key(code, modifiers=0)` returns the bytes of a special key. The code is the
character after `~` in `send()`, such as `D` for the Left arrow. The modifiers are the sum
of `constants.KEY_SHIFT`, `KEY_ALT`, and `KEY_CTRL`. Send the bytes unchanged. The result
is empty if the code is unknown.

```python
term.special_key('D')                       # b'\x1b[D'
term.special_key('D', constants.KEY_CTRL)   # b'\x1b[1;5D'
```

`scroll_keys(lines)` returns the arrow keys that scroll a full-screen program. Negative
numbers mean up. The result is empty on the main screen, or if the program turned off mode
`?1007`. If the program asked for the mouse, use `mouse_report()` instead.

```python
term.write(b'\x1b[?1049h')   # the program shows the alternate screen
term.scroll_keys(-2)         # b'\x1b[A\x1b[A'
```

`paste(text)` returns the bytes that send pasted text to the program. Send them unchanged,
too. Control characters except tab and line breaks are removed, `\r\n` becomes one line
break, and the text is marked if the program turned on bracketed paste. The result is
empty if no text is left.

```python
term.write(b'\x1b[?2004h')   # the program asks for marked pastes
term.paste('ls\n')           # b'\x1b[200~ls\n\x1b[201~'
```

## See Also

- [Getting started](getting-started.md): installation and SSH setup
- [Architecture](architecture.md): how these classes work together
