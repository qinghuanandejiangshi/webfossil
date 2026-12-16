"""Generalizability test suite verifying site-agnostic protocols, encodings & value morphology."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from webfossil.learner import learn_fossil
from webfossil.models import CapturedExchange, PayloadSourceKind
from webfossil.runner import RawHttpResponse, _decode_body, run_fossil


def test_nextjs_app_router_rsc_flight_and_islands_data_props() -> None:
    # 1. Next.js 14/15/16 App Router `self.__next_f.push` RSC Flight stream (no __NEXT_DATA__)
    rsc_line = (
        '12:["$","div",null,{"products":['
        '{"sku":"P-901","price":49.9},{"sku":"P-902","price":79.0}]}]\n'
    )
    rsc_html = (
        "<!doctype html><html><body>"
        f"<script>self.__next_f=self.__next_f||[];self.__next_f.push([1,{json.dumps(rsc_line)}])</script>"
        "</body></html>"
    )
    ex_rsc = CapturedExchange(
        exchange_id="rsc-1",
        method="GET",
        url="https://modern-shop.example.com/catalog",
        response_body=rsc_html,
        mime_type="text/html",
    )
    f_rsc, _ = learn_fossil(
        [ex_rsc],
        name="rsc-catalog",
        goal="Extract SKU and price",
        use_llm=False,
    )
    assert f_rsc.extraction.source_kind == PayloadSourceKind.RSC_FLIGHT.value

    # 2. Islands / Inertia.js `data-props` escaped JSON attribute
    island_json = html.escape(
        json.dumps(
            {
                "papers": [
                    {"title": "Scaling Deterministic Web Agents", "upvotes": 142},
                    {"title": "Zero-Token Schema Healing", "upvotes": 98},
                ]
            }
        ),
        quote=True,
    )
    island_html = f'<html><body><div data-props="{island_json}"></div></body></html>'
    ex_isl = CapturedExchange(
        exchange_id="isl-1",
        method="GET",
        url="https://hub.example.com/papers",
        response_body=island_html,
        mime_type="text/html",
    )
    f_isl, _ = learn_fossil(
        [ex_isl],
        name="island-papers",
        goal="Extract paper title and score",
        use_llm=False,
    )
    assert f_isl.extraction.source_kind == PayloadSourceKind.EMBEDDED_JSON.value


def test_xml_atom_rss_and_ndjson_universal_unpacking() -> None:
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>v2.1.0</title>
        <link rel="alternate" href="https://example.com/releases/v2.1.0"/>
        <updated>2026-12-10T09:00:00Z</updated>
      </entry>
      <entry>
        <title>v2.0.9</title>
        <link rel="alternate" href="https://example.com/releases/v2.0.9"/>
        <updated>2026-12-01T09:00:00Z</updated>
      </entry>
    </feed>
    """
    ex_atom = CapturedExchange(
        exchange_id="atom-1",
        method="GET",
        url="https://example.com/releases.atom",
        response_body=atom_xml,
        mime_type="application/atom+xml",
    )
    f_atom, _ = learn_fossil(
        [ex_atom],
        name="releases-atom",
        goal="提取标题、时间和链接",
        use_llm=False,
    )
    assert f_atom.extraction.source_kind == PayloadSourceKind.XML_FEED.value

    ndjson_body = '{"event_id": "E-1", "amount": 12.5}\n{"event_id": "E-2", "amount": 34.0}\n'
    ex_nd = CapturedExchange(
        exchange_id="nd-1",
        method="GET",
        url="https://api.example.com/stream",
        response_body=ndjson_body,
        mime_type="application/x-ndjson",
    )
    f_nd, _ = learn_fossil(
        [ex_nd],
        name="stream-events",
        goal="提取编号和金额",
        use_llm=False,
    )
    assert f_nd.extraction.source_kind == PayloadSourceKind.NDJSON.value


def test_graphql_nested_typed_variables_pagination() -> None:
    """Verify multiple same-URL POST /graphql separation + typed integer `variables.page` paging."""
    gql_noise = CapturedExchange(
        exchange_id="g-noise",
        method="POST",
        url="https://api.example.com/graphql",
        request_headers={"Content-Type": "application/json"},
        request_body=json.dumps({"operationName": "Viewer", "query": "{ viewer { login } }"}),
        response_body=json.dumps({"data": {"viewer": {"login": "alice"}}}),
        mime_type="application/json",
    )
    gql_list = CapturedExchange(
        exchange_id="g-list",
        method="POST",
        url="https://api.example.com/graphql",
        request_headers={"Content-Type": "application/json"},
        request_body=json.dumps(
            {
                "operationName": "ListProjects",
                "query": (
                    "query($page:Int!){Page(page:$page){pageInfo{hasNextPage}items{name stars}}}"
                ),
                "variables": {"page": 1, "perPage": 2},
            }
        ),
        response_body=json.dumps(
            {
                "data": {
                    "Page": {
                        "pageInfo": {"hasNextPage": True, "lastPage": 2},
                        "items": [
                            {"name": "proj-a", "stars": 500},
                            {"name": "proj-b", "stars": 400},
                        ],
                    }
                }
            }
        ),
        mime_type="application/json",
    )
    fossil, _ = learn_fossil(
        [gql_noise, gql_list],
        name="gql-projects",
        goal="提取项目名称和星标",
        use_llm=False,
    )
    param_paths = {p.name: p.path_or_key for p in fossil.request.params}
    assert param_paths["page"] == "variables.page"

    class _StrictGraphqlTransport:
        def send(self, **kwargs: Any) -> RawHttpResponse:
            req_obj = json.loads(str(kwargs["body"]))
            page_val = req_obj["variables"]["page"]
            # Real GraphQL servers reject string "2" for `Int!` variables!
            assert isinstance(page_val, int), f"Expected int variable, got {type(page_val)}"
            if page_val == 1:
                items = [{"name": "proj-a", "stars": 500}, {"name": "proj-b", "stars": 400}]
                has_next = True
            else:
                items = [{"name": "proj-c", "stars": 300}]
                has_next = False
            resp = {"data": {"Page": {"pageInfo": {"hasNextPage": has_next}, "items": items}}}
            return RawHttpResponse(
                200,
                str(kwargs["url"]),
                {"Content-Type": "application/json"},
                json.dumps(resp),
            )

    res = run_fossil(fossil, transport=_StrictGraphqlTransport(), max_pages=5)
    assert res.ok
    assert res.pages_fetched == 2
    assert [r["title"] for r in res.records] == ["proj-a", "proj-b", "proj-c"]


def test_gb18030_charset_decoding_and_pure_tailwind_with_sponsored_ad_and_hcaptcha_script() -> None:
    # 1. Legacy Chinese GBK encoding auto-detection without mojibake
    gbk_bytes = '<html><head><meta charset="gb2312"></head><body>中文政务公告</body></html>'.encode(
        "gb18030"
    )
    decoded = _decode_body(gbk_bytes, {"Content-Type": "text/html"})
    assert "中文政务公告" in decoded

    # 2. Pure utility-class Tailwind cards (zero semantic class names) + row[0] sponsored ad
    #    + harmless `hcaptcha` script tag on HTTP 200 must NOT false-positive as anti-bot!
    tailwind_html = """
    <!doctype html>
    <html>
    <head><script src="https://js.hcaptcha.com/1/api.js" async defer></script></head>
    <body>
      <div class="grid gap-4">
        <div class="flex flex-col p-4 border rounded">
          <span class="text-xs">SPONSORED BILLBOARD</span>
          <a class="underline" href="/promo">Try Cloud Pro</a>
        </div>
        <div class="flex flex-col p-4 border rounded">
          <h3 class="text-lg font-semibold">
            <a href="/products/ergonomic-chair">Ergonomic Mesh Chair</a>
          </h3>
          <span class="text-base font-bold">$249.00</span>
          <span class="text-sm text-muted">2 hours ago</span>
        </div>
        <div class="flex flex-col p-4 border rounded">
          <h3 class="text-lg font-semibold">
            <a href="/products/standing-desk">Standing Oak Desk</a>
          </h3>
          <span class="text-base font-bold">$599.00</span>
          <span class="text-sm text-muted">5 hours ago</span>
        </div>
        <div class="flex flex-col p-4 border rounded">
          <h3 class="text-lg font-semibold">
            <a href="/products/monitor-arm">Dual Monitor Arm</a>
          </h3>
          <span class="text-base font-bold">$129.00</span>
          <span class="text-sm text-muted">1 day ago</span>
        </div>
      </div>
    </body></html>
    """
    ex = CapturedExchange(
        exchange_id="tw-1",
        method="GET",
        url="https://store.example.com/deals",
        response_body=tailwind_html,
        mime_type="text/html",
    )
    fossil, _ = learn_fossil(
        [ex],
        name="tailwind-deals",
        goal="提取商品名称、价格、时间和链接",
        use_llm=False,
    )

    class _StaticTailwindTransport:
        def send(self, **kwargs: Any) -> RawHttpResponse:
            return RawHttpResponse(
                200,
                str(kwargs["url"]),
                {"Content-Type": "text/html"},
                tailwind_html,
            )

    res = run_fossil(fossil, transport=_StaticTailwindTransport())
    assert res.ok, f"Unexpected failure: {res.diagnosis}"
    # Verify real product rows extracted cleanly via value morphology despite 0 semantic class names
    real_products = [r for r in res.records if r.get("amount")]
    assert len(real_products) == 3
    assert real_products[0] == {
        "title": "Ergonomic Mesh Chair",
        "amount": "$249.00",
        "url": "/products/ergonomic-chair",
        "created_at": "2 hours ago",
    }


def test_waf_cloudflare_auto_locks_l2_and_blocks_unsafe_python_tls_downgrade(
    monkeypatch: Any,
) -> None:
    """Cloudflare/Akamai protected targets must lock to L2 and refuse raw Python TLS downgrade."""
    from webfossil.compiler import compile_fossil
    from webfossil.models import ExecutionTier, FailureKind

    ex_cf = CapturedExchange(
        exchange_id="cf-1",
        method="GET",
        url="https://pro.example.com/intel/reports",
        request_headers={"Cookie": "cf_clearance=abc123xyz; sid=logged_in_user"},
        response_headers={"Server": "cloudflare", "CF-Ray": "8f99aa11-SJC"},
        response_body=(
            '<ul class="reports">'
            '<li class="rep"><a href="/r/1">Q4 Semiconductor Yield</a><span>2026-12-14</span></li>'
            '<li class="rep"><a href="/r/2">AI Capex Outlook</a><span>2026-12-13</span></li>'
            "</ul>"
        ),
        mime_type="text/html",
    )
    fossil = compile_fossil(
        [ex_cf],
        name="cf-intel",
        goal="Extract protected reports",
        samples=[{"title": "Q4 Semiconductor Yield", "date": "2026-12-14"}],
    )
    # Even though payload is HTML DOM, WAF shield locks transport tier to L2 real browser!
    assert fossil.request.waf_protected is True
    assert "cloudflare" in fossil.request.waf_signals
    assert fossil.tier == ExecutionTier.L2_CDP_FETCH.value

    # Force 'auto' browser discovery empty -> runner must refuse unsafe urllib self-sabotage!
    monkeypatch.setattr(
        "webfossil.capture.discover_cdp_page_ws",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("no browser")),
    )
    res_blocked = run_fossil(fossil)
    assert not res_blocked.ok
    assert res_blocked.diagnosis.failure_kind == FailureKind.ANTI_BOT_CHALLENGE.value
    assert "blocked unsafe python tls downgrade" in res_blocked.diagnosis.reason.lower()


def test_daily_main_browser_devtools_active_port_auto_discovery(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify `--cdp auto` discovers user's already-open daily Chrome via `DevToolsActivePort`."""
    import base64
    import hashlib
    import socket
    import threading

    from webfossil.capture import discover_cdp_page_ws, read_ws_frame

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    dt_file = tmp_path / "DevToolsActivePort"
    dt_file.write_text(f"{port}\n/devtools/browser/mock-main-uuid\n", encoding="utf-8")
    monkeypatch.setenv("WEBFOSSIL_ACTIVE_PORT_FILE", str(dt_file))

    def _mock_browser_ws() -> None:
        conn, _ = srv.accept()
        with conn:
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(1024)
            key = ""
            for ln in req.decode("latin-1").split("\r\n"):
                if ln.lower().startswith("sec-websocket-key:"):
                    key = ln.split(":", 1)[1].strip()
            acc = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            ).decode()
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {acc}\r\n\r\n"
                ).encode("ascii")
            )
            _, _, payload = read_ws_frame(conn)
            rpc = json.loads(payload.decode("utf-8"))
            reply = json.dumps(
                {
                    "id": rpc["id"],
                    "result": {
                        "targetInfos": [
                            {
                                "targetId": "TAB_CORP_ERP_99",
                                "type": "page",
                                "title": "Internal ERP",
                                "url": "https://erp.corp.internal/orders",
                            }
                        ]
                    },
                }
            ).encode("utf-8")
            hdr = (
                bytes([0x81, len(reply)]) if len(reply) < 126 else bytes([0x81, 126, 0, len(reply)])
            )
            conn.sendall(hdr + reply)

    t = threading.Thread(target=_mock_browser_ws, daemon=True)
    t.start()
    try:
        ws_url = discover_cdp_page_ws("auto", target_url_hint="https://erp.corp.internal/api")
        assert ws_url == f"ws://127.0.0.1:{port}/devtools/page/TAB_CORP_ERP_99"
    finally:
        srv.close()
        t.join(timeout=2.0)


def test_public_sdk_exports_and_project_distribution_gate(tmp_path: Path) -> None:
    """Ensure top-level SDK exports, Homebrew formula generator, and repo link/secret gate pass."""
    import subprocess
    import sys

    import webfossil

    assert hasattr(webfossil, "learn_fossil")
    assert hasattr(webfossil, "run_fossil")
    assert hasattr(webfossil, "Fossil")
    assert (Path(webfossil.__file__).parent / "py.typed").is_file()

    root_dir = Path(webfossil.__file__).resolve().parents[2]
    # Run scripts/generate_homebrew_formula.py on a dummy sdist tarball
    dummy_tar = tmp_path / "webfossil-1.0.0.tar.gz"
    dummy_tar.write_bytes(b"webfossil-sdist-test-bytes")
    out_rb = tmp_path / "webfossil.rb"
    subprocess.run(
        [
            sys.executable,
            str(root_dir / "scripts" / "generate_homebrew_formula.py"),
            "--sdist",
            str(dummy_tar),
            "--url",
            "https://example.com/webfossil-1.0.0.tar.gz",
            "-o",
            str(out_rb),
        ],
        check=True,
    )
    rb_text = out_rb.read_text(encoding="utf-8")
    assert "class Webfossil < Formula" in rb_text
    assert 'system bin/"webfossil", "demo"' in rb_text

    # Verify full repository maturity & broken-link gate passes cleanly
    gate = subprocess.run(
        [sys.executable, str(root_dir / "scripts" / "verify_project.py")],
        cwd=str(root_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert "PASSED" in gate.stdout


def test_dot_date_disambiguation_and_detail_attachment_drilldown() -> None:
    """Verify dot-date beats boolean flags in learn, and follow_details extracts attachments."""
    search_json = json.dumps(
        {
            "items": [
                {
                    "title": "国家药监局关于发布药品试验数据保护实施办法的公告",
                    "dateType": True,
                    "pubtimeStr": "2026.05.15",
                    "url": "/notices/202605/n1.htm",
                },
                {
                    "title": "国家药监局关于印发药品现代物流规范化建设指导意见的通知",
                    "dateType": True,
                    "pubtimeStr": "2026.03.25",
                    "url": "/notices/202603/n2.htm",
                },
                {
                    "title": "国家药监局关于医疗器械出口销售证明管理规定的公告",
                    "dateType": True,
                    "pubtimeStr": "2025.12.25",
                    "url": "/notices/202512/n3.htm",
                },
            ]
        },
        ensure_ascii=False,
    )
    ex = CapturedExchange(
        exchange_id="gov-1",
        method="GET",
        url="https://portal.example.gov.cn/api/search?q=药监",
        response_body=search_json,
        mime_type="application/json",
    )
    fossil, _ = learn_fossil(
        [ex],
        name="gov-notices",
        goal="提取标题、日期和链接",
        origin_page_url="https://portal.example.gov.cn/search",
        use_llm=False,
    )

    detail_pages = {
        "https://portal.example.gov.cn/notices/202605/n1.htm": (
            "<html><body><nav>首页 | 导航</nav>"
            "<div class='article-content'>"
            "<p>现发布《药品试验数据保护实施办法》，自发布之日起施行。</p>"
            "<a href='./P020260515.doc'>附件1：药品试验数据保护实施办法</a>"
            "<a href='./P020260515.doc'>附件1：药品试验数据保护实施办法</a>"
            "<a href='/files/table.xlsx'>附件2：数据申报表.xlsx</a>"
            "</div><footer>版权所有</footer></body></html>"
        ),
        "https://portal.example.gov.cn/notices/202603/n2.htm": (
            "<html><body><article><p>为加强药品现代物流规范化建设，现印发指导意见。</p>"
            "<a href='files/guide.pdf'>药品现代物流指导意见.pdf</a></article></body></html>"
        ),
    }

    class _DetailMockTransport:
        def send(self, **kwargs: Any) -> RawHttpResponse:
            u = str(kwargs["url"])
            if "/api/search" in u:
                return RawHttpResponse(200, u, {"Content-Type": "application/json"}, search_json)
            body = detail_pages.get(u, "<html><body>Empty</body></html>")
            return RawHttpResponse(200, u, {"Content-Type": "text/html"}, body)

    res = run_fossil(
        fossil,
        transport=_DetailMockTransport(),
        limit=2,
        follow_details=True,
    )
    assert res.ok
    assert len(res.records) == 2
    assert res.records[0]["created_at"] == "2026.05.15"
    assert res.records[0]["detail_url"] == "https://portal.example.gov.cn/notices/202605/n1.htm"
    assert "药品试验数据保护实施办法" in res.records[0]["detail_text"]
    assert "版权所有" not in res.records[0]["detail_text"]
    assert res.records[0]["attachments"] == [
        {
            "name": "附件1：药品试验数据保护实施办法",
            "url": "https://portal.example.gov.cn/notices/202605/P020260515.doc",
            "ext": "doc",
        },
        {
            "name": "附件2：数据申报表.xlsx",
            "url": "https://portal.example.gov.cn/files/table.xlsx",
            "ext": "xlsx",
        },
    ]
    assert res.records[1]["attachments"][0]["ext"] == "pdf"


def test_persistent_cdp_multiplex_bridge_connects_upstream_only_once() -> None:
    """Verify 5 sequential CLI CDP sessions share 1 upstream Browser WebSocket (1 popup total)."""
    import base64
    import hashlib
    import socket
    import threading
    import urllib.request

    from webfossil.capture import MinimalCdpSocket, read_ws_frame
    from webfossil.cdp_bridge import CdpMultiplexBridge, _encode_server_ws_frame

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    upstream_accepts = 0

    def _mock_chrome_browser_ws() -> None:
        nonlocal upstream_accepts
        conn, _ = srv.accept()
        upstream_accepts += 1
        with conn:
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(1024)
            key = ""
            for ln in req.decode("latin-1").split("\r\n"):
                if ln.lower().startswith("sec-websocket-key:"):
                    key = ln.split(":", 1)[1].strip()
            acc = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            ).decode()
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {acc}\r\n\r\n"
                ).encode("ascii")
            )
            sess_seq = 0
            while True:
                try:
                    _, opcode, payload = read_ws_frame(conn)
                except Exception:
                    break
                if opcode == 0x8:
                    break
                rpc = json.loads(payload.decode("utf-8"))
                m = rpc.get("method")
                rid = rpc["id"]
                if m == "Target.getTargets":
                    res = {
                        "id": rid,
                        "result": {
                            "targetInfos": [
                                {
                                    "targetId": "T1",
                                    "type": "page",
                                    "title": "App",
                                    "url": "https://a.test",
                                }
                            ]
                        },
                    }
                elif m == "Target.attachToTarget":
                    sess_seq += 1
                    res = {"id": rid, "result": {"sessionId": f"SID_{sess_seq}"}}
                elif m == "Target.detachFromTarget":
                    res = {"id": rid, "result": {}}
                else:
                    sid = rpc.get("sessionId", "")
                    # Emit an async CDP event tagged with sessionId before returning RPC result!
                    ev = {"sessionId": sid, "method": "Network.data", "params": {"ok": True}}
                    conn.sendall(_encode_server_ws_frame(json.dumps(ev).encode("utf-8")))
                    res = {"id": rid, "sessionId": sid, "result": {"echo": m, "sid": sid}}
                conn.sendall(_encode_server_ws_frame(json.dumps(res).encode("utf-8")))

    t = threading.Thread(target=_mock_chrome_browser_ws, daemon=True)
    t.start()
    bridge = CdpMultiplexBridge(f"ws://127.0.0.1:{port}/devtools/browser/uuid-1")
    bridge.start()
    try:
        # 5 independent short-lived client sessions must reuse the 1 upstream Chrome socket!
        with urllib.request.urlopen(
            f"http://127.0.0.1:{bridge.port}/{bridge.token}/pages", timeout=2.0
        ) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        page_ws = info["pages"][0]["ws"]

        for i in range(5):
            events: list[dict[str, Any]] = []
            with MinimalCdpSocket(page_ws, timeout=3.0) as client:
                out = client.call("Runtime.evaluate", {"i": i}, event_sink=events)
                assert out["echo"] == "Runtime.evaluate"
                assert out["sid"] == f"SID_{i + 1}"
                assert len(events) == 1 and events[0]["method"] == "Network.data"

        assert upstream_accepts == 1
    finally:
        bridge.close()
        srv.close()
        t.join(timeout=2.0)
