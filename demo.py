
import argparse
import asyncio
import functools
import logging
import signal
import sys
from pathlib import Path
from typing import Optional

import qasync
from qasync import QEventLoop, asyncClose, asyncSlot

from qtpy import API_NAME, QtGui, QtCore, QtWidgets

from aqterm.terminal import TerminalWidget
from aqterm.schemes import ColorScheme

logger = logging.getLogger(__name__)

ICON = Path(__file__).with_name("aqterm.svg")


async def create_session(ssh_host):
    """Open a shell on an SSH host, or on this computer if ssh_host is None."""
    # Import only what is needed. Local shells do not work on Windows, but SSH does.
    if ssh_host is None:
        from aqterm.shellsession import ShellClientSession
        logger.debug("Opening a local shell")
        return await ShellClientSession.create_session()

    from aqterm.asyncsshsession import SSHClientSession
    logger.debug("Opening a shell over SSH")
    return await SSHClientSession.create_session(host=ssh_host)


class MainWindow(QtWidgets.QMainWindow):

    def __init__(self, parent=None, ssh_host=None):
        super().__init__(parent)

        self.setWindowIcon(QtGui.QIcon(str(ICON)))

        self.terminals = TabbedTerminal(self, ssh_host)
        self.setCentralWidget(self.terminals)

        menu = self.menuBar().addMenu("&Options")

        schema_menu = menu.addMenu("Color Schema")
        action_group = QtGui.QActionGroup(self)
        action_group.setExclusionPolicy(QtGui.QActionGroup.ExclusionPolicy.Exclusive)
        for name, path in ColorScheme.list_schemes():
            action = action_group.addAction(name)
            action.setCheckable(True)
            action.triggered.connect(functools.partial(self.terminals.set_scheme, name, path))
            schema_menu.addAction(action)

        self.font_action = QtWidgets.QAction("Font")
        self.font_action.triggered.connect(self.selectFont)
        menu.addAction(self.font_action)


    def selectFont(self):

        dialog = QtWidgets.QFontDialog()
        font, ok = dialog.getFont(self.font(), self, "Select Font",
                                  QtWidgets.QFontDialog.FontDialogOption.MonospacedFonts)
        if API_NAME in ["PySide2", "PySide6"]:
            ok, font = font, ok

        if ok:
            self.terminals.currentWidget().setFont(font)



class TabbedTerminal(QtWidgets.QTabWidget):

    def __init__(self, parent=None, ssh_host=None):
        super(TabbedTerminal, self).__init__(parent)

        self._ssh_host = ssh_host

        self.setWindowTitle("Terminal")
        self.setTabPosition(QtWidgets.QTabWidget.TabPosition.South)
        self.setTabsClosable(True)
        self.setMovable(True)

        self.tabCloseRequested[int].connect(self.on_tabCloseRequested)
        self.currentChanged[int].connect(self.on_currentChanged)

        self._new_button = QtWidgets.QPushButton(self)
        self._new_button.setText("New")
        self._new_button.clicked.connect(self.createNewTerminal)
        self.setCornerWidget(self._new_button)

        self.color_schema = None


    def set_scheme(self, name, path):

        self.color_schema = ColorScheme.load_schema(path)
        self.currentWidget().setColorScheme(self.color_schema)


    def closeEvent(self, event):
        for idx in range(self.count()):
            self.widget(idx).close()


    def on_tabCloseRequested(self, idx):
        term = self.widget(idx)
        term.stop()


    def on_currentChanged(self, idx):
        term = self.widget(idx)
        self._update_title(term)


    def _update_title(self, term):
        if term is None:
            self.setWindowTitle("Terminal")
            return
        idx = self.indexOf(term)
        title = "Terminal"
        self.setTabText(idx, title)
        self.setWindowTitle(title)


    @asyncSlot()
    async def createNewTerminal(self):
        await self.open_terminal()


    async def open_terminal(self):
        """
        Create session
        """
        session = await create_session(self._ssh_host)
        term = TerminalWidget(session, parent = self)
        if self.color_schema:
            term.setColorScheme(self.color_schema)
        self.addTab(term, "Terminal")
        # Do not remember the tab index: it changes when other tabs are closed or moved
        term.sessionClosed.connect(functools.partial(self.on_sessionClosed, term))
        self.setCurrentWidget(term)
        term.setFocus()


    def on_sessionClosed(self, term):
        """
        Terminal session closed
        """
        idx = self.indexOf(term)
        logger.debug("Session closed, removing tab %d of %d", idx, self.count())
        self.removeTab(idx)



def parse_args():
    """Return the options of the demo, and the arguments for Qt."""
    parser = argparse.ArgumentParser(
        description="Terminal demo. Other options, such as -platform, are passed to Qt.",
        allow_abbrev=False)
    parser.add_argument('--ssh', metavar='HOST',
                        help="open shells on this host instead of on this computer")
    options, qt_args = parser.parse_known_args()
    return options, [sys.argv[0], *qt_args]


def create_application(argv):
    # Without its own ID, Qt uses the name of the executable, such as "python3". The task
    # manager can then show the icon of another program that uses this name.
    QtGui.QGuiApplication.setDesktopFileName("aqterm-demo")
    return QtWidgets.QApplication(argv)


def main():

    options, qt_args = parse_args()
    app = create_application(qt_args)

    app_close_event = asyncio.Event()
    app.aboutToQuit.connect(app_close_event.set)

    win = MainWindow(ssh_host=options.ssh)
    win.resize(800, 600)
    win.show()

    def on_interrupt():
        logger.debug("Received SIGINT, closing the demo")
        app.quit()

    def on_connected(task):
        if not task.cancelled() and task.exception() is not None:
            app_close_event.set()

    async def async_main():
        # Python handles signals only while it runs Python code, and an idle Qt event loop
        # runs none. This handler wakes the loop, so Ctrl+C in the console works at once.
        try:
            asyncio.get_running_loop().add_signal_handler(signal.SIGINT, on_interrupt)
        except NotImplementedError:
            logger.debug("This platform does not support signal handlers")
        # The user may close the demo before the connection is ready, so do not wait for it.
        # Wait only for the event: after quit(), qasync processes Qt events just once more.
        # A slot does not return its task since qasync 0.29, so call the coroutine directly.
        connecting = asyncio.ensure_future(win.terminals.open_terminal())
        connecting.add_done_callback(on_connected)
        await app_close_event.wait()
        if connecting.done():
            # Report a failed connection
            connecting.result()

    # for 3.11 or older use qasync.run instead of asyncio.run
    qasync.run(async_main())
    #asyncio.run(async_main(), loop_factory=QEventLoop)



if __name__ == "__main__":
    #import cProfile
    #import pyinstrument

    #with pyinstrument.profile():
    #with cProfile.Profile() as pr:
    main()
        #pr.print_stats()
