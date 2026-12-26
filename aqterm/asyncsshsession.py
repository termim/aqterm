
import logging
from typing import Optional, cast

import asyncssh
from qtpy import QtCore

logger = logging.getLogger(__name__)


class SSHClientSession(QtCore.QObject, asyncssh.SSHClientSession):

    dataReceived = QtCore.Signal(object)
    sessionClosed = QtCore.Signal(object)
    sendData = QtCore.Signal(object)

    # The host can send this many bytes before the widget has processed them. All of them
    # still appear after Ctrl+C, so the window is much smaller than the default of 2 MiB.
    WINDOW_SIZE = 128 * 1024

    def __init__(self, **kw) -> None:
        super().__init__(**kw)

        self._conn: Optional[asyncssh.SSHClientConnection] = None
        self.sendData.connect(self.write)


    @classmethod
    async def create_session(cls, host: Optional[str] = None, program: Optional[str] = None,
                             term_type: Optional[str] = None,
                             term_size: Optional[tuple[int, int]] = None) -> "SSHClientSession":

        term_type = term_type or 'xterm-256color'
        try:
            conn = await asyncssh.connect(host)
        except Exception as exc:
            logger.error('SSH connection failed: %s', exc)
            raise
        logger.debug('SSH connection opened')
        try:
            chan, ssh_session = await conn.create_session(
                                        cls,
                                        program or '/usr/bin/bash',
                                        term_type=term_type,
                                        term_size=term_size or (80, 24),
                                        encoding=None,
                                        window=cls.WINDOW_SIZE,
                                        )
        except BaseException as exc:
            # Also close the connection if the task is cancelled
            logger.error('SSH session failed to open: %r', exc)
            conn.close()
            raise
        logger.debug('SSH session opened, terminal type %s', term_type)
        session = cast("SSHClientSession", ssh_session)
        session._conn = conn
        return session


    def connection_made(self, chan: asyncssh.SSHClientChannel) -> None:
        self._chan = chan

    def data_received(self, data: bytes, datatype: asyncssh.DataType) -> None:
        #print(f"{data=} {datatype=}")
        self.dataReceived.emit(data)

    def connection_lost(self, exc: Optional[Exception]) -> None:
        if exc:
            logger.error('SSH session error: %s', exc)
        logger.debug('SSH session closed')
        # If the server refuses the session, there is no connection to close here yet
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        self.sessionClosed.emit(exc)

    def write(self, data: bytes) -> None:
        try:
            self._chan.write(data)
        except BrokenPipeError:
            # The channel is closing, but the session has not reported it yet
            logger.debug("SSH channel is closing, dropped %d bytes", len(data))

    def resize(self, width: int, height: int, pixwidth: int = 0, pixheight: int = 0) -> None:
        self._chan.change_terminal_size(width, height, pixwidth, pixheight)

    def pause_reading(self) -> None:
        """Stop sending dataReceived until resume_reading() is called."""
        self._chan.pause_reading()

    def resume_reading(self) -> None:
        """Send dataReceived again. Waiting data is sent before this method returns."""
        self._chan.resume_reading()

    def close(self) -> None:
        self._chan.close()
