[← API and Shortcuts](api.md) · [Back to README](../README.rst) · [Architecture →](architecture.md)

# Terminal Support

Programs control a terminal by sending escape sequences. This page lists what aqterm
understands. It ignores sequences it does not know.

## Supported

| Area              | Sequences                                                                 |
|-------------------|---------------------------------------------------------------------------|
| Cursor movement   | CUU, CUD, CUF, CUB, CNL, CPL, CHA, CUP, HVP, HPA, HPR, VPA, VPR, CHT, CBT |
| Save and restore  | DECSC, DECRC, SCP, RCP                                                    |
| Erase             | ED, EL, ECH                                                               |
| Insert and delete | ICH, DCH, IL, DL, REP                                                     |
| Scrolling         | SU, SD, IND, RI, NEL, DECSTBM (scroll region)                             |
| Tabs              | HT, HTS, TBC                                                              |
| Reports           | DA, DSR, DECREQTPARM                                                      |
| Reset             | RIS, DECSTR                                                               |
| Character sets    | G0 and G1, SO, SI                                                         |

## Text attributes

| Attribute          | SGR codes                                         |
|--------------------|---------------------------------------------------|
| Reset              | 0                                                 |
| Bold               | 1                                                 |
| Underline          | 4, off: 24                                        |
| Inverse            | 7, off: 27                                        |
| Eight basic colors | 30-37, 40-47, defaults: 39 and 49                 |
| Bright colors      | 90-97, 100-107                                    |
| 256 colors         | `38;5;n` and `48;5;n`, also `38:5:n`              |
| 24-bit colors      | `38;2;r;g;b` and `48;2;r;g;b`, also `38:2::r:g:b` |

The bright colors, which are also the numbers 8-15 of the 256 colors, are the intense
colors of the color scheme. Bold text shows the eight basic foreground colors as intense
too.

24-bit colors, also called true color, are shown exactly as sent. The color scheme and
bold do not change them. In the form with colons, the color space between `2` and the red
value is ignored, and can also be left out: `38:2:r:g:b`. A color with missing numbers, or
with a number above 255, is ignored.

Programs use 24-bit colors if the variable `COLORTERM` is `truecolor`. Local shells get it
[automatically](api.md#shellclientsession), but [SSH hosts](api.md#sshclientsession) do
not.

## Background color of erased cells

Erased cells, inserted blank cells, and new rows from scrolling get the current background
color, but no other attribute. If text wraps on the last row and scrolls the screen, the
new row gets the default colors, and only the text itself has the color.

On a resize, a background color that reaches the right edge fills the row in the new width
too. Color that ends before the right edge is part of the text and keeps its size.

The default terminal type, `xterm-256color`, announces this feature. The older type
`xterm-color` does not, so programs that use its terminfo entry reset their colors before
they erase.

## Modes

| Mode    | Meaning                                            |
|---------|----------------------------------------------------|
| `4`     | Insert mode                                        |
| `20`    | Line feed / new line mode                          |
| `?1`    | Application cursor keys                            |
| `?3`    | 80 / 132 columns, if `?40` is set                  |
| `?6`    | Origin mode                                        |
| `?7`    | Automatic line wrap                                |
| `?47`   | Alternate screen                                   |
| `?67`   | Backspace key sends BS                             |
| `?1000` | Report mouse buttons and the wheel                 |
| `?1002` | Report mouse buttons, the wheel, and drags         |
| `?1003` | Report mouse buttons, the wheel, and all movement  |
| `?1006` | SGR format for mouse reports, without a size limit |
| `?1007` | Wheel sends arrow keys on the alternate screen     |
| `?1049` | Blank alternate screen, with a saved cursor        |
| `?2004` | Bracketed paste: mark pasted text                  |

The engine also records `?5` (inverse screen) and `?25` (cursor visibility), but the
widget does not use them yet.

`?47` only switches the screen. `?1049` also saves the cursor like DECSC and clears the
alternate screen. When it is turned off, the alternate screen is cleared again, the main
screen comes back, and the cursor is restored like DECRC, with its colors, character set,
origin mode, and automatic wrap. Programs that use the terminfo entry of the default
terminal type, `xterm-256color`, use `?1049`. With `xterm-color`, they use `?47`.

Without `?1006`, mouse reports use the legacy format. The last of `?1000`, `?1002`, and
`?1003` that was turned on applies, and turning any of them off stops the reports. A reset
also stops them. Drags and other movement are reported once for each new cell.
Applications can turn this off with [`mouse_reporting`](api.md#terminalwidget).

`?1007` is on by default, so that the wheel also works in full-screen programs that do not
ask for the mouse. A reset turns it on again. Each wheel step sends three Up or Down keys.
Applications can turn this off with [`alternate_scroll`](api.md#terminalwidget).

With `?2004`, pasted text is sent between `ESC [200~` and `ESC [201~`, so that programs
can tell it from typed text. A reset turns this off. With and without this mode, control
characters except tab and line breaks are removed from pasted text, and `\r\n` is sent as
one line break.

## Known limitations

These were checked against the code on 2026-12-26.

**Programs may behave unexpectedly:**

- The alternate screen mode `?1047`, and `?1048`, which only saves the cursor, are not
  supported.
- The size is limited to 1024 columns and 1024 rows.

**Resizing keeps the text and wraps it at the new width, with these exceptions:**

- The line with the cursor is not wrapped again, because the shell redraws it. In a
  narrower window, text cut from this line can be lost. This includes output without a
  final newline before the prompt.
- Full-screen programs are not wrapped again. They redraw their screen themselves.
- In a narrower window, the text needs more lines, so the oldest scrollback lines can be
  dropped.
- If the text of a line exactly fills its last row in a new width, the background color
  after the text is lost, and does not come back in another width.
- If the width changes back before the shell has reacted to the first change, the shell
  can overwrite output above a long typed command.

Applications can turn this off with [`keep_text_on_resize`](api.md#terminalwidget).
Resizing then clears the screen until the program redraws it.

**Display:**

- The underline color (58) is ignored. Underlines have the color of the text.
- Bold cannot be turned off with code 22; only a full reset works.
- Some text is invisible in the Solarized schemes, because its color is the same as the
  background: bright black (90) in Solarized Dark, and bright white (97) in Solarized
  Light.
- Italic, faint, blinking, and strikethrough text is shown as normal text.
- Hidden text (code 8) is also shown as normal text, so it does not protect secrets.
  Password prompts are not affected if they print nothing, as most do.
- Emoji and other characters above U+FFFF are not shown.
- Wide characters, such as Chinese or Japanese, may overlap or be misaligned.
- Window titles set by programs are ignored.
- Changes of the color palette by programs are ignored.
- Programs such as `clear` cannot clear the scrollback.

**Input:**

- Alt is not sent to programs: Alt+F arrives as `f`. Press Esc and then the key instead.
- Ctrl, Shift, and Alt are not sent with special keys, such as the arrow and function
  keys: Ctrl+Left arrives as Left. Only Shift+Tab is different from Tab.
- The horizontal wheel and extra mouse buttons are not sent to programs.
- The legacy mouse format cannot express positions past column or row 223. Clicks there
  are not sent, and drags and movement without a button stop at 223.
- In rows with wide characters, a mouse report can have the wrong column.

## See Also

- [API and shortcuts](api.md): keyboard shortcuts and the engine API
- [Architecture](architecture.md): where to add support for a sequence
