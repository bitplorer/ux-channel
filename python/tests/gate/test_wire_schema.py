"""What goes over the wire is valid under ``docs/ux-channel-result.schema.json`` (#301, #305)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.applications import Starlette

import ux_channel
from gate.test_review_r8_client_safe_href import _jsdom_api
from ux_channel import Channel, ChannelConfig
from ux_channel.asgi.core import handle_action_asgi
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.asgi.starlette import mount_channel_starlette
from ux_channel.devtools.codegen import generate_ts_client
from ux_channel.host.state_planes import ClientPlane
from ux_channel.mcp.effects import effects_from_result
from ux_channel.ops.catalog import Op
from ux_channel.ops.translate import to_classic
from ux_channel.protocol import ops
from ux_channel.protocol.types import Result
from ux_channel.render.kit import attr_string
from ux_channel.transport.stream import iter_result_sse

PYTHON = Path(__file__).parents[2]
VECTORS = sorted((PYTHON.parent / "conformance" / "vectors" / "result").glob("*.json"))
DEFS = json.loads((PYTHON / "docs" / "ux-channel-result.schema.json").read_text(encoding="utf-8"))["$defs"]
TYPES = {
    "null": type(None), "boolean": bool, "string": str, "array": list, "object": dict,
    "integer": int, "number": (int, float),
}  # fmt: skip


def _is(value, name):
    return isinstance(value, TYPES[name]) and (name == "boolean" or not isinstance(value, bool))


def problems(rule, value, at="$"):
    """The JSON Schema keywords our schema uses; another one is a KeyError, not a pass."""
    checks = {
        "description": lambda _: [],
        "default": lambda _: [],
        "$ref": lambda ref: problems(DEFS[ref.rsplit("/", 1)[1]], value, at),
        "allOf": lambda rules: [p for r in rules for p in problems(r, value, at)],
        "oneOf": lambda rules: [] if sum(not problems(r, value, at) for r in rules) == 1 else [f"{at}: not one of them"],
        "type": lambda t: [] if any(_is(value, n) for n in ([t] if isinstance(t, str) else t)) else [f"{at}: not {t}"],
        "const": lambda want: [] if type(value) is type(want) and value == want else [f"{at}: not {want!r}"],
        "enum": lambda want: [] if value in want else [f"{at}: not in {want}"],
        "minimum": lambda low: [] if value >= low else [f"{at}: below {low}"],
        "minLength": lambda n: [] if len(value) >= n else [f"{at}: too short"],
        "minItems": lambda n: [] if len(value) >= n else [f"{at}: too few"],
        "pattern": lambda p: [] if re.search(p, value) else [f"{at}: not like {p}"],
        "items": lambda r: [p for i, v in enumerate(value) for p in problems(r, v, f"{at}[{i}]")],
        "required": lambda names: [f"{at}: no {n}" for n in names if n not in value],
        "properties": lambda rules: [p for n in rules if n in value for p in problems(rules[n], value[n], f"{at}.{n}")],
        "additionalProperties": lambda r: [
            p
            for n in value
            if n not in rule.get("properties", {}) and r is not True
            for p in (problems(r, value[n], f"{at}.{n}") if r else [f"{at}: {n} is not allowed"])
        ],
    }
    found = checks["type"](rule["type"]) if "type" in rule else []
    return found or [p for key in rule for p in checks[key](rule[key])]


def valid(name, body):
    assert problems(DEFS[name], json.loads(json.dumps(body))) == []


@pytest.fixture
def ch():
    ch = Channel(config=ChannelConfig.development("s" * 40, require_cap=False))

    @ch.on("ok")
    def ok():
        return ch.done(notice="Saved")

    @ch.on("add")
    def add(n: int):
        return ch.done()

    @ch.on("boom")
    def boom():
        raise RuntimeError("boom")

    return ch


def _core(ch):
    async def app(scope, receive, send):
        await handle_action_asgi(scope, receive, send, ch.registry)

    return app


def _starlette(ch):
    app = Starlette()
    mount_channel_starlette(app, ch.registry)
    return app


def _fastapi(ch):
    app = FastAPI()
    mount_channel(app, ch.registry)
    return app


HOSTS = pytest.mark.parametrize("host", [_core, _starlette, _fastapi])
CALLS = pytest.mark.parametrize(
    ("action", "args"), [("ok", {}), ("add", {"n": "x"}), ("boom", {}), ("no.such", {})], ids=lambda v: str(v)
)


def _post(app, path, body, **headers):
    return TestClient(app).post(f"/ux-channel/{path}", json=body, headers={"X-Channel": "1", **headers})


@HOSTS
@CALLS
def test_a_result(ch, host, action, args):
    valid("Result", _post(host(ch), "action", {"v": "1", "action": action, "args": args}).json())


@HOSTS
@CALLS
def test_a_streamed_result(ch, host, action, args):
    answer = _post(host(ch), "action", {"v": "1", "action": action, "args": args}, Accept="text/event-stream")
    assert answer.headers["content-type"].startswith("text/event-stream")
    (line,) = [ln for ln in answer.text.splitlines() if ln.startswith("data:")]
    valid("ResultStreamEnvelope", json.loads(line[5:]))


@pytest.mark.parametrize("action", ["ok", "boom"])
def test_a_result_over_the_websocket(ch, action):
    with TestClient(_fastapi(ch)).websocket_connect("/ux-channel/ws?topics=public.x") as ws:
        ws.send_json({"type": "intent", "v": "1", "action": action})
        while (message := ws.receive_json())["type"] in ("hello", "subscribed"):
            pass
    valid("SocketResult", message)


def test_a_socket_result_has_the_fields_of_a_result():
    assert set(DEFS["SocketResult"]["properties"]) == {"type", *DEFS["Result"]["properties"]}


def test_true_is_not_one():
    assert problems({"const": True}, 1) and problems({"const": 1}, True)


def test_a_stream_of_results():
    chunks = [json.loads(c.decode().removeprefix("data: ")) for c in iter_result_sse(iter([Result.success()] * 2))]
    for chunk in chunks:
        valid("ResultStreamEnvelope", chunk)
    assert [(c["v"], c["chunk"], c["done"]) for c in chunks] == [("1", 0, False), ("1", 1, True)]


OPTIONS = {
    "merge_ops": False, "stop_on_error": True, "retry_retryable": True, "max_retries": 2,
    "retry_backoff_ms": 0.5, "retry_backoff_max_ms": 1, "retry_backoff_strategy": "exponential",
    "retry_backoff_factor": 1.5, "retry_after_mode": "ignore", "retry_require_idempotent": False,
}  # fmt: skip


@pytest.mark.parametrize("options", [{}, OPTIONS])
@pytest.mark.parametrize("actions", [[], ["ok"], ["ok", "no.such"], ["boom", "ok"]])
def test_a_batch(ch, actions, options):
    body = {"intents": [{"v": "1", "action": a} for a in actions], **options}
    valid("BatchRequest", body)
    answer = _post(_fastapi(ch), "batch", body).json()
    assert len(answer["batch"]) == (1 if options and actions[:1] == ["boom"] else len(actions))
    valid("BatchResult", answer)


def test_the_schema_has_every_batch_option():
    assert {"intents", *OPTIONS} == set(DEFS["BatchRequest"]["properties"])


def test_a_batch_that_did_not_run(ch):
    answer = _post(_fastapi(ch), "batch", {"intents": [{"v": "1", "action": "ok"}] * 17})
    assert answer.status_code == 413
    valid("Result", answer.json())


M = {"why": "test"}
OPS = {
    "morph": ops.morph("#a", "<p></p>", meta=M),
    "swap": ops.swap("#a", "<p></p>", settle_ms=3, meta=M),
    "remove": ops.remove("#a", meta=M),
    "set_attr": ops.set_attr("#a", {"title": "x", "hidden": None}, meta=M),
    "set_text": ops.set_text("#a", "x", meta=M),
    "clear_errors": ops.clear_errors("#a", meta=M),
    "bridge_mount": ops.bridge_mount("c", "chart.js", props=M, target="#a", meta=M),
    "bridge_update": ops.bridge_update("c", M, replace=True, meta=M),
    "bridge_call": ops.bridge_call("c", "go", [1], meta=M),
    "bridge_destroy": ops.bridge_destroy("c", meta=M),
    "navigate": ops.navigate("/a", replace=True, meta=M),
    "reload": ops.reload(meta=M),
    "refresh": ops.refresh("#a", "#b", meta=M),
    "push_url": ops.push_url("/a", replace=True, meta=M),
    "focus": ops.focus("#a", select=True, meta=M),
    "scroll": ops.scroll(target="#a", top=1, left=2.5, behavior="smooth", meta=M),
    "toast": ops.toast("x", level="error", duration_ms=3, meta=M),
    "dispatch": ops.dispatch("x", target="#a", detail=M, bubbles=False, meta=M),
    "signal_set": ops.signal_set("a.b", 1, meta=M),
    "noop": ops.noop(meta=M),
    "seq": ops.seq(ops.noop(), meta=M),
    "timer_set": ops.timer_set("t", 5, ops.noop(), meta=M),
    "timer_clear": ops.timer_clear("t", meta=M),
    "invoke": ops.invoke("r", "m", M, ops.noop(), meta=M),
}
MORE = [
    ops.bridge_call("c", "go", package="chart.js"),
    ops.bridge_update("c", None),
    ops.set_attr("#a", {"tabindex": 1, "data-ratio": 0.5, "hidden": True}),
    ops.signal_set("a.b", None),
    ClientPlane(persist_allowlist=["a.b"]).op("a.b", None, persist=True),
    *to_classic([Op.signal_set("a.b", None)]),
]


@pytest.mark.parametrize(
    "op",
    [
        *(pytest.param(op, id=name) for name, op in OPS.items()),
        *MORE,
    ],
)
def test_an_op(op):
    valid("Op", op)


@pytest.mark.parametrize("path", VECTORS, ids=lambda path: path.stem)
def test_the_ops_of_a_conformance_vector(path):
    for op in json.loads(path.read_text(encoding="utf-8"))["ops"]:
        valid("Op", op)


def test_an_agent_sees_the_signals_of_a_result():
    assert effects_from_result(Result.success(OPS["signal_set"]))["signals"] == {"a.b": 1}


def test_every_op_builder_is_checked():
    built = {name for name, fn in vars(ops).items() if getattr(fn, "__module__", "") == ops.__name__ and name[0] != "_"}
    assert built == set(OPS)


def test_the_models_and_the_generated_client(ch):
    pytest.importorskip("pydantic")
    from ux_channel.devtools.schema_models import IntentModel, ResultModel

    valid("Intent", IntentModel(action="ok").model_dump(exclude_none=True))
    valid("Result", ResultModel().model_dump(exclude_none=True))
    client = generate_ts_client(ch.registry)
    assert client.count('  v: "1"') == 3 and "uid" not in client


BROWSER = r"""
const [api, client, page] = process.argv.slice(1);
const { JSDOM } = require(api);
const win = new JSDOM(page, { url: "https://app.test/", runScripts: "dangerously" }).window;
const sent = [];
win.fetch = (url, init) => {
  sent.push(JSON.parse(init.body));
  if (sent.length === 3) { process.stdout.write(JSON.stringify(sent)); process.exit(0); }
  return Promise.resolve({
    ok: true, status: 200, json: async () => ({ v: "1", ok: true, ops: [] }),
    headers: { get: (name) => (name.toLowerCase() === "content-type" ? "application/json" : null) },
  });
};
win.eval(require("fs").readFileSync(client, "utf8"));
win.document.addEventListener("DOMContentLoaded", () => {
  win.document.getElementById("button").click();
  win.document.getElementById("form").dispatchEvent(new win.Event("submit", { bubbles: true, cancelable: true }));
  win.uxChannel.runAction("ok", { a: 1 }, "cap", "#a", { stream: true, idempotency_key: "k" });
});
"""


@pytest.fixture(scope="module")
def intents():
    """What the shipped client sends for a click, a form and ``runAction``."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    ch = Channel(config=ChannelConfig.development("s" * 40))
    page = (
        f"<!doctype html><body {attr_string(ch.body_attrs())}>"
        "<button id='button' data-channel-action='ok' data-channel-target='#a' data-channel-args='{\"a\": 1}'>x</button>"
        "<form id='form' data-channel-action='ok' data-channel-idempotency='k'>"
        "<input name='f' value='1'><input name='f' value='2'></form></body>"
    )
    client = Path(ux_channel.__file__).parent / "static" / "ux-channel.js"
    proc = subprocess.run(
        [node, "-e", BROWSER, str(_jsdom_api()), str(client), page],
        capture_output=True, text=True, encoding="utf-8", check=False, timeout=60,
    )  # fmt: skip
    assert proc.returncode == 0 and proc.stdout, proc.stderr
    return json.loads(proc.stdout)


def test_an_intent(intents):
    assert len(intents) == 3
    for intent in intents:
        valid("Intent", intent)
