"""Tests for RFC 6455 CDP WebSocket framing, Skill bundle security/execution, and CLI E2E."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import struct
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from webfossil.capture import MinimalCdpSocket, encode_ws_frame, read_ws_frame
from webfossil.cli import main as cli_main
from webfossil.demo_target import DemoPortalServer, build_realistic_noisy_har
from webfossil.exporter import sanitize_skill_slug


def _encode_server_frame(payload: bytes, opcode: int = 0x1, fin: bool = True) -> bytes:
    first = (0x80 if fin else 0x00) | opcode
    header = bytearray([first])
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


def test_rfc6455_ws_framing_and_cdp_handshake_ping_fragmentation() -> None:
    # Verify 7-bit, 16-bit (126), and 64-bit (127) frame round-trips.
    # Note: macOS socketpair default buffer is ~8 KiB, so send large frames on a writer thread
    # to avoid single-thread sendall() blocking before the reader drains s2.
    for length in (10, 300, 70000):
        data = b"x" * length
        raw_frame = encode_ws_frame(data, opcode=0x1)
        s1, s2 = socket.socketpair()
        try:
            writer = threading.Thread(target=s1.sendall, args=(raw_frame,), daemon=True)
            writer.start()
            fin, opcode, decoded = read_ws_frame(s2)
            writer.join(timeout=2.0)
            assert fin is True
            assert opcode == 0x1
            assert decoded == data
        finally:
            s1.close()
            s2.close()

    # Spin up local loopback mock CDP WebSocket server (handshake, Ping->Pong, fragmented JSON)
    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(1)
    port = srv_sock.getsockname()[1]
    pong_received = threading.Event()

    def _mock_cdp_server() -> None:
        conn, _ = srv_sock.accept()
        with conn:
            req_data = b""
            while b"\r\n\r\n" not in req_data:
                req_data += conn.recv(1024)
            key = ""
            for line in req_data.decode("latin-1").split("\r\n"):
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            ).decode()
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            # Read client RPC call
            _, _, payload = read_ws_frame(conn)
            rpc = json.loads(payload.decode("utf-8"))
            # Send a Ping first
            conn.sendall(_encode_server_frame(b"hb", opcode=0x9))
            _, pong_op, pong_body = read_ws_frame(conn)
            if pong_op == 0xA and pong_body == b"hb":
                pong_received.set()

            # Reply with 2 fragmented text frames
            reply_bytes = json.dumps({"id": rpc["id"], "result": {"ok": True}}).encode("utf-8")
            mid = len(reply_bytes) // 2
            conn.sendall(_encode_server_frame(reply_bytes[:mid], opcode=0x1, fin=False))
            conn.sendall(_encode_server_frame(reply_bytes[mid:], opcode=0x0, fin=True))

    t = threading.Thread(target=_mock_cdp_server, daemon=True)
    t.start()
    try:
        with MinimalCdpSocket(f"ws://127.0.0.1:{port}/devtools/page/1") as cdp:
            res = cdp.call("Network.enable")
            assert res == {"ok": True}
            assert pong_received.wait(timeout=2.0)
    finally:
        srv_sock.close()
        t.join(timeout=2.0)


def test_skill_slug_blocks_empty_or_degenerate_names() -> None:
    with pytest.raises(ValueError):
        sanitize_skill_slug("...")
    assert sanitize_skill_slug("Refund Orders v1") == "refund-orders-v1"


def test_cli_full_lifecycle_and_exported_standalone_runner(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with DemoPortalServer() as portal:
        har_path = tmp_path / "capture.har"
        har_path.write_text(
            json.dumps(build_realistic_noisy_har(portal.base_url), ensure_ascii=False),
            encoding="utf-8",
        )
        fossil_out = tmp_path / "orders.fossil.json"

        # 1. inspect
        rc_ins = cli_main(["inspect", str(har_path), "--sample-text", "ORD-2026-9001"])
        assert rc_ins == 0
        assert "score=" in capsys.readouterr().out

        # 2. compile
        sample_json = json.dumps(
            [{"order_id": "ORD-2026-9001", "amount": 199.5, "reason": "尺码偏小申请换退"}],
            ensure_ascii=False,
        )
        rc_cmp = cli_main(
            [
                "compile",
                "--har",
                str(har_path),
                "--name",
                "portal-refunds",
                "--goal",
                "Fetch refund orders",
                "--samples",
                sample_json,
                "-o",
                str(fossil_out),
            ]
        )
        assert rc_cmp == 0
        capsys.readouterr()

        # 3. run --max-pages 5 --json (fetches both pages = 4 records)
        rc_run = cli_main(["run", str(fossil_out), "--max-pages", "5", "--json"])
        assert rc_run == 0
        run_payload = json.loads(capsys.readouterr().out)
        assert run_payload["ok"] is True
        assert run_payload["tokens_used"] == 0
        assert run_payload["pages_fetched"] == 2
        assert run_payload["count"] == 4

        # 4. export skill bundle & execute standalone script with Cookie injected via env
        skill_dir = tmp_path / "exported_skill"
        rc_exp = cli_main(["export", str(fossil_out), "--out-dir", str(skill_dir)])
        assert rc_exp == 0
        capsys.readouterr()

        skill_md_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        assert "name: portal-refunds" in skill_md_text
        # Ensure cookie was redacted by default in exported fossil
        exported_fossil_text = (skill_dir / "portal-refunds.fossil.json").read_text(
            encoding="utf-8"
        )
        assert "demo_valid_session" not in exported_fossil_text

        import os

        win_env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in ("SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP")
        }
        proc = subprocess.run(
            [sys.executable, str(skill_dir / "run_skill.py")],
            env={**win_env, "PATH": "", "WEBFOSSIL_AUTH_COOKIE": "sid=demo_valid_session"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        standalone_out = json.loads(proc.stdout)
        assert standalone_out["ok"] is True
        assert standalone_out["count"] == 2
        assert standalone_out["records"][0]["amount"] == 199.5

    # 5. built-in demo command
    buf = io.StringIO()
    assert buf.getvalue() == ""
    rc_demo = cli_main(["demo"])
    assert rc_demo == 0
