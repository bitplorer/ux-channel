"""``POST {path}/upload``: an Intent and the bytes of its files in one request.

The body is the length of a JSON object (4 bytes, the highest first), that object, and then the
bytes of each file. The object is an Intent with ``files``: the name and the size of each, in the
same order. So the action, its Cap, the visitor and the rules for the files are checked before
the first byte of a file is read, and no byte of a file is searched for a boundary.
"""

from __future__ import annotations

import asyncio
import logging
import math
from tempfile import SpooledTemporaryFile
from typing import Any, Awaitable, Callable, Iterable, Optional

from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ux_channel.asgi.core import CHANNEL_JSON, status_for
from ux_channel.asgi.pipeline import headers_from_starlette, json_object, preflight_action
from ux_channel.devtools.trace import FrameKind, get_tracer
from ux_channel.host.off_loop import off_loop
from ux_channel.protocol.errors import ActionError
from ux_channel.protocol.types import Intent, Result, typed
from ux_channel.security.ratelimit import client_ip_from_scope
from ux_channel.transport.backoff import extract_retry_after_s

logger = logging.getLogger("ux_channel.asgi")

UPLOAD_TYPE = "application/ux-channel+upload"
_QUIET_S = 30.0  # without a byte, and what each upload may be late in all
_IN_MEMORY = 1_000_000  # a larger file is on disk
_PIECE = 64 * 1024


class Upload:
    """The files of one request. ``async_dispatch`` reads them once the call is allowed, and closes them."""

    def __init__(self, receive: Callable[[], Awaitable[Any]], *, min_bytes_per_s: int) -> None:
        self._receive, self._min_bytes_per_s = receive, min_bytes_per_s
        self._rest, self._more = b"", True
        self._started, self._read = 0.0, 0
        self.announced: list[tuple[str, int]] = []  # names and sizes, as the visitor says
        self.field, self.names = "", [""]  # by the dispatch: its parameter, and the names to show
        self.files: list[UploadFile] = []

    async def _some(self, most: int) -> bytes:
        """The next bytes of the body, at most ``most``; none at its end."""
        while not self._rest and self._more:
            message = await self._receive()
            if message["type"] != "http.request":
                raise ActionError("cancelled", "the visitor ended the upload")
            self._rest, self._more = message.get("body", b""), message.get("more_body", False)
        some, self._rest = self._rest[:most], self._rest[most:]
        return some

    async def _exactly(self, size: int) -> bytes:
        whole = bytearray()
        while len(whole) < size:
            some = await self._some(size - len(whole))
            if not some:
                raise ValueError("the body ends too early")
            whole += some
        return bytes(whole)

    async def intent(self, max_bytes: int, content_length: Optional[str]) -> Intent:
        """The Intent in front of the files; ``ValueError`` for what is not one."""
        size = int.from_bytes(await self._exactly(4))
        if size > max_bytes:
            raise ValueError("payload_too_large")
        body = json_object(await self._exactly(size))
        for file in typed(body, list, "files", default=[]):
            if not isinstance(file, dict):
                raise ValueError("each of files must be an object")
            name, length = typed(file, str, "name"), typed(file, int, "size")
            if name is None or length is None or length < 0:
                raise ValueError("each of files needs a name and a size")
            self.announced.append((name, length))
        whole = 4 + size + sum(length for _, length in self.announced)
        if content_length is not None and content_length != str(whole):
            raise ValueError("Content-Length is not the size of what was announced")
        return Intent.from_dict(body)

    def _deadline(self, now: float) -> float:
        """Until when the next bytes have to come. The time grows with what has arrived, so
        neither silence nor a byte now and then can hold a place."""
        return min(now, self._started + self._read / self._min_bytes_per_s) + _QUIET_S

    async def _in_time(self, most: int) -> bytes:
        try:
            async with asyncio.timeout_at(self._deadline(asyncio.get_running_loop().time())):
                some = await self._some(most)
        except TimeoutError:
            raise ActionError("timeout", "The upload was too slow and was stopped. Nothing was saved.") from None
        self._read += len(some)
        return some

    async def read(self) -> list[UploadFile]:
        """All files, complete; else ``ActionError``. Not one byte more or less than announced."""
        self._started = asyncio.get_running_loop().time()
        try:
            for name, (_, size) in zip(self.names, self.announced, strict=True):
                file = SpooledTemporaryFile(max_size=_IN_MEMORY)
                self.files.append(UploadFile(file, size=size, filename=name))
                disk = [file] if size > _IN_MEMORY else []
                while size:
                    some = await self._in_time(min(size, _PIECE))
                    if not some:
                        raise ActionError("bad_request", "the upload ends too early")
                    await off_loop(disk, file.write, some)
                    size -= len(some)
                await off_loop(disk, file.seek, 0)
        except OSError:
            logger.exception("an upload could not be stored")
            raise ActionError("unavailable", "The server could not store the upload.") from None
        if await self._in_time(1):
            raise ActionError("bad_request", "the upload is longer than announced")
        return self.files


def _answer(result: Result, status: Optional[int] = None, extra: Iterable[tuple[bytes, bytes]] = ()) -> Response:
    headers = {k.decode(): v.decode() for k, v in extra}
    status = status or status_for(result)
    wait = extract_retry_after_s(result) or (5 if status == 429 else None)
    if wait is not None:
        headers.setdefault("retry-after", str(math.ceil(wait)))
    return JSONResponse(result.to_dict(), status_code=status, media_type=CHANNEL_JSON, headers=headers)


async def upload_response(
    request: Request, registry: Any, config: Any, *, ip_limiter: Any, trusted_proxy: bool
) -> Response:
    """The route of both hosts. A refusal is sent without reading the rest of the body."""
    address = client_ip_from_scope(request.scope, trusted_proxy)
    headers = headers_from_starlette(request.headers)
    refused = preflight_action(
        headers, config=config, ip_limiter=ip_limiter, client_ip=address, route="/upload", only_type=UPLOAD_TYPE
    )
    if refused:
        return _answer(*refused)
    upload = Upload(request.receive, min_bytes_per_s=registry.upload_min_bytes_per_s)
    try:
        intent = await upload.intent(int(config.max_request_bytes), headers.get("content-length"))
    except ActionError as exc:
        return _answer(Result.failure(exc.code, exc.message))
    except ValueError as exc:
        if str(exc) == "payload_too_large":
            return _answer(Result.failure("payload_too_large", "request too large"))
        return _answer(Result.failure("bad_request", f"invalid upload: {exc}"))
    get_tracer().emit(
        FrameKind.HTTP, f"POST upload {intent.action}", request_id=intent.request_id, action=intent.action
    )
    return _answer(await registry.async_dispatch(intent, request=request, client=address, upload=upload))
