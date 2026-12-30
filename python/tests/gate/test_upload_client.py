"""ux-channel.js sends the files of a form: checks, progress, cancel, and one request that the server reads.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import asyncio
import base64
import json

import pytest
from fastapi import FastAPI

from gate.test_dialog import run_cases
from ux_channel import Channel, ChannelConfig, Result, Uploads
from ux_channel.asgi.upload import UPLOAD_TYPE, Upload
from ux_channel.host.uploads import shown_name
from ux_channel.protocol.errors import ActionError

CUT = "The upload was interrupted. Nothing was saved. Send it again."
IDLE = [None, False, None]
WANT = {
    "no file": [0, {"note": "hi"}],
    # Shown and its value, cancel shown, busy. At the end the field is empty: the file is saved.
    "progress": [[0, True, "true"], [50, True, "true"], [100, False, "true"], IDLE, 0, []],
    "a paint in between": [False, 0.5, False],
    "cancel": [True, IDLE, "files", [], 1, [2, 0]],
    "cancel after the last byte": False,
    "refused before sending": [
        [0, 0], "at most 2 files big.pdf: larger than 0.001 MB a.exe: only .pdf, .png", "true", 3, [1, 0], "",
    ],
    "refused by the server": ["Not today", 1, IDLE],
    "no second try by itself": [["Full"], [1, 0]],
    "cut off": [[CUT], 1],
    "cut off after the last byte": ["The connection was lost, and this may be done all the same. Check before you try again."],
    "silence": [CUT],
    "an expired Cap": ["c2", "x" * 10],
    "expired after a cut": 3,
    "expired after a lost answer": 2,  # the action may have run: never again by itself
    "expired after a lost answer and a cut": 3,
    "expired after a cancel": 2,
    "expired after a replaced one and a lost answer": 3,
    "leaving the page": [False, True, True, False, False],  # it asks while bytes are on their way
    "leaving after an end halfway": [[True, False]] * 3,
    "a second click": [1, 0],
    "another file meanwhile": [1, True],
    "ends of a field that sends on change": [0, 0, 0],
    "a field that is emptied meanwhile": [True, True, True, 1],
    "a field that sends on change": [[True, False], 0, True],
    "an action that takes none": [0, {}],
}
both = pytest.mark.parametrize("morph", ["plain", "idiomorph"])


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_upload_cases.mjs")


@pytest.mark.browser
@both
@pytest.mark.parametrize("case", WANT)
def test_an_upload(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]


@pytest.mark.browser
@both
def test_the_server_reads_what_the_browser_sends(seen, morph):
    url, header, type_, body, calls = seen[f"the request {morph}"]
    assert (url, header, type_, calls) == ("POST /ux-channel/upload", "1", UPLOAD_TYPE, 0)
    body = base64.b64decode(body)
    messages = [{"type": "http.request", "body": body}]

    async def read():
        async def receive():
            return messages.pop()

        upload = Upload(receive, min_bytes_per_s=1)
        intent = await upload.intent(10_000, str(len(body)))
        upload.names = [shown_name(name) for name, _ in upload.announced]
        files = await upload.read()
        return intent, upload.announced, [file.file.read() for file in files]

    intent, announced, content = asyncio.run(read())
    assert (intent.action, intent.cap, dict(intent.form)) == ("add", "c1", {"note": "hi"})
    assert announced == [("a.pdf", 10), ("é.PNG", 5)]
    assert content == [b"x" * 10, b"y" * 5]


def test_the_browser_says_what_the_server_would_say():
    with pytest.raises(ActionError) as refused:
        Uploads("files", max_bytes=1000, max_files=2, types=(".pdf", ".png")).check(
            [("big.pdf", 1001), ("a.exe", 3), ("b.pdf", 1)]
        )
    assert " ".join(refused.value.fields["files"]) == WANT["refused before sending"][1]


def test_a_control_names_the_files_that_its_action_takes():
    ch = Channel.boot(FastAPI(), config=ChannelConfig.development(secret="upload-client-secret-32-bytes-ok!"))
    ch.on("Doc.add", uploads=Uploads("files", max_bytes=20, max_files=3, types=(".PDF",)))(
        lambda files: Result.success()
    )
    ch.on("Doc.drop")(lambda: Result.success())
    rule = json.loads(ch.control("Doc.add").as_dict()["data-channel-uploads"])
    assert rule == {"field": "files", "max_bytes": 20, "max_files": 3, "types": [".pdf"]}
    assert "data-channel-uploads" not in ch.control("Doc.drop").as_dict()
