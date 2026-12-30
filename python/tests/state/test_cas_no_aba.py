"""An ``edit`` slot never commits over a key that was deleted and set again.

Versions come from one store-wide sequence, so delete + set cannot bring a
key back to a version a stale slot still holds.
"""

from __future__ import annotations

import sqlite3

import pytest

from ux_channel.devtools.ticket_revoke import StateRevocationStore
from ux_channel.host.stores import FileStateStore, MemoryStateStore, StateConflict


@pytest.fixture(params=["memory", "file"])
def store(request, tmp_path):
    if request.param == "memory":
        yield MemoryStateStore()
        return
    st = FileStateStore(tmp_path / "s.sqlite")
    yield st
    st.close()


def test_stale_edit_after_delete_and_set_conflicts(store):
    store.set("k", "A")
    slot = store.edit("k")
    slot.value = "stale"
    store.delete("k")
    store.set("k", "B")
    with pytest.raises(StateConflict):
        slot.__exit__(None, None, None)
    assert store.get("k") == "B"


def test_stale_edit_after_clear_and_set_conflicts(store):
    store.set("k", "A")
    slot = store.edit("k")
    slot.value = "stale"
    store.clear()
    store.change("k", lambda _: "B")
    with pytest.raises(StateConflict):
        slot.__exit__(None, None, None)
    assert store.get("k") == "B"


def test_clear_keeps_the_security_records(store):
    store.set("k", "A")
    store.set("other", 1, ttl_s=60)
    StateRevocationStore(store).revoke("id")
    store.clear()
    assert store.keys() == ["sec/revoked/id"]


def test_file_stale_edit_conflicts_across_connections(tmp_path):
    path = tmp_path / "s.sqlite"
    editor, other = FileStateStore(path), FileStateStore(path)
    try:
        editor.set("k", "A")
        slot = editor.edit("k")
        slot.value = "stale"
        other.delete("k")
        other.set("k", "B")
        with pytest.raises(StateConflict):
            slot.__exit__(None, None, None)
        assert editor.get("k") == "B"
    finally:
        editor.close()
        other.close()


def test_file_sequence_starts_above_existing_versions(tmp_path):
    """A file written before the sequence table keeps its versions monotonic."""
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY NOT NULL, v TEXT NOT NULL, ver INTEGER NOT NULL)")
    conn.execute("INSERT INTO kv VALUES ('k', '\"A\"', 7)")
    conn.commit()
    conn.close()
    st = FileStateStore(path)
    try:
        slot = st.edit("k")
        slot.value = "edited"
        st.set("other", 1)
        slot.__exit__(None, None, None)
        assert st.get("k") == "edited"
        stale = st.edit("k")
        st.delete("k")
        st.set("k", "B")
        with pytest.raises(StateConflict):
            stale.__exit__(None, None, None)
    finally:
        st.close()


def test_file_store_recovers_after_a_failed_commit(tmp_path):
    """A COMMIT that fails rolls back, so the next write still works."""
    st = FileStateStore(tmp_path / "s.sqlite")
    real = st._conn
    failed: list[str] = []

    class _CommitFailsOnce:
        in_transaction = False

        def execute(self, sql, *args):
            if sql == "COMMIT" and not failed:
                failed.append(sql)
                raise sqlite3.OperationalError("database or disk is full")
            return real.execute(sql, *args)

    st._conn = _CommitFailsOnce()
    try:
        with pytest.raises(sqlite3.OperationalError):
            st.set("k", "A")
        st.set("k", "B")
        assert st.get("k") == "B"
    finally:
        st._conn = real
        st.close()


def test_file_store_writes_without_returning(tmp_path):
    """Writes work on SQLite older than 3.35, which has no ``RETURNING``."""
    st = FileStateStore(tmp_path / "s.sqlite")
    real = st._conn

    class _NoReturning:
        in_transaction = False

        def execute(self, sql, *args):
            if "RETURNING" in sql.upper():
                raise sqlite3.OperationalError('near "RETURNING": syntax error')
            return real.execute(sql, *args)

    st._conn = _NoReturning()
    try:
        st.set("k", "A")
        st.change("k", lambda _: "B")
        assert st.get("k") == "B"
    finally:
        st._conn = real
        st.close()


def test_file_reopen_reseeds_a_rolled_back_sequence(tmp_path):
    """A sequence row behind kv (restored file, older writer) is reseeded on open."""
    path = tmp_path / "s.sqlite"
    editor = FileStateStore(path)
    other = None
    try:
        editor.set("k", "A")
        slot = editor.edit("k")
        slot.value = "stale"
        conn = sqlite3.connect(path)
        conn.execute("UPDATE kv_seq SET n = 0")
        conn.commit()
        conn.close()
        other = FileStateStore(path)
        other.delete("k")
        other.set("k", "B")
        with pytest.raises(StateConflict):
            slot.__exit__(None, None, None)
        assert editor.get("k") == "B"
    finally:
        editor.close()
        if other is not None:
            other.close()
