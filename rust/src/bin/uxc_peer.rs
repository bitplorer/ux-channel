//! HTTP peer: POST /ux-channel/action  Intent → Result
//!
//! Also serves:
//!   GET  /ux-channel/health
//!   GET  /                    interactive demo page
//!
//! Peer is verify-only (ADR 0011). Product mint is Channel / cek-runtime Host.
//! Classic `CapService::mint` here is **demo / conformance only** (cut #5C).
//!
//! Bind: UXC_HOST (default 127.0.0.1) + UXC_PORT (default 8787).
//!
//! **Secrets (see repo OPERATIONAL.md):**
//! - Production: set `UXC_CAP_SECRET` to a private high-entropy value (≥ 16 chars).
//! - Oracle secret is PUBLIC (conformance only). Refused unless `UXC_ALLOW_ORACLE_SECRET=1`.

use std::env;
use std::io::{self, ErrorKind, Read, Write};
use std::net::{Shutdown, SocketAddr, TcpListener, TcpStream};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use ux_channel_rs::cap::{CapService, ORACLE_SECRET};
use ux_channel_rs::Peer;

/// Largest request body, as `max_request_bytes` in Python.
const MAX_BODY: usize = 256_000;

/// Largest request line and headers.
const MAX_HEAD: usize = 16_384;

/// Time for a client to send its request and take the answer.
const MAX_TIME: Duration = Duration::from_secs(5);

/// Connections served at one time. One more is closed without an answer.
// shortcut: one limit for all clients together, a limit per address when the peer is more than a demo.
const MAX_CONNECTIONS: usize = 64;

/// Resolve classic-floor verify secret.
///
/// The returned `CapService` is the Peer **verify** machine. Mint on this
/// type is demo/conformance only — not the product Cap (`CekHostCapService`).
/// Fail closed: no silent public default in production.
fn resolve_secret() -> Result<(CapService, bool), String> {
    let allow_oracle = env::var("UXC_ALLOW_ORACLE_SECRET")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false);

    match env::var("UXC_CAP_SECRET") {
        Ok(s) if s.is_empty() => {
            if allow_oracle {
                eprintln!(
                    "WARNING: UXC_CAP_SECRET empty; using PUBLIC oracle secret \
                     (UXC_ALLOW_ORACLE_SECRET=1). Demo only — not for production."
                );
                Ok((CapService::oracle(), true))
            } else {
                Err(
                    "UXC_CAP_SECRET is empty. Refusing silent default. \
                     Export a private secret, or set UXC_ALLOW_ORACLE_SECRET=1 for local demo. \
                     See OPERATIONAL.md."
                        .into(),
                )
            }
        }
        Ok(s) if s == ORACLE_SECRET => {
            if allow_oracle {
                eprintln!(
                    "WARNING: UXC_CAP_SECRET equals the PUBLIC conformance oracle secret. \
                     Anyone with the repo can mint caps. Demo only."
                );
                CapService::new(s.as_bytes(), 3600)
                    .map(|c| (c, true))
                    .map_err(|e| e.to_string())
            } else {
                Err(
                    "UXC_CAP_SECRET is the public oracle secret. Refusing to start. \
                     Set a private secret, or set UXC_ALLOW_ORACLE_SECRET=1 for local demo only."
                        .into(),
                )
            }
        }
        Ok(s) if s.len() < 16 => Err("UXC_CAP_SECRET must be at least 16 characters".into()),
        Ok(s) => CapService::new(s.as_bytes(), 3600)
            .map(|c| (c, false))
            .map_err(|e| e.to_string()),
        Err(_) if allow_oracle => {
            eprintln!(
                "WARNING: UXC_CAP_SECRET unset; using PUBLIC oracle secret \
                 (UXC_ALLOW_ORACLE_SECRET=1). Demo only — not for production."
            );
            Ok((CapService::oracle(), true))
        }
        Err(_) => Err(
            "UXC_CAP_SECRET is not set. Refusing silent default. \
             Export a private secret, or set UXC_ALLOW_ORACLE_SECRET=1 for local demo only. \
             See OPERATIONAL.md."
                .into(),
        ),
    }
}

fn main() {
    let host = env::var("UXC_HOST").unwrap_or_else(|_| "127.0.0.1".into());
    let port: u16 = env::var("UXC_PORT")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(8787);
    let addr = format!("{host}:{port}");

    let (caps, demo_mode) = match resolve_secret() {
        Ok(v) => v,
        Err(msg) => {
            eprintln!("uxc_peer: {msg}");
            std::process::exit(2);
        }
    };
    let peer = Arc::new(Peer::new(caps));
    let listener = TcpListener::bind(&addr).unwrap_or_else(|e| {
        eprintln!("failed to bind {addr}: {e}");
        std::process::exit(1);
    });
    eprintln!("uxc_peer listening on http://{addr}");
    eprintln!("  POST /ux-channel/action   Intent → Result");
    eprintln!("  GET  /ux-channel/health");
    eprintln!("  Peer is verify-only; product mint is Channel / cek-runtime Host");
    eprintln!("  Classic CapService::mint is demo/conformance only (cut #5C)");
    if demo_mode {
        eprintln!("  mode: DEMO (public oracle-capable secret) — not for production");
    } else {
        eprintln!("  mode: secret from UXC_CAP_SECRET");
    }

    // One clone per connection counts them.
    let open = Arc::new(());
    for stream in listener.incoming().flatten() {
        let slot = Arc::clone(&open);
        if Arc::strong_count(&open) > MAX_CONNECTIONS + 1 {
            continue;
        }
        let peer = Arc::clone(&peer);
        let host = host.clone();
        let _ = thread::Builder::new().spawn(move || {
            let _slot = slot;
            // An error here is a client that left or was too slow.
            let _ = serve(stream, &peer, demo_mode, &host);
        });
    }
}

struct Request {
    method: String,
    path: String,
    host: String,
    origin: Option<String>,
    body: Vec<u8>,
}

struct Answer {
    status: u16,
    content_type: &'static str,
    body: Vec<u8>,
}

/// Whether `host` (a Host header, or an Origin without its scheme) names this peer.
///
/// A website can give its own name the address of this machine; such a name is not ours.
fn is_own(host: &str, local: SocketAddr, bound: &str) -> bool {
    let port = local.port();
    let host = if host.contains(':') {
        host.to_string()
    } else {
        format!("{host}:80")
    };
    let own = [
        SocketAddr::new(local.ip().to_canonical(), port).to_string(),
        format!("localhost:{port}"),
        format!("{bound}:{port}"),
    ];
    own.iter().any(|name| name.eq_ignore_ascii_case(&host))
}

/// One request, one answer, then the connection ends.
fn serve(mut stream: TcpStream, peer: &Peer, demo_mode: bool, bound: &str) -> io::Result<()> {
    let end = Instant::now() + MAX_TIME;
    let local = stream.local_addr()?;
    let own = |host: &str| is_own(host, local, bound);
    let answer = match read_request(&mut stream, end)? {
        Ok(request) if !own(&request.host) => refuse(403, "forbidden", "unknown Host"),
        Ok(Request { method, origin: Some(origin), .. })
            if method == "POST" && !origin.strip_prefix("http://").is_some_and(own) =>
        {
            refuse(403, "forbidden", "a page of another origin")
        }
        Ok(request) => route(peer, demo_mode, &request),
        Err(refused) => refused,
    };
    let reason = if answer.status < 400 { "OK" } else { "Error" };
    let head = format!(
        "HTTP/1.1 {} {reason}\r\nContent-Type: {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        answer.status,
        answer.content_type,
        answer.body.len(),
    );
    write_all(&mut stream, head.as_bytes(), end)?;
    write_all(&mut stream, &answer.body, end)?;
    // Closing with unread input would reset the connection, and the answer could be lost.
    stream.shutdown(Shutdown::Write)?;
    let mut rest = [0u8; 8192];
    while read_some(&mut stream, &mut rest, end)? > 0 {}
    Ok(())
}

/// Time left until `end`. An error once it has passed, however often a byte came.
fn time_left(end: Instant) -> io::Result<Option<Duration>> {
    let left = end.saturating_duration_since(Instant::now());
    if left.is_zero() {
        return Err(ErrorKind::TimedOut.into());
    }
    Ok(Some(left))
}

fn read_some(stream: &mut TcpStream, buf: &mut [u8], end: Instant) -> io::Result<usize> {
    stream.set_read_timeout(time_left(end)?)?;
    stream.read(buf)
}

fn write_all(stream: &mut TcpStream, mut data: &[u8], end: Instant) -> io::Result<()> {
    while !data.is_empty() {
        stream.set_write_timeout(time_left(end)?)?;
        match stream.write(data)? {
            0 => return Err(ErrorKind::WriteZero.into()),
            n => data = &data[n..],
        }
    }
    Ok(())
}

/// The request, or the answer that refuses it. An error means: close without an answer.
///
/// Only one reading of a request is accepted; whatever another HTTP program could read
/// differently is refused. Nothing after the body is ever read as a second request.
fn read_request(stream: &mut TcpStream, end: Instant) -> io::Result<Result<Request, Answer>> {
    let mut data = Vec::new();
    let mut chunk = [0u8; 8192];
    let mut searched = 0usize;
    let head_end = loop {
        if let Some(at) = data[searched..].windows(4).position(|w| w == b"\r\n\r\n") {
            break searched + at;
        }
        searched = data.len().saturating_sub(3);
        if data.len() > MAX_HEAD {
            return Ok(Err(refuse(431, "headers_too_large", "request headers too large")));
        }
        match read_some(stream, &mut chunk, end)? {
            0 => return Err(ErrorKind::UnexpectedEof.into()),
            n => data.extend_from_slice(&chunk[..n]),
        }
    };

    let bad = |message: &str| Ok(Err(refuse(400, "validation", message)));
    let head = match std::str::from_utf8(&data[..head_end]) {
        Ok(head) => head.to_string(),
        Err(_) => return bad("bad request headers"),
    };
    let mut lines = head.split("\r\n");
    let first: Vec<&str> = lines.next().unwrap_or("").split(' ').collect();
    let (method, target) = match first[..] {
        [method, target, "HTTP/1.1" | "HTTP/1.0"] => (method.to_string(), target),
        _ => return bad("bad request line"),
    };
    let path = target.split('?').next().unwrap_or("").to_string();

    let mut length = None;
    let mut host = None;
    let mut origin = None;
    for line in lines {
        let (name, value) = match line.split_once(':') {
            Some(pair) => pair,
            None => return bad("bad request header"),
        };
        let token = |b: u8| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b);
        // A lone CR or LF, a folded line, or a space before the colon.
        if name.is_empty() || !name.bytes().all(token) || value.contains(['\r', '\n', '\0']) {
            return bad("bad request header");
        }
        if name.eq_ignore_ascii_case("transfer-encoding") {
            return Ok(Err(refuse(411, "length_required", "send a Content-Length")));
        }
        let value = value.trim_matches([' ', '\t']);
        for (known, kept) in [("host", &mut host), ("origin", &mut origin)] {
            if name.eq_ignore_ascii_case(known) && kept.replace(value.to_string()).is_some() {
                return bad("a header came twice");
            }
        }
        if name.eq_ignore_ascii_case("content-length") {
            // `parse` alone would take "+5".
            if length.is_some() || !value.bytes().all(|b| b.is_ascii_digit()) {
                return bad("bad Content-Length");
            }
            match value.parse::<usize>() {
                Ok(n) => length = Some(n),
                Err(_) => return bad("bad Content-Length"),
            }
        }
    }
    let Some(host) = host else {
        return bad("Host is missing");
    };
    let length = length.unwrap_or(0);
    if length > MAX_BODY {
        return Ok(Err(refuse(413, "payload_too_large", "request too large")));
    }

    let mut body = data.split_off(head_end + 4);
    while body.len() < length {
        match read_some(stream, &mut chunk, end)? {
            0 => return Err(ErrorKind::UnexpectedEof.into()),
            n => body.extend_from_slice(&chunk[..n]),
        }
    }
    body.truncate(length);
    Ok(Ok(Request {
        method,
        path,
        host,
        origin,
        body,
    }))
}

fn route(peer: &Peer, demo_mode: bool, request: &Request) -> Answer {
    match (request.method.as_str(), request.path.as_str()) {
        ("GET", "/") => Answer {
            status: 200,
            content_type: "text/html; charset=utf-8",
            body: demo_html(&peer.caps, demo_mode).into_bytes(),
        },
        ("GET", "/ux-channel/health") => {
            // Honest advertisement: HTTP action is JSON-only today.
            // Library codecs (JSON + CXB) are listed separately so clients
            // do not assume Accept: +cxb works on /action yet.
            let body = json!({
                "ok": true,
                "peer": peer.name,
                "ir": "1",
                "demo_mode": demo_mode,
                "actions": ["Cart.add", "Counter.inc", "Counter.get"],
                "formats": ["application/ux-channel+json"],
                "codecs": ["json", "cxb"],
                "http": {
                    "action": {
                        "path": "/ux-channel/action",
                        "content_type": "application/ux-channel+json",
                        "accept_response": ["application/ux-channel+json"],
                    },
                },
                "cap_required": ["Cart.add"],
                "policy": {
                    "present_cap_must_verify": true,
                    "once_jti_enforced": true,
                },
                "notes": if demo_mode {
                    "DEMO: capability secret is public oracle or explicitly allowed. Classic CapService mint is demo-only. JSON only on HTTP."
                } else {
                    "HTTP surface speaks JSON only; CXB is library-side optional. Classic CapService mint is demo-only — product mint is Channel / cek-runtime Host."
                },
            });
            json_answer(200, &body)
        }
        ("POST", "/ux-channel/action") => handle_action(peer, &request.body),
        _ => refuse(404, "not_found", "no such route"),
    }
}

fn handle_action(peer: &Peer, body: &[u8]) -> Answer {
    // Peer::handle_json always returns a ResultDoc-shaped body (wire errors
    // are mapped into ok=false). HTTP status is secondary to Result.ok.
    match peer.handle_json(body) {
        Ok(bytes) => {
            let parsed: Value = serde_json::from_slice(&bytes).unwrap_or_default();
            let status = if parsed["ok"] == true {
                200
            } else if parsed["error"]["code"] == "unauthorized" {
                401
            } else {
                400
            };
            Answer {
                status,
                content_type: "application/ux-channel+json",
                body: bytes,
            }
        }
        Err(e) => {
            // Only encode failures should land here.
            let doc = json!({
                "ok": false,
                "ops": [],
                "error": {
                    "code": "internal",
                    "message": e.to_string(),
                    "retryable": false,
                },
                "meta": {"action": "unknown", "runtime": "ux_channel_rs"},
            });
            json_answer(500, &doc)
        }
    }
}

fn demo_html(caps: &CapService, demo_mode: bool) -> String {
    // Classic CapService mint is demo-only. Production secret peers stay verify-only.
    let cap = if demo_mode {
        let args = json!({"sku": "abc-123", "qty": 2});
        caps.mint("Cart.add", &args, None, None).unwrap_or_default()
    } else {
        String::new()
    };
    DEMO_HTML.replace("{{DEMO_CAP}}", &cap.replace('\\', "\\\\").replace('\'', "\\'"))
}

fn json_answer(status: u16, value: &Value) -> Answer {
    Answer {
        status,
        content_type: "application/json",
        body: value.to_string().into_bytes(),
    }
}

fn refuse(status: u16, code: &str, message: &str) -> Answer {
    let error = json!({"code": code, "message": message});
    json_answer(status, &json!({"ok": false, "ops": [], "error": error}))
}

const DEMO_HTML: &str = r#"<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>ux-channel · Rust peer</title>
  <style>
    :root {
      --bg: #0c0e14;
      --panel: #141822;
      --panel-2: #1a1f2c;
      --border: #2a3142;
      --text: #e8e6e3;
      --muted: #8b93a7;
      --accent: #7aa2ff;
      --accent-2: #5eead4;
      --ok: #6ee7a8;
      --err: #f87171;
      --radius: 14px;
      font-family: "Segoe UI", ui-sans-serif, system-ui, -apple-system, sans-serif;
      color: var(--text);
      background: var(--bg);
      line-height: 1.5;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100dvh;
      background:
        radial-gradient(900px 420px at 10% -10%, rgba(122,162,255,.18), transparent 55%),
        radial-gradient(700px 360px at 100% 0%, rgba(94,234,212,.10), transparent 50%),
        var(--bg);
    }
    .wrap { max-width: 44rem; margin: 0 auto; padding: 1.5rem 1rem 3rem; }
    header { margin-bottom: 1.25rem; }
    .eyebrow {
      display: inline-flex; align-items: center; gap: .45rem;
      font-size: .72rem; letter-spacing: .08em; text-transform: uppercase;
      color: var(--accent-2); font-weight: 650;
      background: rgba(94,234,212,.08); border: 1px solid rgba(94,234,212,.22);
      border-radius: 999px; padding: .28rem .65rem; margin-bottom: .75rem;
    }
    h1 {
      font-size: clamp(1.35rem, 3.5vw, 1.75rem);
      font-weight: 700; letter-spacing: -0.03em; margin: 0 0 .35rem;
    }
    .lede { color: var(--muted); margin: 0; font-size: .98rem; max-width: 36rem; }
    .grid { display: grid; gap: 1rem; }
    @media (min-width: 640px) {
      .grid-2 { grid-template-columns: 1fr 1fr; }
    }
    .card {
      background: linear-gradient(180deg, var(--panel-2), var(--panel));
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1rem 1.1rem 1.1rem;
      box-shadow: 0 12px 40px rgba(0,0,0,.28);
    }
    .card h2 {
      font-size: .78rem; text-transform: uppercase; letter-spacing: .07em;
      color: var(--muted); margin: 0 0 .65rem; font-weight: 650;
    }
    .row { display: flex; flex-wrap: wrap; gap: .5rem; align-items: center; }
    label { font-size: .85rem; color: var(--muted); display: block; margin-bottom: .25rem; }
    input {
      width: 100%; background: #0e121b; border: 1px solid var(--border);
      border-radius: 10px; color: var(--text); padding: .55rem .7rem; font: inherit;
    }
    button {
      appearance: none; border: 0; border-radius: 10px; padding: .55rem .9rem;
      font: inherit; font-weight: 650; cursor: pointer;
      background: linear-gradient(180deg, #8eb0ff, var(--accent)); color: #0b1020;
    }
    button.secondary { background: #222836; color: var(--text); border: 1px solid var(--border); }
    #cart, #log {
      min-height: 2.5rem; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: .82rem; white-space: pre-wrap; word-break: break-word;
      background: #0a0d14; border: 1px solid var(--border); border-radius: 10px;
      padding: .75rem; color: var(--muted);
    }
    .ok { color: var(--ok); }
    .err { color: var(--err); }
    .hint { font-size: .8rem; color: var(--muted); margin-top: .5rem; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="eyebrow">ux-channel · verify-only peer · classic mint is demo-only</div>
      <h1>Intent → Result · demo</h1>
      <p class="lede">Peer is verify-only. Page CapService mint is demo_mode only (not the product Cap). Product mint is Channel / cek-runtime Host (<code>CekHostCapService</code>).</p>
    </header>
    <div class="grid">
      <div class="card">
        <h2>Cart.add (cap required)</h2>
        <div class="grid grid-2" style="margin-bottom:.65rem">
          <div>
            <label for="sku">sku</label>
            <input id="sku" value="abc-123"/>
          </div>
          <div>
            <label for="qty">qty</label>
            <input id="qty" type="number" value="2" min="1"/>
          </div>
        </div>
        <div class="row">
          <button type="button" id="btn-cart">Cart.add (page cap)</button>
          <button type="button" class="secondary" id="btn-cart-no-cap">Cart without cap</button>
        </div>
        <p class="hint">Missing cap → unauthorized. Present bogus cap also fails (present-cap-must-verify). No POST /ux-channel/mint. Classic page mint is demo-only.</p>
      </div>
      <div class="card">
        <h2>Counter (open)</h2>
        <div class="row">
          <button type="button" id="btn-inc">Counter.inc</button>
          <button type="button" class="secondary" id="btn-get">Counter.get</button>
        </div>
      </div>
      <div class="card">
        <h2>#cart morph target</h2>
        <div id="cart">(empty)</div>
      </div>
      <div class="card">
        <h2>last Result</h2>
        <div id="log">(none yet)</div>
      </div>
    </div>
  </div>
  <script>
    const logEl = document.getElementById('log');
    const cartEl = document.getElementById('cart');

    async function postAction(intent) {
      const res = await fetch('/ux-channel/action', {
        method: 'POST',
        headers: { 'Content-Type': 'application/ux-channel+json', 'Accept': 'application/ux-channel+json' },
        body: JSON.stringify(intent),
      });
      const text = await res.text();
      let data;
      try { data = JSON.parse(text); } catch { data = { ok: false, error: { message: text } }; }
      logEl.className = data.ok ? 'ok' : 'err';
      logEl.textContent = JSON.stringify({ http: res.status, ...data }, null, 2);
      if (data.ops) {
        for (const op of data.ops) {
          if (op.op === 'morph' && op.target === '#cart' && op.html) {
            cartEl.innerHTML = op.html;
          }
        }
      }
      return data;
    }

    const PAGE_CAP = '{{DEMO_CAP}}';
    const PAGE_ARGS = { sku: 'abc-123', qty: 2 };

    document.getElementById('btn-cart').onclick = async () => {
      const sku = document.getElementById('sku').value;
      const qty = Number(document.getElementById('qty').value);
      if (!PAGE_CAP) {
        logEl.className = 'err';
        logEl.textContent = 'Classic CapService mint is demo-only. This peer is not in demo_mode. Mint via Channel / cek-runtime Host.';
        return;
      }
      if (sku !== PAGE_ARGS.sku || qty !== PAGE_ARGS.qty) {
        logEl.className = 'err';
        logEl.textContent = 'Peer is verify-only. Mint via Channel / cek-runtime Host for other args.';
        return;
      }
      await postAction({ v: '1', action: 'Cart.add', args: PAGE_ARGS, cap: PAGE_CAP, request_id: 'demo-' + Date.now() });
    };
    document.getElementById('btn-cart-no-cap').onclick = async () => {
      const sku = document.getElementById('sku').value;
      const qty = Number(document.getElementById('qty').value);
      await postAction({ v: '1', action: 'Cart.add', args: { sku, qty } });
    };
    document.getElementById('btn-inc').onclick = () =>
      postAction({ v: '1', action: 'Counter.inc', args: { by: 1 } });
    document.getElementById('btn-get').onclick = () =>
      postAction({ v: '1', action: 'Counter.get', args: {} });
  </script>
</body>
</html>
"#;
