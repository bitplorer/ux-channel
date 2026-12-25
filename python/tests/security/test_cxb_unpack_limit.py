"""Compressed client input is never unpacked past its limit (#179)."""

from __future__ import annotations

import base64
import struct
import tracemalloc
import zlib

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi.core import handle_action_asgi
from ux_channel.devtools.ticket_revoke import signed_ticket
from ux_channel.wire import cxb
from ux_channel.wire.negotiate import decode_http_body

SECRET = "cxb-limit-secret-key-32-bytes-min!"
LIMIT = 100_000
MB = 1_000_000


def sealed(value: bytes, table: bytes = b"\x00") -> bytes:
    """A document frame: string table bytes, then the value of its one key ``a``."""
    frame = b"CXB1\x03" + table + b"\x00\x00\x01\x01a" + value
    return frame + b"~CRC" + struct.pack(">I", zlib.crc32(frame[4:]))


def packed(frame: bytes) -> bytes:
    return b"CXBZ" + zlib.compress(frame)


def frame_of(size: int) -> bytes:
    """A valid Intent frame of exactly *size* bytes."""
    def plain(n):
        return zlib.decompress(cxb.encode_cxb_python({"action": "x", "a": bytes(n)})[4:])

    return plain(2 * size - len(plain(size)))


def peak(call):
    """What *call* returns, and the most memory it held at one time."""
    tracemalloc.start()
    try:
        return call(), tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("decode", [cxb.decode_cxb, cxb.decode_cxb_python])
def test_unpacking_stops_at_the_limit(decode, monkeypatch):
    monkeypatch.setattr(cxb, "MAX_BLOB", LIMIT)
    big = packed(frame_of(20 * MB))

    def refused():
        with pytest.raises(ValueError):
            decode(big)

    _, used = peak(refused)
    assert used < MB


def asgi_only(config):
    registry = Channel.boot(config=config).registry

    async def app(scope, receive, send):
        await handle_action_asgi(scope, receive, send, registry, config=config)

    return app


def on(app_class, host):
    def build(config):
        app = app_class()
        Channel.boot(app, host=host, config=config)
        return app

    return build


@pytest.mark.parametrize("build, path", [
    (on(FastAPI, "fastapi"), "/ux-channel/action"),
    (on(FastAPI, "fastapi"), "/ux-channel/batch"),
    (on(Starlette, "starlette"), "/ux-channel/action"),
    (asgi_only, "/"),
    (on(FastAPI, "fastapi"), "/ux-channel/whip/lobby"),
], ids=["fastapi action", "fastapi batch", "starlette action", "asgi action", "whip"])
def test_a_body_that_unpacks_past_the_request_limit_is_a_400(build, path):
    client = TestClient(build(ChannelConfig.development(SECRET, max_request_bytes=LIMIT, whip_enabled=True)))
    headers = {"content-type": "application/json", "x-uid-channel": "1"}

    def post(size):
        return client.post(path, content=packed(frame_of(size)), headers=headers).status_code

    # Decoded: there is no action "x", and no SDP. Also loads what the first request loads.
    assert post(LIMIT) == (200 if "batch" in path else 400 if "whip" in path else 404)
    for size in (LIMIT + 1, 20 * MB):
        body = packed(frame_of(size))
        assert len(body) < LIMIT
        response, used = peak(lambda: client.post(path, content=body, headers=headers))
        assert response.status_code == 400
        error = response.json()["error"]
        assert (error == "invalid json") if "whip" in path else (error["code"] == "bad_request")
        assert used < 2 * MB


def test_the_limit_is_the_size_that_fits_uncompressed():
    assert len(decode_http_body(packed(frame_of(LIMIT)), max_bytes=LIMIT)["a"]) > LIMIT - 50
    with pytest.raises(ValueError, match="more than"):
        decode_http_body(packed(frame_of(LIMIT + 1)), max_bytes=LIMIT)


@pytest.mark.parametrize("damage", [
    lambda body: body[:-1], lambda body: body[: len(body) // 2], lambda body: body + b"x",
], ids=["no last byte", "half", "one byte more"])
def test_a_stream_must_end_where_the_body_ends(damage):
    body = packed(frame_of(1000))
    assert decode_http_body(body)
    with pytest.raises(ValueError, match="cut off or has bytes after"):
        decode_http_body(damage(body))


def test_another_backend_gets_the_unpacked_frame(monkeypatch):
    """The limit holds in one place, so an accelerator never unpacks."""
    seen = []
    monkeypatch.setattr(cxb, "_native_decode", lambda data: seen.append(data[:4]) or {})
    monkeypatch.delenv("UX_CHANNEL_CXB_IMPL", raising=False)
    cxb.decode_cxb(packed(frame_of(1000)))
    assert seen == [b"CXB1"]


def test_an_unsigned_ticket_is_not_unpacked():
    payload = base64.urlsafe_b64encode(zlib.compress(b" " * 20 * MB)).decode().rstrip("=")
    config = ChannelConfig.development(SECRET)
    signed_ticket(config, "a.b.c")  # loads what the first call loads
    known, used = peak(lambda: signed_ticket(config, f".{payload}.time.signature"))
    assert known is False
    assert used < MB


def test_a_map_key_is_a_string():
    """``str()`` of a map inside a map key doubles at every level."""
    assert cxb.decode_cxb(sealed(b"\x08\x01\x05\x01k\x01")) == {"a": {"k": False}}
    nested = sealed(b"\x08\x01" * 18 + b"\x00" * 19)

    def refused():
        with pytest.raises(ValueError, match="map key is not a string"):
            cxb.decode_cxb(nested)

    assert len(nested) < 100
    assert peak(refused)[1] < 100_000


@pytest.mark.parametrize("body", [b"[]", b"5", b"null"])
def test_a_batch_body_that_is_not_an_object_is_a_400(body):
    client = TestClient(on(FastAPI, "fastapi")(ChannelConfig.development(SECRET)))
    headers = {"content-type": "application/json", "x-uid-channel": "1"}
    assert client.post("/ux-channel/batch", content=body, headers=headers).status_code == 400


def test_a_table_entry_is_at_most_as_long_as_an_encoder_writes():
    """A long one costs 3 bytes per use here, and its length per use once written out."""
    def frame(length):
        count = bytearray()
        cxb._write_varint(count, length)
        return sealed(b"\x0a\x00\x00", b"\x01" + count + b"x" * length)

    longest = cxb.INTERN_MAX_LEN
    assert cxb.decode_cxb(frame(longest)) == {"a": "x" * longest}
    with pytest.raises(ValueError, match="string table entry too long"):
        cxb.decode_cxb(frame(longest + 1))