[Back to README](../README.rst) · [API and shortcuts →](api.md)

# Getting Started

## Requirements

- Python 3.10 or later
- A desktop environment that can run Qt 6 applications
- For local shells: Linux, or another system with POSIX terminals. aqterm is tested on
  Linux. Local shells do not work on Windows.
- For remote shells: an SSH server to connect to

## Install

```bash
pip install aqterm
```

PyQt6 is installed by default. To use PySide6, install the extra and set `QT_API`:

```bash
pip install "aqterm[pyside]"
export QT_API=pyside6
```

## Run the demo

The demo is in the source repository, not in the installed package:

```bash
git clone https://github.com/termim/aqterm.git
cd aqterm
make install
make demo
```

A window opens with `bash` in one terminal tab. Use **New** to open more tabs, and the
**Options** menu to change the color scheme or font.

`make install` uses the `.venv` environment if there is one. Otherwise it uses `python3`.

## Connect over SSH

This step is optional. The SSH session class uses your default SSH keys and
`~/.ssh/known_hosts`. It does not ask for passwords or for confirmation of new hosts.

Check that this command logs in without asking anything:

```bash
ssh example.org
```

If it asks you to confirm the host key, check the key and accept it once. If it asks for a
password, set up key-based login first.

Then run the demo from the source folder, with the same Python environment:

```bash
python demo.py --ssh example.org
```

## Add a terminal to your application

The README has a complete example. The important steps are:

1. Run a Qt event loop that supports `asyncio`, such as `qasync.run()`.
2. Open a session with `await ShellClientSession.create_session()`, or with
   `await SSHClientSession.create_session(host=...)` for a remote shell.
3. Create `TerminalWidget(session, parent=...)` right away, without another `await` in
   between. Otherwise the first output can be lost. A parent widget is required.
4. Connect to the widget's `sessionClosed` signal to react when the shell exits.

## Troubleshooting

| Problem                                            | What to check                                                    |
|----------------------------------------------------|------------------------------------------------------------------|
| `HostKeyNotVerifiable`                             | The host is not in `~/.ssh/known_hosts`. Connect once with `ssh` |
| `PermissionDenied`                                 | Key-based login is not working for this host                     |
| Connection refused                                 | No SSH server is running on the host                             |
| `'NoneType' object has no attribute 'setTabOrder'` | `TerminalWidget` was created without a parent                    |
| The shell does not start on an SSH host            | `/usr/bin/bash` may not exist on the host. Pass `program=`       |
| `FileNotFoundError` for a local shell              | `bash` is not installed, or `program` or `cwd` does not exist    |
| `No module named 'fcntl'`                          | Local shells do not work on Windows. Use SSH                     |
| `Error opening terminal: xterm-256color.`          | The host does not know this terminal type, see below             |
| Colors are less exact on an SSH host               | [`COLORTERM`](api.md#sshclientsession) is not set there          |

Some old or minimal hosts do not know the default terminal type, `xterm-256color`. `nano`
and `htop` then show the error above. Other programs use other words, for example `clear`:
"unknown terminal type". There are three solutions:

- Install the terminfo entry on the host. Run this command on your computer:

  ```bash
  infocmp -x xterm-256color | ssh example.org tic -x -
  ```

- Pass `term_type='xterm-color'` to `create_session()`.
- Type `export TERM=xterm-color` in the shell on that host. It lasts for that session. Use
  this in the demo, or after `ssh` in a local shell.

## See Also

- [API and shortcuts](api.md): classes, signals, and keyboard shortcuts
- [Terminal support](terminal-support.md): what the terminal can display
