
import asyncio
import logging
from typing import Optional

import asyncssh
from qtpy import QtCore

logger = logging.getLogger(__name__)


class SSHClientSession(QtCore.QObject, asyncssh.SSHClientSession):

    dataReceived = QtCore.Signal(object)
    sessionClosed = QtCore.Signal(object)
    sendData = QtCore.Signal(object)

    def __init__(self, **kw):
        super().__init__(**kw)

        self._conn = None
        self.sendData.connect(self.write)


    @classmethod
    async def create_session(cls, host=None, program=None, term_type=None, term_size=None):

        try:
            conn = await asyncssh.connect(host)
        except Exception as exc:
            logger.error('SSH connection failed: %s', exc)
            raise
        logger.debug('SSH connection opened')
        try:
            chan, session = await conn.create_session(
                                        cls,
                                        program or '/usr/bin/bash',
                                        term_type=term_type or 'xterm-color',
                                        term_size=term_size or (80, 24),
                                        encoding=None,
                                        )
        except BaseException as exc:
            # Also close the connection if the task is cancelled
            logger.error('SSH session failed to open: %r', exc)
            conn.close()
            raise
        logger.debug('SSH session opened')
        session._conn = conn
        return session


    def connection_made(self, chan: asyncssh.SSHTCPChannel) -> None:
        self._chan = chan

    def data_received(self, data: str, datatype: asyncssh.DataType) -> None:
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

    def write(self, data):
        try:
            self._chan.write(data)
        except BrokenPipeError:
            # The channel is closing, but the session has not reported it yet
            logger.debug("SSH channel is closing, dropped %d bytes", len(data))

    def resize(self, width: int, height: int, pixwidth: int = 0, pixheight: int = 0):
        self._chan.change_terminal_size(width, height, pixwidth, pixheight)

    def close(self) -> None:
        self._chan.close()
