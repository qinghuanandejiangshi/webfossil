"""Built-in local HTTP dynamic target server & 5-stage benchmark (API + Pagination + HTML DOM)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from webfossil._term import Style
from webfossil.capture import load_har_exchanges
from webfossil.compiler import compile_fossil
from webfossil.exporter import export_skill_bundle
from webfossil.learner import learn_fossil
from webfossil.models import CapturedExchange, Fossil
from webfossil.runner import run_fossil


class DemoTargetState:
    """Mutable server mode: v1 (paginated) -> silent 200 auth wall -> v2 API drift -> HTML v1/v2."""

    def __init__(self) -> None:
        self.mode: str = "v1"
        self.html_mode: str = "v1"


def _v1_payload(page: int = 1) -> dict[str, Any]:
    all_orders = [
        {
            "order_no": "ORD-2026-9001",
            "pay_cents": 19950,
            "buyer_reason": "尺码偏小申请换退",
            "created_at": "2026-12-13T10:15:00Z",
        },
        {
            "order_no": "ORD-2026-9002",
            "pay_cents": 8900,
            "buyer_reason": "拍错收货地址",
            "created_at": "2026-12-13T11:20:30Z",
        },
        {
            "order_no": "ORD-2026-9003",
            "pay_cents": 45900,
            "buyer_reason": "包装破损拒收",
            "created_at": "2026-12-13T14:05:12Z",
        },
        {
            "order_no": "ORD-2026-9004",
            "pay_cents": 12800,
            "buyer_reason": "多拍不想要了",
            "created_at": "2026-12-13T16:42:09Z",
        },
    ]
    page_size = 2
    start = max(0, (page - 1) * page_size)
    page_slice = all_orders[start : start + page_size]
    return {
        "code": 0,
        "msg": "ok",
        "data": {
            "page": page,
            "total": len(all_orders),
            "total_pages": 2,
            "orders": page_slice,
        },
    }


def _v2_drifted_payload(page: int = 1) -> dict[str, Any]:
    """Simulates a major refactor (moved container, renamed keys, nested field, cents->yuan)."""
    return {
        "status": "SUCCESS",
        "payload": {
            "current_page": page,
            "refund_items": [
                {
                    "refund_sn": "ORD-2026-9001",
                    "refund_yuan": 199.5,
                    "audit_meta": {"reason_detail": "尺码偏小申请换退", "reviewer": "sys"},
                    "submitted_time": "2026-12-13T10:15:00Z",
                },
                {
                    "refund_sn": "ORD-2026-9005",
                    "refund_yuan": 256.0,
                    "audit_meta": {"reason_detail": "活动降价退差重拍", "reviewer": "sys"},
                    "submitted_time": "2026-12-14T08:11:00Z",
                },
                {
                    "refund_sn": "ORD-2026-9006",
                    "refund_yuan": 68.8,
                    "audit_meta": {"reason_detail": "发错颜色款式", "reviewer": "sys"},
                    "submitted_time": "2026-12-14T09:03:44Z",
                },
            ],
        },
    }


def _classic_html_v1() -> str:
    """Classic server-rendered HTML page with zero JSON/SSR state."""
    return """<!doctype html>
    <html><body>
      <ul class="ticket-board">
        <li class="ticket-card">
          <span class="ticket-id">TKT-701</span>
          <a class="ticket-title" href="/tickets/701">网关证书续期告警</a>
          <span class="ticket-owner">Alice</span>
        </li>
        <li class="ticket-card">
          <span class="ticket-id">TKT-702</span>
          <a class="ticket-title" href="/tickets/702">日志归档分区扩容</a>
          <span class="ticket-owner">Bob</span>
        </li>
      </ul>
    </body></html>"""


def _classic_html_v2_redesigned() -> str:
    """Redesigned HTML DOM: <ul>/<li class='ticket-card'> replaced by <div class='v2-issue-row'>!"""
    return """<!doctype html>
    <html><body>
      <section class="new-grid">
        <div class="v2-issue-row">
          <span class="code-badge">TKT-701</span>
          <a class="headline-link" href="/tickets/701">网关证书续期告警</a>
          <span class="assignee-tag">Alice</span>
        </div>
        <div class="v2-issue-row">
          <span class="code-badge">TKT-709</span>
          <a class="headline-link" href="/tickets/709">爬虫代理池健康巡检</a>
          <span class="assignee-tag">Charlie</span>
        </div>
      </section>
    </body></html>"""


class DemoPortalServer:
    """Context-managed local ThreadingHTTPServer acting as both API & classic HTML target."""

    def __init__(self) -> None:
        self.state = DemoTargetState()
        state_ref = self.state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                html_doc = (
                    _classic_html_v1()
                    if state_ref.html_mode == "v1"
                    else _classic_html_v2_redesigned()
                )
                raw = html_doc.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw_req = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
                try:
                    req_json = json.loads(raw_req)
                except json.JSONDecodeError:
                    req_json = {}
                page = int(req_json.get("page", 1))

                if state_ref.mode == "auth_expired_200":
                    resp_obj: dict[str, Any] = {
                        "code": 40101,
                        "msg": "登录已过期，请先登录",
                        "data": None,
                    }
                elif state_ref.mode == "v2_drifted":
                    resp_obj = _v2_drifted_payload(page=page)
                else:
                    if "sid=demo_valid_session" not in self.headers.get("Cookie", ""):
                        resp_obj = {"code": 40101, "msg": "请先登录"}
                    else:
                        resp_obj = _v1_payload(page=page)

                payload_bytes = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload_bytes)))
                self.end_headers()
                self.wfile.write(payload_bytes)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> DemoPortalServer:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def build_realistic_noisy_har(base_url: str) -> dict[str, Any]:
    """Synthesize a realistic 140-request browser HAR (assets, telemetry, config, target API)."""
    entries: list[dict[str, Any]] = []

    for i in range(60):
        entries.append(
            {
                "time": 12.0,
                "request": {
                    "method": "GET",
                    "url": f"{base_url}/static/chunk-{i:03d}.js",
                    "headers": [],
                },
                "response": {
                    "status": 200,
                    "headers": [],
                    "content": {"mimeType": "application/javascript", "text": "window.__chunk=1;"},
                },
            }
        )
    for i in range(45):
        entries.append(
            {
                "time": 8.0,
                "request": {
                    "method": "GET",
                    "url": f"{base_url}/assets/icon-{i:02d}.svg",
                    "headers": [],
                },
                "response": {
                    "status": 200,
                    "headers": [],
                    "content": {"mimeType": "image/svg+xml", "text": "<svg/>"},
                },
            }
        )
    for i in range(30):
        entries.append(
            {
                "time": 15.0,
                "request": {
                    "method": "POST",
                    "url": f"https://www.google-analytics.com/g/collect?v=2&tid=G-DEMO&seq={i}",
                    "headers": [],
                },
                "response": {
                    "status": 204,
                    "headers": [],
                    "content": {"mimeType": "text/plain", "text": ""},
                },
            }
        )

    for ep, dummy in (
        ("/api/user/profile", {"code": 0, "data": {"name": "MerchantAdmin", "role": "owner"}}),
        ("/api/nav/badges", {"code": 0, "data": {"unread_notices": 7, "pending_tickets": 3}}),
        ("/api/config/flags", {"code": 0, "data": {"items": [{"key": "new_ui", "enabled": True}]}}),
        ("/api/orders/summary", {"code": 0, "data": {"today_gmv_cents": 882100}}),
    ):
        entries.append(
            {
                "time": 22.0,
                "request": {"method": "GET", "url": f"{base_url}{ep}", "headers": []},
                "response": {
                    "status": 200,
                    "headers": [],
                    "content": {"mimeType": "application/json", "text": json.dumps(dummy)},
                },
            }
        )

    noisy_headers = [
        {"name": ":authority", "value": "127.0.0.1"},
        {"name": ":method", "value": "POST"},
        {"name": ":path", "value": "/api/orders/refunds"},
        {"name": ":scheme", "value": "http"},
        {"name": "Accept", "value": "application/json"},
        {"name": "Accept-Encoding", "value": "gzip, deflate, br"},
        {"name": "Cache-Control", "value": "no-cache"},
        {"name": "Connection", "value": "keep-alive"},
        {"name": "Content-Type", "value": "application/json"},
        {"name": "Cookie", "value": "sid=demo_valid_session; theme=dark"},
        {"name": "Pragma", "value": "no-cache"},
        {"name": "Priority", "value": "u=1, i"},
        {"name": "sec-ch-ua", "value": '"Chromium";v="136"'},
        {"name": "sec-ch-ua-mobile", "value": "?0"},
        {"name": "sec-ch-ua-platform", "value": '"macOS"'},
        {"name": "sec-fetch-mode", "value": "cors"},
    ]
    entries.append(
        {
            "time": 34.0,
            "request": {
                "method": "POST",
                "url": f"{base_url}/api/orders/refunds",
                "headers": noisy_headers,
                "postData": {"mimeType": "application/json", "text": '{"page": 1, "page_size": 2}'},
            },
            "response": {
                "status": 200,
                "headers": [{"name": "Content-Type", "value": "application/json"}],
                "content": {
                    "mimeType": "application/json",
                    "text": json.dumps(_v1_payload(page=1), ensure_ascii=False),
                },
            },
        }
    )

    return {"log": {"version": "1.2", "entries": entries}}


def run_interactive_demo(artifact_dir: str | Path | None = None) -> dict[str, Any]:
    """Run the 5-stage live benchmark demo and return structured metrics."""
    temp_ctx = tempfile.TemporaryDirectory() if artifact_dir is None else None
    work_dir = (
        Path(artifact_dir) if artifact_dir is not None else Path(temp_ctx.name)  # type: ignore[union-attr]
    )
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        with DemoPortalServer() as portal:
            har_dict = build_realistic_noisy_har(portal.base_url)
            total_raw_requests = len(har_dict["log"]["entries"])

            st = Style()
            rule = st.dim("─" * 72)
            print(rule)
            print(
                f"  {st.bold_cyan('WebFossil v1.0')} {st.dim('•')} "
                f"{st.bold('$0-Token Web Action Compiler & Drift Self-Healer')}"
            )
            print(rule)

            # Stage 1: Sample-free `learn` over 140 noisy requests
            t0 = time.perf_counter()
            clean_exchanges = load_har_exchanges(har_dict)
            fossil, learn_meta = learn_fossil(
                clean_exchanges,
                name="refund-orders",
                goal="提取退款订单号、金额(元)和退款原因",
                origin_page_url=f"{portal.base_url}/dashboard/refunds",
                use_llm=False,
            )
            fossil_path = fossil.save(work_dir / "refund-orders.fossil.json")
            compile_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            strat_label = f"({compile_ms} ms | Strategy: {learn_meta['strategy']})"
            print(
                f"\n{st.badge('1/5', 'cyan')} {st.bold('免样本一句话自动探路编译')} "
                f"{st.green(strat_label)}"
            )
            print(
                f"  {st.dim('•')} 流量剪枝蒸馏 : {total_raw_requests} 个浏览器请求 -> "
                f"{len(clean_exchanges)} 个候选接口 -> 唯一锁定 "
                f"{st.cyan(fossil.request.method)} {fossil.request.url}"
            )
            orig_h = fossil.compile_stats["original_headers_count"]
            dist_h = fossil.compile_stats["distilled_headers_count"]
            print(
                f"  {st.dim('•')} 请求头最小化 : {orig_h} 个原始头 -> "
                f"{st.bold_green(str(dist_h))} 个核心头 (自动标记 Cookie 脱敏保护)"
            )
            for fm in fossil.extraction.fields:
                print(
                    f"  {st.dim('•')} 字段契约映射 : {st.bold(f'{fm.target_field:<10}')} <- "
                    f"{st.cyan(fm.source_rel_path)} "
                    f"{st.dim(f'(transform={fm.transform}, type={fm.fingerprint.inferred_type})')}"
                )

            # Stage 2: $0-Token Multi-Page Auto-Pagination Replay
            res_v1 = run_fossil(fossil, persist_path=fossil_path, max_pages=5)
            first_v1 = json.dumps(res_v1.records[0], ensure_ascii=False)
            v1_stats = f"({res_v1.elapsed_ms} ms | Pages: {res_v1.pages_fetched} | Tokens: 0)"
            print(
                f"\n{st.badge('2/5', 'green')} {st.bold('零 Token 自动翻页合并重放')} "
                f"{st.green(v1_stats)}"
            )
            print(
                f"  {st.dim('•')} 汇总去重记录 : {st.bold_green(f'{len(res_v1.records)} 条')} "
                f"(达 total=4 自动停止翻页, 首条: {first_v1})"
            )

            # Stage 3: Silent HTTP-200 Auth Wall Interception
            portal.state.mode = "auth_expired_200"
            res_auth = run_fossil(fossil, auto_heal=True, persist_path=fossil_path)
            s3_title = st.bold("模拟网站返回『HTTP 200 未登录陷阱』 -> 契约精准拦截")
            print(f"\n{st.badge('3/5', 'yellow')} {s3_title}")
            print(
                f"  {st.dim('•')} 拦截结果     : ok={res_auth.ok}, "
                f"kind={st.yellow(res_auth.diagnosis.failure_kind)}"
            )
            print(
                f"  {st.dim('•')} 诊断原因     : {res_auth.diagnosis.reason} (未误触发自愈覆盖配置)"
            )

            # Stage 4: Website API v2 Major Refactor -> $0-Token Auto-Heal
            portal.state.mode = "v2_drifted"
            res_drift_no_heal = run_fossil(fossil, auto_heal=False)
            res_healed = run_fossil(fossil, auto_heal=True, persist_path=fossil_path)
            healed_fossil = Fossil.load(fossil_path)
            exported = export_skill_bundle(healed_fossil, work_dir / "skill-bundle")

            s4_title = st.bold("模拟后端 API v2 大改版 (容器迁移 + 字段改名 + 嵌套 + 分改元)")
            print(f"\n{st.badge('4/5', 'magenta')} {s4_title}")
            drift_diag = res_drift_no_heal.diagnosis
            print(
                f"  {st.dim('•')} 未开自愈检测 : "
                f"kind={drift_diag.failure_kind} ({drift_diag.reason})"
            )
            print(
                f"  {st.dim('•')} 自动热自愈   : {st.bold_green(f'healed={res_healed.healed}')} "
                f"({res_healed.elapsed_ms} ms | Tokens: {res_healed.tokens_used})"
            )
            print(f"  {st.dim('•')} 自愈补丁摘要 : {st.magenta(str(res_healed.heal_summary))}")

            # Stage 5: Classic Pure HTML DOM Compilation & CSS Redesign Auto-Heal
            html_ex = CapturedExchange(
                exchange_id="html-1",
                method="GET",
                url=f"{portal.base_url}/legacy/tickets",
                response_body=_classic_html_v1(),
                mime_type="text/html",
            )
            html_fossil = compile_fossil(
                [html_ex],
                name="legacy-tickets",
                goal="Extract ops tickets from classic HTML",
                samples=[{"id": "TKT-701", "title": "网关证书续期告警", "owner": "Alice"}],
            )
            portal.state.html_mode = "v2"
            res_html_healed = run_fossil(
                html_fossil,
                auto_heal=True,
                persist_path=work_dir / "legacy-tickets.fossil.json",
            )
            sample_html = json.dumps(res_html_healed.records[1], ensure_ascii=False)
            s5_title = st.bold("传统纯 HTML 网页 (无 JSON/SSR) 编译与前端 DOM 改版自愈")
            html_healed_tag = st.bold_green(f"healed={res_html_healed.healed}")
            print(f"\n{st.badge('5/5', 'magenta')} {s5_title}")
            print(
                f"  {st.dim('•')} DOM 改版自愈 : {html_healed_tag} "
                f"({res_html_healed.elapsed_ms} ms | Tokens: {res_html_healed.tokens_used})"
            )
            print(f"  {st.dim('•')} 最新工单提取 : {sample_html}")
            print(
                f"  {st.dim('•')} 导出 Skill   : {st.cyan(exported['skill_md'].name)} + "
                f"{st.cyan(exported['script'].name)}"
            )
            print(rule + "\n")

            return {
                "compile_ms": compile_ms,
                "raw_requests": total_raw_requests,
                "v1_ok": res_v1.ok,
                "v1_count": len(res_v1.records),
                "v1_pages": res_v1.pages_fetched,
                "auth_trap_blocked": (
                    not res_auth.ok and res_auth.diagnosis.failure_kind == "auth_expired"
                ),
                "drift_detected": (
                    not res_drift_no_heal.ok
                    and res_drift_no_heal.diagnosis.failure_kind == "schema_drift"
                ),
                "healed_ok": res_healed.ok and res_healed.healed,
                "html_healed_ok": res_html_healed.ok and res_html_healed.healed,
                "healed_tokens": res_healed.tokens_used,
                "healed_records": res_healed.records,
            }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()
