"""A FileStateStore that is open when the process forks loses nothing."""

from __future__ import annotations

import os
import subprocess
import sys
import threading

import pytest

from ux_channel.host.stores import FileStateStore

needs_fork = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")


def _run(script: str, path) -> list[str]:
    done = subprocess.run(
        [sys.executable, "-c", script, str(path)], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.split()


def test_the_file_is_closed_while_the_process_forks(tmp_path) -> None:
    store = FileStateStore(tmp_path / "s.db")
    store.set("n", 1)
    for child in (False, True):
        store._before_fork()
        assert store._conn is None
        store._after_fork(child=child)
        assert store.incr("n") == 2 + child
        in_time = []
        thread = threading.Thread(target=lambda: in_time.append(store.get("n")), daemon=True)
        thread.start()  # the lock is free again
        thread.join(30)
        assert in_time == [2 + child]
    store.close()
    store._before_fork()
    store._after_fork()
    assert store._conn is None  # a closed store stays closed


@needs_fork
def test_two_forked_writers_lose_nothing_after_the_parent_closed(tmp_path) -> None:
    script = """
import os, sys
from ux_channel.host.stores import FileStateStore

store = FileStateStore(sys.argv[1])
store.set("n", 0)
wait, go = os.pipe()
children = []
for _ in range(2):
    child = os.fork()
    if child == 0:
        os.read(wait, 1)
        for _ in range(50):
            store.incr("n")
        os._exit(0)
    children.append(child)
store.close()  # as far as SQLite could tell, the last one: it deleted the log
os.write(go, b"..")
print(*(os.waitpid(child, 0)[1] for child in children))
print(FileStateStore(sys.argv[1]).get("n"))
"""
    assert _run(script, tmp_path / "s.db") == ["0", "0", "100"]


@needs_fork
def test_a_fork_while_another_thread_writes_does_not_block_the_child(tmp_path) -> None:
    script = """
import os, signal, sys, threading
from ux_channel.host.stores import FileStateStore

store = FileStateStore(sys.argv[1])
inside = threading.Event()

def slow(value):
    inside.set()
    threading.Event().wait(0.3)  # the fork comes now
    return 1

writer = threading.Thread(target=store.change, args=("n", slow))
writer.start()
inside.wait(30)
child = os.fork()
if child == 0:
    signal.alarm(30)  # ends a child that waits for ever
    store.incr("n")
    os._exit(0)
writer.join()
print(os.waitpid(child, 0)[1], store.get("n"))
"""
    assert _run(script, tmp_path / "s.db") == ["0", "2"]
