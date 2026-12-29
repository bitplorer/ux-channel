//! Who may use the demo peer, and that one client cannot hold it up.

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
    stream.read_to_string(&mut text).expect("no answer in time");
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
            let head = "POST /ux-channel/action HTTP/1.1\r\nHost: x\r\nContent-Length: 2000\r\n\r\n";
            send(&peer.addr, head, 20)
        })
        .collect();

    let get = "GET /ux-channel/health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n";
    let health = answer(send(&peer.addr, get, 3));
    assert!(health.starts_with("HTTP/1.1 200"), "{health}");

    for stream in unfinished {
        assert_eq!(answer(stream), "");
    }
}

#[test]
fn a_body_without_a_length_is_refused() {
    let peer = start(Some("127.0.0.1"));
    let post = "POST /ux-channel/action HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n";
    let refused = answer(send(&peer.addr, post, 20));
    assert!(refused.starts_with("HTTP/1.1 411"), "{refused}");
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
