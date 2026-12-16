"""Persistent loopback CDP multiplexer so daily Chrome (`DevToolsActivePort`) prompts only ONCE.

Modern Chrome (`chrome://inspect/#remote-debugging`) shows an interactive "Allow debugging?" dialog
on every new incoming WebSocket connection to `DevToolsActivePort`. Short-lived CLI processes would
otherwise trigger a fresh popup on every command.

This module holds ONE user-authorized Browser WebSocket alive in a local `127.0.0.1` background
process (guarded by a `0600` random bearer token in `~/.webfossil/daily-bridge.json`) and
multiplexes unlimited CLI/MCP tab operations over it via `Target.attachToTarget(flatten=True)`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from webfossil.browser import candidate_active_port_files
from webfossil.capture import MinimalCdpSocket, encode_ws_frame, read_ws_frame

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def default_bridge_state_file() -> Path:
    override = os.environ.get("WEBFOSSIL_BRIDGE_STATE_FILE", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".webfossil" / "daily-bridge.json"


def _encode_server_ws_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """Encode an unmasked server-to-client RFC 6455 frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + payload


class _ClientSink:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.lock = threading.Lock()

    def send_json(self, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        frame = _encode_server_ws_frame(raw, opcode=0x1)
        with self.lock:
            self.sock.sendall(frame)


class CdpMultiplexBridge:
    """Holds 1 Browser WebSocket open and multiplexes page sessions via `flatten=True`."""

    def __init__(self, upstream_ws: str, token: str | None = None, connect_timeout: float = 30.0):
        self.upstream_ws = upstream_ws
        self.token = token or secrets.token_hex(24)
        self._cdp = MinimalCdpSocket(upstream_ws, timeout=connect_timeout)
        self._cdp._sock.settimeout(None)
        try:
            self._cdp._sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        self._send_lock = threading.Lock()
        self._next_id = 100
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._sessions: dict[str, _ClientSink] = {}
        self._sessions_lock = threading.Lock()
        self._stop_event = threading.Event()

        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(16)
        self.port: int = self._srv.getsockname()[1]

        self._reader_thread = threading.Thread(target=self._upstream_reader_loop, daemon=True)
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)

    def start(self) -> None:
        # Verify initial permission handshake succeeds before advertising ready state
        self._cdp.call("Target.getTargets")
        self._reader_thread.start()
        self._accept_thread.start()
        self._heartbeat_thread.start()

    def _heartbeat_loop(self) -> None:
        """Send periodic RFC 6455 Ping frames so idle sessions never expire while Chrome is open."""
        while not self._stop_event.wait(45.0):
            try:
                with self._send_lock:
                    self._cdp._sock.sendall(encode_ws_frame(b"wf-ka", opcode=0x9))
            except OSError:
                self.close()
                break

    def wait_forever(self) -> None:
        while not self._stop_event.is_set():
            time.sleep(0.25)

    def close(self) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        try:
            self._srv.close()
        except OSError:
            pass
        try:
            self._cdp.close()
        except OSError:
            pass

    def call_upstream(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._send_lock:
            req_id = self._next_id
            self._next_id += 1
            self._pending[req_id] = q
            msg: dict[str, Any] = {"id": req_id, "method": method, "params": params or {}}
            if session_id:
                msg["sessionId"] = session_id
            self._cdp.send_json(msg)

        try:
            reply = q.get(timeout=timeout)
        finally:
            with self._send_lock:
                self._pending.pop(req_id, None)
        return reply

    def _upstream_reader_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                raw = self._cdp.recv_text()
                msg = json.loads(raw)
                req_id = msg.get("id")
                if isinstance(req_id, int):
                    with self._send_lock:
                        waiter = self._pending.get(req_id)
                    if waiter is not None:
                        waiter.put(msg)
                    continue

                sid = msg.get("sessionId")
                if isinstance(sid, str) and "method" in msg:
                    with self._sessions_lock:
                        sink = self._sessions.get(sid)
                    if sink is not None:
                        forwarded = {k: v for k, v in msg.items() if k != "sessionId"}
                        try:
                            sink.send_json(forwarded)
                        except OSError:
                            pass
        except Exception:
            pass
        finally:
            # Fail any in-flight RPCs cleanly if browser disconnected
            with self._send_lock:
                for waiter in self._pending.values():
                    waiter.put({"error": {"code": -32000, "message": "Upstream Chrome closed"}})
            self.close()

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(conn,), daemon=True)
            t.start()

    def _send_http_json(self, conn: socket.socket, status: str, obj: dict[str, Any]) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        hdr = (
            f"HTTP/1.1 {status}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(hdr + body)

    def _handle_client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(10.0)
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(2048)
                if not chunk:
                    return
                buf.extend(chunk)
                if len(buf) > 16384:
                    return

            header_text = bytes(buf).split(b"\r\n\r\n", 1)[0].decode("latin-1")
            lines = header_text.split("\r\n")
            if not lines:
                return
            parts = lines[0].split()
            if len(parts) < 2:
                return
            http_method, raw_path = parts[0].upper(), parts[1]

            prefix = f"/{self.token}/"
            if not raw_path.startswith(prefix):
                self._send_http_json(conn, "403 Forbidden", {"ok": False, "error": "forbidden"})
                return

            subpath = raw_path[len(prefix) :]
            if subpath == "pages" and http_method == "GET":
                res = self.call_upstream("Target.getTargets")
                infos = res.get("result", {}).get("targetInfos", [])
                pages = [
                    {
                        "targetId": str(t["targetId"]),
                        "title": str(t.get("title", "")),
                        "url": str(t.get("url", "")),
                        "ws": f"ws://127.0.0.1:{self.port}/{self.token}/page/{t['targetId']}",
                    }
                    for t in infos
                    if isinstance(t, dict) and t.get("type") == "page" and t.get("targetId")
                ]
                self._send_http_json(
                    conn,
                    "200 OK",
                    {
                        "ok": True,
                        "reachable": True,
                        "mode": "persistent_daily_bridge",
                        "bridge_port": self.port,
                        "upstream_ws": self.upstream_ws,
                        "pages": pages,
                    },
                )
                return

            if subpath == "shutdown" and http_method == "POST":
                self._send_http_json(conn, "200 OK", {"ok": True})
                self.close()
                return

            if subpath.startswith("page/"):
                target_id = subpath[len("page/") :].split("?", 1)[0]
                ws_key = ""
                for ln in lines[1:]:
                    if ln.lower().startswith("sec-websocket-key:"):
                        ws_key = ln.split(":", 1)[1].strip()
                if not ws_key or not target_id:
                    return
                accept = base64.b64encode(
                    hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
                ).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                self._proxy_ws_page_session(conn, target_id)
                return

            self._send_http_json(conn, "404 Not Found", {"ok": False})

    def _proxy_ws_page_session(self, conn: socket.socket, target_id: str) -> None:
        attach = self.call_upstream(
            "Target.attachToTarget",
            {"targetId": target_id, "flatten": True},
        )
        session_id = str(attach.get("result", {}).get("sessionId", ""))
        if not session_id:
            return

        sink = _ClientSink(conn)
        with self._sessions_lock:
            self._sessions[session_id] = sink

        conn.settimeout(None)
        try:
            fragments = bytearray()
            while not self._stop_event.is_set():
                fin, opcode, payload = read_ws_frame(conn)
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    with sink.lock:
                        conn.sendall(_encode_server_ws_frame(payload, opcode=0xA))
                    continue
                if opcode in (0x1, 0x0):
                    fragments.extend(payload)
                    if not fin:
                        continue
                    req = json.loads(fragments.decode("utf-8"))
                    fragments.clear()
                    client_id = req.get("id")
                    method = str(req.get("method", ""))
                    params = req.get("params") or {}
                    up_reply = self.call_upstream(
                        method,
                        params,
                        session_id=session_id,
                        timeout=25.0,
                    )
                    out: dict[str, Any] = {"id": client_id}
                    if "error" in up_reply:
                        out["error"] = up_reply["error"]
                    else:
                        out["result"] = up_reply.get("result", {})
                    sink.send_json(out)
        except Exception:
            pass
        finally:
            with self._sessions_lock:
                self._sessions.pop(session_id, None)
            try:
                self.call_upstream(
                    "Target.detachFromTarget",
                    {"sessionId": session_id},
                    timeout=2.0,
                )
            except Exception:
                pass


def read_active_port_ws(extra_port_files: list[Path] | None = None) -> tuple[Path, str] | None:
    """Passively read `DevToolsActivePort` file on disk WITHOUT opening any WebSocket (0 popup!)."""
    files = list(extra_port_files or []) + candidate_active_port_files()
    for dt_file in files:
        if not dt_file.is_file():
            continue
        try:
            lines = [
                ln.strip() for ln in dt_file.read_text(encoding="utf-8").splitlines() if ln.strip()
            ]
            if len(lines) >= 2 and lines[0].isdigit():
                port = int(lines[0])
                ws_path = lines[1] if lines[1].startswith("/") else f"/{lines[1]}"
                return dt_file, f"ws://127.0.0.1:{port}{ws_path}"
        except OSError:
            continue
    return None


def query_running_bridge(state_file: Path | None = None) -> dict[str, Any] | None:
    """Query the already-authorized persistent local bridge if running (0 Chrome popups!)."""
    sf = state_file or default_bridge_state_file()
    if not sf.is_file():
        return None
    try:
        meta = json.loads(sf.read_text(encoding="utf-8"))
        port = int(meta["port"])
        token = str(meta["token"])
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/{token}/pages",
            timeout=1.5,
        ) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and data.get("ok"):
                return data
    except Exception:
        try:
            sf.unlink(missing_ok=True)
        except OSError:
            pass
    return None


def stop_running_bridge(state_file: Path | None = None) -> bool:
    """Gracefully shut down the local daily-Chrome persistent bridge."""
    sf = state_file or default_bridge_state_file()
    if not sf.is_file():
        return False
    stopped = False
    try:
        meta = json.loads(sf.read_text(encoding="utf-8"))
        req = urllib.request.Request(
            f"http://127.0.0.1:{int(meta['port'])}/{meta['token']}/shutdown",
            method="POST",
            data=b"{}",
        )
        with urllib.request.urlopen(req, timeout=2.0):
            stopped = True
    except Exception:
        pass
    finally:
        sf.unlink(missing_ok=True)
    return stopped


def start_persistent_bridge_daemon(
    upstream_ws: str | None = None,
    *,
    state_file: Path | None = None,
    wait_sec: float = 35.0,
) -> dict[str, Any]:
    """Start background bridge daemon so user clicks 'Allow' in Chrome ONCE for all future calls."""
    sf = state_file or default_bridge_state_file()
    existing = query_running_bridge(sf)
    if existing and (upstream_ws is None or existing.get("upstream_ws") == upstream_ws):
        existing["reused_existing"] = True
        return existing

    stop_running_bridge(sf)
    target_ws = upstream_ws
    if not target_ws:
        found = read_active_port_ws()
        if not found:
            raise RuntimeError(
                "DevToolsActivePort not found. Open chrome://inspect/#remote-debugging in your "
                "daily Chrome and check the box first."
            )
        _, target_ws = found

    sf.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(sf.parent, 0o700)

    subprocess.Popen(
        [
            sys.executable,
            "-m",
            "webfossil.cdp_bridge",
            "--upstream-ws",
            target_ws,
            "--state-file",
            str(sf),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=(os.name != "nt"),
    )

    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        st = query_running_bridge(sf)
        if st is not None:
            st["reused_existing"] = False
            return st
        time.sleep(0.25)

    raise RuntimeError(
        f"Timed out waiting ({wait_sec}s) for Chrome remote-debugging approval. "
        "Please click 'Allow / 允许' on the Chrome popup."
    )


def _daemon_main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--upstream-ws", required=True)
    p.add_argument("--state-file", required=True)
    args = p.parse_args(argv)

    sf = Path(args.state_file)
    bridge = CdpMultiplexBridge(args.upstream_ws, connect_timeout=35.0)
    try:
        bridge.start()
        sf.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "pid": os.getpid(),
            "port": bridge.port,
            "token": bridge.token,
            "upstream_ws": args.upstream_ws,
        }
        sf.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        if os.name != "nt":
            os.chmod(sf, 0o600)
        bridge.wait_forever()
    finally:
        bridge.close()
        sf.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_daemon_main())
