import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

# Run the demo with a fake session, so that it needs no SSH server
SCRIPT = '''
import asyncio
import signal
import sys

state, *paths = sys.argv[1:]
sys.path[:0] = paths
# The parent process may ignore Ctrl+C, and child processes inherit that
signal.signal(signal.SIGINT, signal.default_int_handler)

import demo
from conftest import FakeSession


async def create_session(**kw):
    print("ready", flush=True)
    if state == "connecting":
        # The server never answers
        await asyncio.Event().wait()
    return FakeSession()

demo.SSHClientSession.create_session = create_session
demo.main()
'''


@pytest.mark.skipif(sys.platform == 'win32', reason='needs POSIX signals')
@pytest.mark.parametrize('state', ['connected', 'connecting'])
def test_interrupt_closes_an_idle_demo(state):
    process = subprocess.Popen(
        [sys.executable, '-c', SCRIPT, state, str(ROOT), str(ROOT / 'tests')],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'})
    try:
        assert process.stdout.readline() == 'ready\n'
        # Let the demo become idle. While it is busy, Python handles signals anyway.
        time.sleep(0.5)
        process.send_signal(signal.SIGINT)
        errors = process.communicate(timeout=5)[1]
    finally:
        process.kill()
        process.communicate()
    assert 'Traceback' not in errors
    assert process.returncode == 0
