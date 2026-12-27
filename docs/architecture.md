[← Terminal Support](terminal-support.md) · [Back to README](../README.md)

# Architecture

This page is for contributors. aqterm is a small, flat package in which each module has
one job.

## Modules

| Module               | Responsibility                                           | Uses Qt      |
|----------------------|----------------------------------------------------------|--------------|
| `asyncsshsession.py` | Runs a shell over SSH and passes bytes through signals   | Signals only |
| `shellsession.py`    | Runs a local program and passes bytes through signals    | Yes          |
| `vt100.py`           | Parses bytes, stores screen and history, translates keys | No           |
| `terminal.py`        | Paints the screen, handles input, history, and selection | Yes          |
| `schemes.py`         | Loads color schemes and looks up colors                  | Colors only  |
| `colortrans.py`      | Provides the 256-color table                             | No           |
| `constants.py`       | Defines text attribute flags and the encoding            | No           |

The engine in `vt100.py` must stay independent of Qt, and session classes must not
interpret terminal output. Import Qt through `qtpy`, so that PyQt6 and PySide6 both work.

## Classes of the engine

`vt100.py` has three classes. Each one extends the class above it in this table:

| Class      | Responsibility                                                              |
|------------|-----------------------------------------------------------------------------|
| `_Parser`  | Decodes UTF-8, and finds the characters and sequences in the output         |
| `_Screen`  | Stores cells, cursor, modes, and scrollback, and has the sequence handlers  |
| `Terminal` | Has the public methods, and turns keys, mouse events, and pastes into bytes |

`_Parser` does not know what a sequence means. It calls `_print()` for a character,
`_execute()` for a control character, and `_dispatch_esc()` or `_dispatch_csi()` for a
sequence. `_Screen` defines these four methods. Apart from them, no class calls methods of
a class that extends it.

Of these classes, only `Terminal` is public. All methods with a leading underscore can
change at any time.

## Data flow

```text
Output:  shell -> SSH -> SSHClientSession.dataReceived, or
         shell -> local terminal -> ShellClientSession.dataReceived
         -> TerminalWidget.on_dataReceived, which adds the bytes to a queue

         For at most 8 ms at a time:
         -> Terminal.write(bytes)    parse and update the screen
         -> Terminal.read()          get replies, and write them to the session

         At most once every 16 ms:
         -> Terminal.take_history()  get lines that scrolled off the main screen
         -> Terminal.dump()          get styled lines
         -> repaint

Input:   key press, or text from the application
         -> TerminalWidget.send(text) or send_text(text)
         -> Terminal.pipe(text)      translate special key codes, encode the text
         -> session.write(bytes) -> SSH or local terminal -> shell

         Arrows, function keys, and similar, with Shift, Alt, or Ctrl:
         -> Terminal.special_key(code, modifiers)  get the key as bytes
         -> session.write(bytes) -> SSH or local terminal -> shell

         Other keys with Alt, unless Alt only types another character:
         -> Terminal.pipe(text)      the widget puts ESC before the bytes
         -> session.write(bytes) -> SSH or local terminal -> shell

Paste:   Ctrl+Shift+V or middle-click
         -> Terminal.paste(text)     remove control characters, mark and encode the text
         -> session.write(bytes) -> SSH or local terminal -> shell

Mouse:   click, drag, wheel, or movement without a button, if the program asked for it
         -> Terminal.mouse_report(...)  encode the event as bytes
         -> session.write(bytes) -> SSH or local terminal -> shell

Wheel:   on the alternate screen, if the program did not ask for the mouse
         -> Terminal.scroll_keys(lines)  get arrow keys as bytes
         -> session.write(bytes) -> SSH or local terminal -> shell
```

Pasted text does not go through `Terminal.pipe()`, because `pipe()` would treat `~` as the
start of a special key. The engine knows whether the program wants pasted text to be
marked.

Mouse reports do not go through `Terminal.pipe()`, because its UTF-8 encoding would change
the bytes of the legacy format. The engine knows which events the program wants, and the
widget decides whether the user or the program gets the mouse. The same rules apply to
arrow keys from the wheel.

The engine keeps the lines that scrolled off the main screen, because it needs them to
wrap the text when the size changes. The widget has its own copy in the format that it
paints. After a resize, it replaces this copy with `Terminal.history()`.

A block of data can end anywhere, even inside a character or an escape sequence. The
engine therefore keeps its state between calls to `write()`.

The first output is processed at once. Anything that arrives after that, or does not fit
into the 8 ms, waits until Qt has handled other events, such as key presses. This matters
because a session can send many small chunks in one call. While more than 32 KiB
are waiting, the widget pauses the session. `SSHClientSession` also uses a small SSH
window of 128 KiB, because everything that has already arrived still appears after Ctrl+C.

`ShellClientSession` needs only the Qt event loop. Qt reports when the terminal has output
or can take more input. The end of the shell is noticed when the terminal has no more
users, or through a process file descriptor on Linux. The second way is needed if a
background program keeps the terminal open. Other systems check for this four times a
second.

## Adding an escape sequence

1. Add a method to `_Screen`, such as `_csi_ECH`, named after the standard abbreviation.
2. Register it in the `CSI_HANDLERS` or `ESC_HANDLERS` table.
3. Handle missing parameters, and keep positions inside the screen.
4. Add a test to `tests/test_vt100.py`. Changes of the parser itself belong in
   `tests/test_vt100_parser.py`.
5. Update [Terminal support](terminal-support.md).

## Development commands

| Command          | Description                                           |
|------------------|-------------------------------------------------------|
| `make install`   | Install aqterm in editable mode, with developer tools |
| `make demo`      | Run the demo application                              |
| `make smoke`     | Check that aqterm imports with PyQt6 and PySide6      |
| `make typecheck` | Run mypy                                              |
| `make test`      | Run the tests with PyQt6 and PySide6                  |
| `make check`     | Run the import check, mypy, and the tests             |
| `make build`     | Build the wheel and source archive in `dist/`         |
| `make clean`     | Remove build output and caches                        |

The tests are in `tests/`. They need no display and no SSH setup. GitHub Actions builds
the package, checks that it imports, and runs mypy and the tests on every push to `main`
and on every pull request.

## Making a release

1. Set the new version in `pyproject.toml`. It needs three numbers, such as `1.0.1`.
2. Commit it and push `main`. Wait until the CI workflow passes on GitHub.
3. Tag this commit with `v` and the version, and push the tag:

   ```sh
   git tag v1.0.1
   git push origin v1.0.1
   ```

GitHub runs the tests again, publishes the package to PyPI, and then creates a GitHub
release with the commits since the previous version. Nothing is published if a test fails
or if the tag does not match the version. PyPI never accepts the same version twice, so a
published mistake needs a new version.

If only the GitHub release fails, use "Re-run failed jobs" on the page of the run. Running
all jobs again fails at the upload, because PyPI already has the files.

## See Also

- [Terminal support](terminal-support.md): supported sequences and known limitations
- [API and shortcuts](api.md): the public classes
