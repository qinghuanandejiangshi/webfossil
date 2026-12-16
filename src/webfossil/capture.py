"""Traffic capture layer: HAR importer & zero-dependency local Chrome CDP client."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from webfossil.models import CapturedExchange

_STATIC_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    ".css",
    ".map",
    ".mp4",
    ".webm",
    ".mp3",
)
_NOISE_MIME_PREFIXES = ("image/", "font/", "audio/", "video/", "text/css")
_TRACKING_DOMAINS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "clarity.ms",
    "sentry.io",
    "hotjar.com",
    "mixpanel.com",
    "segment.io",
    "hm.baidu.com",
    "datadoghq.com",
)


def is_noise_exchange(method: str, url: str, mime_type: str = "", body: str = "") -> bool:
    """Filter out static assets, preflight requests, and analytics telemetry noise."""
    method_upper = method.upper()
    if method_upper in ("OPTIONS", "HEAD"):
        return True

    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()

    if any(host == dom or host.endswith(f".{dom}") for dom in _TRACKING_DOMAINS):
        return True
    if path.endswith(_STATIC_EXTENSIONS):
        return True

    mime_lower = mime_type.lower()
    if mime_lower.startswith(_NOISE_MIME_PREFIXES):
        return True

    if path.endswith(".js") and "json" not in mime_lower:
        stripped = body.lstrip()
        if not stripped.startswith(("{", "[")):
            return True

    return False


def load_har_exchanges(
    har_source: str | Path | dict[str, Any],
    *,
    include_noise: bool = False,
) -> list[CapturedExchange]:
    """Load HTTP exchanges from a HAR 1.2 file or parsed dictionary."""
    if isinstance(har_source, (str, Path)):
        raw = json.loads(Path(har_source).read_text(encoding="utf-8"))
    else:
        raw = har_source

    entries = raw.get("log", {}).get("entries", [])
    exchanges: list[CapturedExchange] = []

    for idx, entry in enumerate(entries):
        req = entry.get("request", {})
        resp = entry.get("response", {})
        method = str(req.get("method", "GET")).upper()
        url = str(req.get("url", ""))
        if not url:
            continue

        content = resp.get("content", {})
        mime_type = str(content.get("mimeType", ""))
        raw_text = content.get("text", "")
        encoding = str(content.get("encoding", "")).lower()

        if isinstance(raw_text, str) and raw_text:
            if encoding == "base64":
                try:
                    body = base64.b64decode(raw_text).decode("utf-8")
                except (ValueError, UnicodeDecodeError):
                    continue
            else:
                body = raw_text
        else:
            body = ""

        if not include_noise and is_noise_exchange(method, url, mime_type, body):
            continue

        req_headers = {
            str(h["name"]): str(h.get("value", ""))
            for h in req.get("headers", [])
            if isinstance(h, dict) and h.get("name")
        }
        resp_headers = {
            str(h["name"]): str(h.get("value", ""))
            for h in resp.get("headers", [])
            if isinstance(h, dict) and h.get("name")
        }

        # Reconstruct Cookie header if HAR separated cookies array and stripped header
        if not any(k.lower() == "cookie" for k in req_headers) and req.get("cookies"):
            cookie_pairs = [
                f"{c['name']}={c.get('value', '')}"
                for c in req.get("cookies", [])
                if isinstance(c, dict) and c.get("name")
            ]
            if cookie_pairs:
                req_headers["Cookie"] = "; ".join(cookie_pairs)

        post_data = req.get("postData")
        req_body = (
            str(post_data["text"]) if isinstance(post_data, dict) and "text" in post_data else None
        )

        exchanges.append(
            CapturedExchange(
                exchange_id=f"har-{idx}",
                method=method,
                url=url,
                request_headers=req_headers,
                request_body=req_body,
                status_code=int(resp.get("status", 200)),
                response_headers=resp_headers,
                response_body=body,
                mime_type=mime_type,
                duration_ms=float(entry.get("time", 0.0) or 0.0),
            )
        )

    return exchanges


# ---------------------------------------------------------------------------
# Minimal RFC 6455 Local WebSocket Client for Chrome DevTools Protocol (CDP)
# ---------------------------------------------------------------------------

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def encode_ws_frame(payload: bytes, opcode: int = 0x1, mask_key: bytes | None = None) -> bytes:
    """Encode a client-to-server masked RFC 6455 WebSocket frame."""
    mask = mask_key if mask_key is not None else os.urandom(4)
    if len(mask) != 4:
        raise ValueError("WebSocket mask key must be 4 bytes")

    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))

    header.extend(mask)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < n:
        piece = sock.recv(n - len(chunks))
        if not piece:
            raise ConnectionError("WebSocket closed unexpectedly while reading frame")
        chunks.extend(piece)
    return bytes(chunks)


def read_ws_frame(sock: socket.socket) -> tuple[bool, int, bytes]:
    """Read a single RFC 6455 frame returning (fin, opcode, payload)."""
    first_two = _recv_exact(sock, 2)
    fin = bool(first_two[0] & 0x80)
    opcode = first_two[0] & 0x0F
    is_masked = bool(first_two[1] & 0x80)
    length = first_two[1] & 0x7F

    if length == 126:
        length = struct.unpack("!H", _recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(sock, 8))[0]

    mask_key = _recv_exact(sock, 4) if is_masked else b""
    payload = _recv_exact(sock, length) if length > 0 else b""
    if is_masked:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return fin, opcode, payload


class MinimalCdpSocket:
    """Lightweight RFC 6455 loopback client tailored for local Chrome CDP sessions."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlsplit(ws_url)
        if parsed.scheme != "ws":
            raise ValueError(f"Only local ws:// CDP endpoints are supported, got: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 9222
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._handshake(host, port, path)
        self._next_id = 1

    def _handshake(self, host: str, port: int, path: str) -> None:
        raw_key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((raw_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {raw_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(1024)
            if not chunk:
                raise ConnectionError("CDP handshake failed: empty response")
            buf.extend(chunk)
            if len(buf) > 16384:
                raise ConnectionError("CDP handshake headers exceeded 16 KiB")

        header_text = bytes(buf).split(b"\r\n\r\n", 1)[0].decode("latin-1")
        lines = header_text.split("\r\n")
        if not lines or "101" not in lines[0]:
            raise ConnectionError(f"CDP WebSocket upgrade rejected: {lines[0] if lines else ''}")

        headers_map: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers_map[k.strip().lower()] = v.strip()
        if headers_map.get("sec-websocket-accept") != expected_accept:
            raise ConnectionError("CDP WebSocket Sec-WebSocket-Accept mismatch")

    def recv_text(self) -> str:
        fragments = bytearray()
        while True:
            fin, opcode, payload = read_ws_frame(self._sock)
            if opcode == 0x8:  # Close
                raise ConnectionError("CDP WebSocket closed by browser")
            if opcode == 0x9:  # Ping -> Pong
                self._sock.sendall(encode_ws_frame(payload, opcode=0xA))
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode in (0x1, 0x0):
                fragments.extend(payload)
                if fin:
                    return fragments.decode("utf-8")

    def send_json(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._sock.sendall(encode_ws_frame(raw, opcode=0x1))

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        event_sink: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        self.send_json({"id": req_id, "method": method, "params": params or {}})
        while True:
            msg = json.loads(self.recv_text())
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error calling {method}: {msg['error']}")
                return dict(msg.get("result", {}))
            if event_sink is not None and "method" in msg:
                event_sink.append(msg)

    def close(self) -> None:
        try:
            self._sock.sendall(encode_ws_frame(b"", opcode=0x8))
        except OSError:
            pass
        finally:
            self._sock.close()

    def __enter__(self) -> MinimalCdpSocket:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def discover_cdp_page_ws(
    cdp_endpoint: str = "auto",
    target_url_hint: str | None = None,
) -> str:
    """Find the best matching page WebSocket URL from daily Chrome (`auto`) or explicit CDP port."""
    if cdp_endpoint.startswith("ws://"):
        return cdp_endpoint

    pages: list[dict[str, Any]] = []

    if cdp_endpoint.strip().lower() == "auto":
        from webfossil.browser import discover_active_browser_ws, probe_cdp_status

        active_main = discover_active_browser_ws()
        if active_main and active_main.get("pages"):
            pages = [
                {"url": p["url"], "webSocketDebuggerUrl": p["ws"]} for p in active_main["pages"]
            ]
        else:
            fallback = probe_cdp_status("http://127.0.0.1:9222")
            if fallback.get("reachable") and fallback.get("pages"):
                pages = [
                    {"url": p["url"], "webSocketDebuggerUrl": p["ws"]}
                    for p in fallback["pages"]
                    if p.get("ws")
                ]
        if not pages:
            raise RuntimeError(
                "No active local Chrome session found in 'auto' mode. Either:\n"
                "  1) Open chrome://inspect/#remote-debugging in daily Chrome and enable it, OR\n"
                "  2) Run `webfossil browser` to launch persistent Chrome on 127.0.0.1:9222."
            )
    else:
        list_url = cdp_endpoint.rstrip("/") + "/json/list"
        with urllib.request.urlopen(list_url, timeout=3.0) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
        pages = [
            t
            for t in targets
            if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")
        ]
        if not pages:
            raise RuntimeError(f"No debuggable Chrome page tabs found at {list_url}")

    if target_url_hint:
        hint_host = (urllib.parse.urlsplit(target_url_hint).hostname or target_url_hint).lower()
        for page in pages:
            if hint_host and hint_host in str(page.get("url", "")).lower():
                return str(page["webSocketDebuggerUrl"])

    # Prefer non-blank, non-chrome:// user tabs over internal pages
    for page in pages:
        u = str(page.get("url", ""))
        if u.startswith(("http://", "https://")):
            return str(page["webSocketDebuggerUrl"])

    return str(pages[0]["webSocketDebuggerUrl"])


def capture_via_cdp(
    cdp_endpoint: str = "http://127.0.0.1:9222",
    *,
    navigate_url: str | None = None,
    duration_sec: float = 4.0,
    include_noise: bool = False,
    interactive: bool = False,
    click_selector: str | None = None,
    fill_inputs: list[tuple[str, str]] | None = None,
) -> list[CapturedExchange]:
    """Capture live network exchanges (load, form fill, CSS-selector click, or interactive)."""
    ws_url = discover_cdp_page_ws(cdp_endpoint, target_url_hint=navigate_url)
    events: list[dict[str, Any]] = []

    with MinimalCdpSocket(ws_url, timeout=max(10.0, duration_sec + 5.0)) as cdp:
        cdp.call("Network.enable", {}, event_sink=events)
        if navigate_url:
            cdp.call("Page.enable", {}, event_sink=events)
            cdp.call("Page.navigate", {"url": navigate_url}, event_sink=events)
            if fill_inputs or click_selector or interactive:
                # Settle initial load before clearing buffer so only the delta action is recorded!
                settle_until = time.monotonic() + 1.5
                cdp._sock.settimeout(0.3)
                while time.monotonic() < settle_until:
                    try:
                        cdp.recv_text()
                    except TimeoutError:
                        continue
                events.clear()

        last_filled_selector: str | None = None
        if fill_inputs:
            cdp._sock.settimeout(5.0)
            for selector, text_val in fill_inputs:
                sel_json = json.dumps(selector)
                val_json = json.dumps(text_val, ensure_ascii=False)
                fill_js = f"""
                (() => {{
                  const el = document.querySelector({sel_json});
                  if (!el) throw new Error('Input selector not found: ' + {sel_json});
                  el.focus();
                  const setter = Object.getOwnPropertyDescriptor(
                    window.HTMLInputElement.prototype, 'value'
                  )?.set;
                  if (setter && el instanceof window.HTMLInputElement) {{
                    setter.call(el, {val_json});
                  }} else {{
                    el.value = {val_json};
                  }}
                  el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                  el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                  return true;
                }})()
                """
                res_fill = cdp.call(
                    "Runtime.evaluate",
                    {"expression": fill_js, "returnByValue": True},
                    event_sink=events,
                )
                if "exceptionDetails" in res_fill:
                    raise RuntimeError(f"Failed --fill on {selector!r}: {res_fill}")
                last_filled_selector = selector

        if click_selector:
            cdp._sock.settimeout(5.0)
            if click_selector.upper() == "ENTER" and last_filled_selector:
                sel_json = json.dumps(last_filled_selector)
                enter_js = f"""
                (() => {{
                  const el = document.querySelector({sel_json});
                  if (!el) return false;
                  const init = {{
                    key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true
                  }};
                  el.dispatchEvent(new KeyboardEvent('keydown', init));
                  el.dispatchEvent(new KeyboardEvent('keypress', init));
                  el.dispatchEvent(new KeyboardEvent('keyup', init));
                  if (el.form) el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit();
                  return true;
                }})()
                """
                cdp.call(
                    "Runtime.evaluate",
                    {"expression": enter_js, "returnByValue": True},
                    event_sink=events,
                )
            else:
                sel_json = json.dumps(click_selector)
                res_clk = cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            f"(() => {{ const el = document.querySelector({sel_json}); "
                            "if (!el) throw new Error('Selector not found: ' + "
                            f"{sel_json}); el.click(); return true; }})()"
                        ),
                        "returnByValue": True,
                    },
                    event_sink=events,
                )
                if "exceptionDetails" in res_clk:
                    raise RuntimeError(f"Failed --click on {click_selector!r}: {res_clk}")

        if interactive:
            stop_flag = False
            import sys
            import threading

            print(
                f"🔴 Recording incremental network on [{ws_url}]...\n"
                "   Perform your click / filter / search in Chrome now, then press ENTER to stop: ",
                end="",
                flush=True,
                file=sys.stderr,
            )

            def _wait_enter() -> None:
                nonlocal stop_flag
                try:
                    sys.stdin.readline()
                finally:
                    stop_flag = True

            waiter = threading.Thread(target=_wait_enter, daemon=True)
            waiter.start()
            cdp._sock.settimeout(0.35)
            while not stop_flag:
                try:
                    events.append(json.loads(cdp.recv_text()))
                except TimeoutError:
                    continue
        else:
            deadline = time.monotonic() + duration_sec
            cdp._sock.settimeout(0.4)
            while time.monotonic() < deadline:
                try:
                    events.append(json.loads(cdp.recv_text()))
                except TimeoutError:
                    continue

        cdp._sock.settimeout(5.0)
        requests: dict[str, dict[str, Any]] = {}
        responses: dict[str, dict[str, Any]] = {}
        finished: set[str] = set()

        for ev in events:
            method = ev.get("method")
            params = ev.get("params", {})
            req_id = str(params.get("requestId", ""))
            if not req_id:
                continue
            if method == "Network.requestWillBeSent":
                requests[req_id] = params.get("request", {})
            elif method == "Network.responseReceived":
                responses[req_id] = params.get("response", {})
            elif method == "Network.loadingFinished":
                finished.add(req_id)

        exchanges: list[CapturedExchange] = []
        for req_id in finished:
            req = requests.get(req_id)
            resp = responses.get(req_id)
            if not req or not resp:
                continue

            http_method = str(req.get("method", "GET")).upper()
            url = str(req.get("url", ""))
            mime_type = str(resp.get("mimeType", ""))
            if not include_noise and is_noise_exchange(http_method, url, mime_type):
                continue

            try:
                body_res = cdp.call("Network.getResponseBody", {"requestId": req_id})
                raw_body = str(body_res.get("body", ""))
                if body_res.get("base64Encoded"):
                    body = base64.b64decode(raw_body).decode("utf-8")
                else:
                    body = raw_body
            except Exception:
                continue

            if not include_noise and is_noise_exchange(http_method, url, mime_type, body):
                continue

            exchanges.append(
                CapturedExchange(
                    exchange_id=f"cdp-{req_id}",
                    method=http_method,
                    url=url,
                    request_headers={str(k): str(v) for k, v in req.get("headers", {}).items()},
                    request_body=req.get("postData"),
                    status_code=int(resp.get("status", 200)),
                    response_headers={str(k): str(v) for k, v in resp.get("headers", {}).items()},
                    response_body=body,
                    mime_type=mime_type,
                )
            )
        return exchanges


def cdp_in_page_fetch(
    cdp_endpoint: str,
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    body: str | None = None,
    target_url_hint: str | None = None,
) -> tuple[int, dict[str, str], str]:
    """Execute L2 zero-token in-page `window.fetch` inside the browser tab context."""
    ws_url = discover_cdp_page_ws(cdp_endpoint, target_url_hint=target_url_hint or url)

    # Filter headers forbidden by browser Fetch spec (browser attaches cookies/origin automatically)
    forbidden = {"cookie", "host", "origin", "referer", "user-agent", "content-length"}
    safe_headers = {k: v for k, v in headers.items() if k.lower() not in forbidden}

    fetch_args = json.dumps(
        {
            "url": url,
            "method": method.upper(),
            "headers": safe_headers,
            "body": body if method.upper() not in ("GET", "HEAD") else None,
        },
        ensure_ascii=False,
    )
    js_expr = f"""
    (async () => {{
      const cfg = {fetch_args};
      const init = {{
        method: cfg.method,
        headers: cfg.headers,
        credentials: "include"
      }};
      if (cfg.body !== null) init.body = cfg.body;
      const resp = await window.fetch(cfg.url, init);
      const text = await resp.text();
      const hdrs = {{}};
      resp.headers.forEach((v, k) => {{ hdrs[k] = v; }});
      return {{ status: resp.status, headers: hdrs, body: text }};
    }})()
    """

    with MinimalCdpSocket(ws_url, timeout=15.0) as cdp:
        # Ensure the tab shares the same origin before calling `window.fetch` with credentials
        target_origin_split = urllib.parse.urlsplit(url)
        desired_origin = f"{target_origin_split.scheme}://{target_origin_split.netloc}".lower()
        loc_ev = cdp.call(
            "Runtime.evaluate",
            {"expression": "window.location.origin", "returnByValue": True},
        )
        cur_origin = str(loc_ev.get("result", {}).get("value", "")).lower()
        if desired_origin and cur_origin != desired_origin:
            nav_target = (
                target_url_hint
                if (target_url_hint and desired_origin in target_url_hint.lower())
                else desired_origin
            )
            cdp.call("Page.enable")
            cdp.call("Page.navigate", {"url": nav_target})
            time.sleep(1.2)

        res = cdp.call(
            "Runtime.evaluate",
            {
                "expression": js_expr,
                "awaitPromise": True,
                "returnByValue": True,
            },
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"L2 CDP fetch exception: {res['exceptionDetails']}")
        val = res.get("result", {}).get("value", {})
        if not isinstance(val, dict):
            raise RuntimeError(f"Unexpected L2 CDP fetch response: {res}")
        return (
            int(val.get("status", 0)),
            {str(k): str(v) for k, v in val.get("headers", {}).items()},
            str(val.get("body", "")),
        )


def cdp_in_page_fetch_bytes(
    cdp_endpoint: str,
    *,
    url: str,
    target_url_hint: str | None = None,
) -> bytes:
    """Download binary attachment bytes via Chrome's authenticated network stack."""
    ws_url = discover_cdp_page_ws(cdp_endpoint, target_url_hint=target_url_hint or url)
    url_json = json.dumps(url)
    js_expr = f"""
    (async () => {{
      const resp = await window.fetch({url_json}, {{ credentials: "include" }});
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const buf = await resp.arrayBuffer();
      const bytes = new Uint8Array(buf);
      let bin = "";
      const chunk = 0x8000;
      for (let i = 0; i < bytes.length; i += chunk) {{
        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
      }}
      return btoa(bin);
    }})()
    """
    with MinimalCdpSocket(ws_url, timeout=30.0) as cdp:
        res = cdp.call(
            "Runtime.evaluate",
            {"expression": js_expr, "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"CDP binary download failed for {url}: {res['exceptionDetails']}")
        b64 = str(res.get("result", {}).get("value", ""))
        return base64.b64decode(b64)


def sync_cdp_credentials(
    cdp_endpoint: str,
    target_url: str,
    *,
    want_bearer: bool = False,
) -> dict[str, str]:
    """Pull fresh Cookie and optional localStorage Bearer token from a live Chrome session."""
    ws_url = discover_cdp_page_ws(cdp_endpoint, target_url_hint=target_url)
    refreshed: dict[str, str] = {}

    with MinimalCdpSocket(ws_url, timeout=5.0) as cdp:
        cookie_res = cdp.call("Network.getCookies", {"urls": [target_url]})
        cookies = cookie_res.get("cookies", [])
        if isinstance(cookies, list) and cookies:
            pairs = [
                f"{c['name']}={c.get('value', '')}"
                for c in cookies
                if isinstance(c, dict) and c.get("name")
            ]
            if pairs:
                refreshed["Cookie"] = "; ".join(pairs)

        if want_bearer:
            token_js = """
            (() => {
              const keys = ["access_token", "token", "auth_token", "id_token", "jwt"];
              for (const store of [window.localStorage, window.sessionStorage]) {
                if (!store) continue;
                for (const k of keys) {
                  const v = store.getItem(k);
                  if (v && v.length > 16 && !v.startsWith("{")) return v;
                }
              }
              return "";
            })()
            """
            ev = cdp.call("Runtime.evaluate", {"expression": token_js, "returnByValue": True})
            tok = str(ev.get("result", {}).get("value", "")).strip().strip('"')
            if tok:
                refreshed["Authorization"] = (
                    tok if tok.lower().startswith("bearer ") else f"Bearer {tok}"
                )

    return refreshed
