//! Who may use the demo peer, and that a slow connection does not block it.

use serde_json::json;
use std::io::{BufRead, BufReader, Lines, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::process::{Child, ChildStderr, Command, Stdio};
use std::time::Duration;
use ux_channel_rs::peer::Peer;

struct Running {
    child: Child,
    addr: String,
    // Kept open: the peer writes to it.
    _log: Lines<BufReader<ChildStderr>>,
}

impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn start(host: Option<&str>) -> Running {
    let free = TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap();
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_uxc_peer"));
    cmd.env_remove("UXC_CAP_SECRET")
        .env_remove("UXC_HOST")
        .env("UXC_ALLOW_ORACLE_SECRET", "1")
        .env("UXC_PORT", free.port().to_string())
        .stderr(Stdio::piped());
    if let Some(host) = host {
        cmd.env("UXC_HOST", host);
    }
    let mut child = cmd.spawn().unwrap();
    let mut log = BufReader::new(child.stderr.take().unwrap()).lines();
    let addr = log
        .find_map(|line| {
            line.unwrap()
                .strip_prefix("uxc_peer listening on http://")
                .map(String::from)
        })
        .expect("the peer did not start");
    Running {
        child,
        addr,
        _log: log,
    }
}

fn send(addr: &str, request: &str, wait: u64) -> TcpStream {
    let mut stream = TcpStream::connect(addr).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(wait)))
        .unwrap();
    stream.write_all(request.as_bytes()).unwrap();
    stream
}

fn answer(mut stream: TcpStream) -> String {
    let mut text = String::new();
    stream
        .read_to_string(&mut text)
        .expect("no answer in time");
    text
}

#[test]
fn listens_on_loopback_by_default() {
    let peer = start(None);
    assert!(peer.addr.starts_with("127.0.0.1:"), "{}", peer.addr);
}

#[test]
fn an_unfinished_request_holds_up_nobody_and_ends() {
    let peer = start(Some("127.0.0.1"));
    let unfinished: Vec<TcpStream> = (0..3)
        .map(|_| {
            let head = "POST /ux-channel/action HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2000\r\n\r\n";
            send(&peer.addr, head, 20)
        })
        .collect();

    let get = format!(
        "GET /ux-channel/health HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n\r\n",
        peer.addr
    );
    let health = answer(send(&peer.addr, &get, 3));
    assert!(health.starts_with("HTTP/1.1 200"), "{health}");

    for stream in unfinished {
        assert_eq!(answer(stream), "");
    }
}

#[test]
fn a_request_with_two_readings_is_refused() {
    let peer = start(Some("127.0.0.1"));
    let long = format!("X: {}\r\n", "a".repeat(30_000));
    for (headers, status) in [
        ("Transfer-Encoding: chunked\r\n", "411"),
        ("Content-Length: 5\r\nTransfer-Encoding: chunked\r\n", "411"),
        ("Transfer-Encoding: chunked\r\nContent-Length: 5\r\n", "411"),
        ("Content-Length: 5\r\nContent-Length: 6\r\n", "400"),
        ("Content-Length: 5\r\nContent-Length: 5\r\n", "400"),
        ("Content-Length: +5\r\n", "400"),
        ("Content-Length: 5, 5\r\n", "400"),
        ("Content-Length:\r\n", "400"),
        ("Content-Length: 99999999999999999999999\r\n", "400"),
        ("Content-Length : 5\r\n", "400"),
        ("X: a\r\n Content-Length: 5\r\n", "400"),
        ("X: a\nContent-Length: 5\r\n", "400"),
        ("no colon\r\n", "400"),
        ("Content-Length: 300000\r\n", "413"),
        (long.as_str(), "431"),
    ] {
        let post = format!("POST /ux-channel/action HTTP/1.1\r\nHost: localhost\r\n{headers}\r\n");
        let refused = answer(send(&peer.addr, &post, 20));
        let shown = &headers[..headers.len().min(60)];
        assert!(
            refused.starts_with(&format!("HTTP/1.1 {status} ")),
            "{shown:?}: {refused}"
        );
    }
    for line in ["GET /ux-channel/health", "GET  / HTTP/1.1", "GET / HTTP/2.0"] {
        let refused = answer(send(&peer.addr, &format!("{line}\r\nHost: localhost\r\n\r\n"), 20));
        assert!(refused.starts_with("HTTP/1.1 400 "), "{line}: {refused}");
    }
}

#[test]
fn one_connection_gets_one_answer() {
    let peer = start(Some("127.0.0.1"));
    let get = format!("GET /ux-channel/health HTTP/1.1\r\nHost: {}\r\n\r\n", peer.addr);
    let text = answer(send(&peer.addr, &get.repeat(2), 20));
    assert_eq!(text.matches("HTTP/1.1 200").count(), 1, "{text}");
}

#[test]
fn only_the_pages_of_the_peer_may_use_it() {
    let peer = start(Some("127.0.0.1"));
    let own = peer.addr.as_str();
    let port = own.rsplit(':').next().unwrap();
    let named = format!("LocalHost:{port}");
    let body = r#"{"v":"1","action":"Counter.get","args":{}}"#;
    let ask = |line: &str, headers: &str| {
        let length = if line.starts_with("POST") { body } else { "" };
        let text = format!(
            "{line} HTTP/1.1\r\n{headers}Content-Length: {}\r\n\r\n{length}",
            length.len()
        );
        answer(send(own, &text, 20))
    };
    let get = "GET /";
    let post = "POST /ux-channel/action";

    for (line, headers) in [
        (get, format!("Host: {own}\r\n")),
        (get, format!("Host: {named}\r\n")),
        (post, format!("Host: {own}\r\n")),
        (post, format!("Host: {own}\r\nOrigin: http://{own}\r\n")),
        (post, format!("Host: {named}\r\nOrigin: http://{named}\r\n")),
    ] {
        let text = ask(line, &headers);
        assert!(text.starts_with("HTTP/1.1 200 "), "{line} {headers}: {text}");
        assert!(!text.to_lowercase().contains("access-control"), "{text}");
    }
    for (line, headers, status) in [
        (get, format!("Host: example.org:{port}\r\n"), 403),
        (get, "Host: 127.0.0.1:1\r\n".to_string(), 403),
        (get, "Host: localhost\r\n".to_string(), 403),
        (get, String::new(), 400),
        (get, format!("Host: {own}\r\nHost: {own}\r\n"), 400),
        (post, format!("Host: example.org:{port}\r\nOrigin: http://example.org:{port}\r\n"), 403),
        (post, format!("Host: {own}\r\nOrigin: http://example.org\r\n"), 403),
        (post, format!("Host: {own}\r\nOrigin: https://{own}\r\n"), 403),
        (post, format!("Host: {own}\r\nOrigin: null\r\n"), 403),
        (post, format!("Host: {own}\r\nOrigin: http://{own}\r\nOrigin: null\r\n"), 400),
    ] {
        let text = ask(line, &headers);
        assert!(
            text.starts_with(&format!("HTTP/1.1 {status} ")),
            "{line} {headers}: {text}"
        );
    }
}

#[test]
fn a_connection_over_the_limit_is_closed() {
    let peer = start(Some("127.0.0.1"));
    let _open: Vec<TcpStream> = (0..64).map(|_| send(&peer.addr, "GET", 20)).collect();
    // Well before the 5 seconds of the open ones are over.
    assert_eq!(answer(send(&peer.addr, "", 3)), "");
}

#[test]
fn a_cap_bound_to_a_subject_is_refused_without_using_it_up() {
    let peer = Peer::with_oracle();
    let args = json!({"sku": "x", "qty": 1});
    for subject in ["user:42", ""] {
        let cap = peer
            .caps
            .mint_once("Cart.add", &args, Some(subject), None, None)
            .unwrap();
        let intent = json!({"v": "1", "action": "Cart.add", "args": args, "cap": cap});
        let body = serde_json::to_vec(&intent).unwrap();
        for _ in 0..2 {
            let out = peer.handle_json(&body).unwrap();
            let result: serde_json::Value = serde_json::from_slice(&out).unwrap();
            assert_eq!(result["error"]["code"], "unauthorized");
            assert_eq!(result["error"]["message"], "capability principal mismatch");
        }
    }
}
