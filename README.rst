aqterm
======

**A terminal emulator widget for PyQt and PySide applications.**

aqterm adds an interactive terminal to your Qt application. It includes a VT100-style
terminal engine, a widget that displays it, and session classes that connect it to a shell
on your computer or on an SSH host. It is based on
`pmxterm <https://github.com/diegomvh/pmxterm>`_.

.. PyPI shows only images with a full address

.. image:: https://raw.githubusercontent.com/termim/aqterm/main/docs/images/demo-mc.png
   :alt: The demo with Midnight Commander, which shows / on the left and /etc on the right

Installation
------------

aqterm needs Python 3.10 or later::

    pip install aqterm

This installs PyQt6. To install PySide6 as well::

    pip install "aqterm[pyside]"

PyQt6 is still used by default then. To use PySide6, set the environment variable
``QT_API`` to ``pyside6``.

Features
--------

- Works with PyQt6 and PySide6 through `QtPy <https://github.com/spyder-ide/qtpy>`_
- Local shells on Linux and other systems with POSIX terminals
- SSH sessions through `asyncssh <https://asyncssh.readthedocs.io>`_
- Scrollback, text selection, copy and paste, and font zoom
- 24-bit colors, mouse support for programs, and bracketed paste
- Seven built-in color schemes, and support for your own
- A terminal engine that can be used without Qt

Example
-------

This program opens a window with ``bash`` on your computer. It does not work on Windows.

.. code-block:: python

    import asyncio
    import sys

    import qasync
    from qtpy import QtWidgets

    from aqterm.shellsession import ShellClientSession
    from aqterm.terminal import TerminalWidget


    def main():
        app = QtWidgets.QApplication(sys.argv)
        window = QtWidgets.QMainWindow()
        window.resize(800, 600)
        window.show()

        async def run():
            closed = asyncio.Event()
            app.aboutToQuit.connect(closed.set)
            session = await ShellClientSession.create_session()
            window.setCentralWidget(TerminalWidget(session, parent=window))
            await closed.wait()

        qasync.run(run())


    if __name__ == '__main__':
        main()

To open a shell on another computer, use ``SSHClientSession`` from
``aqterm.asyncsshsession`` with ``create_session(host='example.org')``. The host must
accept your SSH key and be listed in your ``known_hosts`` file.

For a larger example with tabs and menus, see ``demo.py`` in the repository.

Documentation
-------------

- `Getting started <https://github.com/termim/aqterm/blob/main/docs/getting-started.md>`_:
  installation, the demo, and SSH setup
- `API and shortcuts <https://github.com/termim/aqterm/blob/main/docs/api.md>`_: classes,
  signals, color schemes, and keyboard shortcuts
- `Terminal support <https://github.com/termim/aqterm/blob/main/docs/terminal-support.md>`_:
  supported escape sequences and known limitations
- `Architecture <https://github.com/termim/aqterm/blob/main/docs/architecture.md>`_: how
  the code is organized, for contributors

Development
-----------

Run ``make help`` in a source checkout to list the available commands.

License
-------

Eclipse Public License 2.0, or GNU General Public License 2.0 or later. See ``LICENSE``
and ``COPYRIGHT``.
