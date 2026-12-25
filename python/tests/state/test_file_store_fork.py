"""A FileStateStore that is open when the process forks loses nothing."""

from __future__ import annotations

import os
import sqlite3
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
        conn = store._conn
        store._before_fork()
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")
        store._after_fork(child=child)
        assert store.incr("n") == 2 + child
        in_time = []
        thread = threading.Thread(target=lambda: in_time.append(store.get("n")), daemon=True)
        thread.start()  # the lock is free again
        thread.join(30)
        assert in_time == [2 + child]
    store._before_fork()
    store._after_fork()
    store.close()
    store._before_fork()
    store._after_fork()
    assert store._conn is None  # a closed store stays closed


@pytest.mark.parametrize("child", [False, True])
def test_a_memory_store_keeps_its_values_in_a_fork(child) -> None:
    store = FileStateStore(":memory:")
    store.set("n", 7)
    store._before_fork()
    store._after_fork(child=child)
    assert store.incr("n") == 8
    store.close()


def test_a_relative_path_is_the_same_file_after_chdir_and_a_fork(tmp_path, monkeypatch) -> None:
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path)
    store = FileStateStore("s.db")
    store.set("n", 7)
    monkeypatch.chdir(tmp_path / "elsewhere")
    store._before_fork()
    store._after_fork()
    assert store.get("n") == 7
    assert list((tmp_path / "elsewhere").iterdir()) == []
    store.close()


def test_a_fork_does_not_wait_for_another_writer_and_a_failed_open_is_tried_again(
    tmp_path, monkeypatch
) -> None:
    store = FileStateStore(tmp_path / "s.db")
    store.set("n", 7)
    ran: list[str] = []
    store._conn.set_trace_callback(ran.append)
    real, opened = sqlite3.connect, []

    def locked_once(*args, **kwargs):
        opened.append(args)
        if len(opened) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", locked_once)
    store._before_fork()
    store._after_fork()
    assert ran[0] == "PRAGMA busy_timeout=0" and opened == []
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        store.get("n")
    assert store.get("n") == 7
    store.close()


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
