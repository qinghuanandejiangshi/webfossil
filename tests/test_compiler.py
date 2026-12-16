"""Unit tests for HAR pruning, SSR/XSSI payload unpacking, and provenance compilation."""

from __future__ import annotations

import base64
import json

from webfossil.capture import load_har_exchanges
from webfossil.compiler import compile_fossil
from webfossil.models import CapturedExchange, ExecutionTier, PayloadSourceKind
from webfossil.payload import unpack_payloads


def test_har_noise_pruning_base64_and_cookie_reconstruction() -> None:
    payload_text = json.dumps({"items": [{"sku": "SKU-778", "price_cents": 2500}]})
    b64_body = base64.b64encode(payload_text.encode("utf-8")).decode("ascii")

    har = {
        "log": {
            "entries": [
                {
                    "request": {
                        "method": "GET",
                        "url": "https://cdn.example.com/app.css",
                        "headers": [],
                    },
                    "response": {
                        "status": 200,
                        "content": {"mimeType": "text/css", "text": "body{}"},
                    },
                },
                {
                    "request": {
                        "method": "POST",
                        "url": "https://www.google-analytics.com/g/collect",
                        "headers": [],
                    },
                    "response": {"status": 204, "content": {"mimeType": "text/plain", "text": ""}},
                },
                {
                    "request": {
                        "method": "GET",
                        "url": "https://shop.example.com/api/products?page=1&limit=10",
                        "headers": [
                            {"name": ":authority", "value": "shop.example.com"},
                            {"name": "Accept", "value": "application/json"},
                        ],
                        "cookies": [{"name": "sid", "value": "secret123"}],
                    },
                    "response": {
                        "status": 200,
                        "content": {
                            "mimeType": "application/json",
                            "text": b64_body,
                            "encoding": "base64",
                        },
                    },
                },
            ]
        }
    }

    exchanges = load_har_exchanges(har)
    assert len(exchanges) == 1
    ex = exchanges[0]
    assert ex.request_headers["Cookie"] == "sid=secret123"

    fossil = compile_fossil(
        exchanges,
        name="shop-products",
        goal="Extract SKU and USD price",
        samples=[{"sku": "SKU-778", "price": "$25.00"}],
    )
    assert fossil.tier == ExecutionTier.L1_HTTP.value
    assert ":authority" not in fossil.request.headers
    assert "Cookie" in fossil.request.sensitive_headers
    redacted = fossil.to_dict(redact_secrets=True)
    assert redacted["request"]["headers"]["Cookie"].startswith("<REDACTED:")

    by_name = {f.target_field: f for f in fossil.extraction.fields}
    assert by_name["price"].source_rel_path == "price_cents"
    assert by_name["price"].transform == "div_100"
    assert {p.name for p in fossil.request.params} == {"page", "limit"}


def test_unpack_xssi_and_ssr_hydration_trees() -> None:
    xssi_body = ")]}',\n" + json.dumps({"users": [{"handle": "@alice"}]})
    unpacked_xssi = unpack_payloads(xssi_body, "application/json")
    assert len(unpacked_xssi) == 1
    assert unpacked_xssi[0][0] == PayloadSourceKind.JSON

    ssr_html = """
    <html><head>
      <script id="__NEXT_DATA__" type="application/json">
        {"props": {"pageProps": {"flights": [{"code": "CA981", "fare": 6800}]}}}
      </script>
      <script>
        window.__INITIAL_STATE__ = {"note": "brace in string }; still valid", "ok": true};
      </script>
    </head><body>Flight CA981</body></html>
    """
    ex = CapturedExchange(
        exchange_id="ssr-1",
        method="GET",
        url="https://travel.example.com/flights",
        response_body=ssr_html,
        mime_type="text/html",
    )
    fossil = compile_fossil(
        [ex],
        name="flights",
        goal="Extract flight fares from Next.js SSR",
        sample_texts=["CA981"],
        auto_expand_fields=True,
    )
    assert fossil.tier == ExecutionTier.L3_SSR_HTML.value
    assert fossil.extraction.source_kind == PayloadSourceKind.NEXT_DATA.value
    assert fossil.extraction.record_list_path == "$.props.pageProps.flights[*]"
    target_names = {f.target_field for f in fossil.extraction.fields}
    assert {"code", "fare"} <= target_names


def test_dynamic_signature_selects_l2_cdp_tier() -> None:
    ex = CapturedExchange(
        exchange_id="sig-1",
        method="POST",
        url="https://app.example.com/api/feed",
        request_headers={
            "Content-Type": "application/json",
            "X-Sign": "9f86d081884c7d659a2feaa0c55ad015",
            "Cookie": "token=xyz",
        },
        response_body=json.dumps({"list": [{"post_id": "POST-99", "title": "Hello WebFossil"}]}),
        mime_type="application/json",
    )
    fossil = compile_fossil(
        [ex],
        name="signed-feed",
        goal="Extract signed feed posts",
        samples=[{"id": "POST-99", "title": "Hello WebFossil"}],
    )
    assert fossil.tier == ExecutionTier.L2_CDP_FETCH.value
    assert "X-Sign" in fossil.request.dynamic_signature_headers
