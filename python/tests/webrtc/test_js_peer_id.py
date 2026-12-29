"""ux-webrtc.js speaks under the peer id the server gave it (#114)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import ux_channel

_SCRIPT = Path(ux_channel.__file__).parent / "static" / "ux-webrtc.js"

_RUNNER = """
const asked = [], sent = [];
const peers = [{id: "zed.owner"}, {id: "tab.owner"}];
globalThis.Document = class { get body() { return null; } };
globalThis.document = {readyState: "complete", addEventListener() {}};
globalThis.location = {protocol: "https:", host: "app.example.com"};
globalThis.setInterval = () => 0;
globalThis.RTCPeerConnection = class {
  constructor() { this.signalingState = "stable"; }
  createDataChannel() { return {}; }
  async createOffer() { return {type: "offer", sdp: "v=0"}; }
  async setLocalDescription(d) { this.localDescription = d; }
};
globalThis.WebSocket = class {
  constructor(url) {
    asked.push(new URL(url).searchParams.get("peer"));
    this.readyState = 1;
    setImmediate(() => {
      if (process.argv[2] === "poll") return this.onerror();
      this.onopen();
      setImmediate(() => this.onmessage({data: JSON.stringify(
        {type: "hello", peer: "tab.owner", peers, signals: []})}));
    });
  }
  send(text) { sent.push(JSON.parse(text)); }
};
globalThis.fetch = async (url, init) => {
  if (init.method === "POST") sent.push(JSON.parse(init.body));
  else asked.push(new URL(url, "https://app.example.com").searchParams.get("peer"));
  return {ok: true, json: async () => ({peer: "tab.owner", peers, signals: []})};
};
require(process.argv[1]);
(async () => {
  const room = await globalThis.UxWebRTC.join({peerId: "tab"});
  const joined = room.peer;
  await new Promise(setImmediate);
  await room._poll();
  console.log(JSON.stringify(
    {joined, asked, from: sent.map(m => m.from), links: Object.keys(room.pcs)}));
  process.exit(0);
})();
"""


@pytest.mark.parametrize("transport", ["ws", "poll"])
def test_the_client_adopts_the_id_the_server_returns(transport):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "-e", _RUNNER, str(_SCRIPT), transport], capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert got["joined"] == "tab.owner"
    assert set(got["asked"]) == {"tab"}  # a renewed ticket must not stack owner parts
    assert got["from"] == ["tab.owner"]
    assert got["links"] == ["zed.owner"]  # no link to ourselves