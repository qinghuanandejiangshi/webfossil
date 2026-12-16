#!/usr/bin/env python3
"""Minimal Python SDK usage example for embedding WebFossil inside custom pipelines."""

from __future__ import annotations

import json

from webfossil import CapturedExchange, StdlibHttpTransport, learn_fossil, run_fossil
from webfossil.demo_target import DemoPortalServer


def main() -> None:
    tx = StdlibHttpTransport()
    # Spin up the built-in local merchant portal to keep this example 100% offline-runnable
    with DemoPortalServer() as portal:
        # 1. Capture v1 response (or use `load_har_exchanges` / `capture_via_cdp("auto")`)
        v1_url = f"{portal.base_url}/legacy/tickets"
        v1_resp = tx.send(method="GET", url=v1_url, headers={}, body=None)
        sample_exchange = CapturedExchange(
            exchange_id="sdk-demo-1",
            method="GET",
            url=v1_url,
            response_body=v1_resp.body,
            mime_type="text/html",
        )

        # 2. Sample-free compilation into a typed Fossil object
        fossil, meta = learn_fossil(
            [sample_exchange],
            name="ops-tickets",
            goal="Extract ticket ID, title, owner, and URL",
            use_llm=False,
        )
        print(
            f"Compiled '{fossil.name}' via {meta['strategy']} -> "
            f"{fossil.extraction.record_list_path}"
        )

        # 3. Simulate frontend DOM redesign on the server, then execute with $0-token auto-healing!
        portal.state.html_mode = "v2"
        result = run_fossil(fossil, auto_heal=True)
        print(
            f"Replay ok={result.ok} | healed={result.healed} | "
            f"tokens={result.tokens_used} | elapsed={result.elapsed_ms}ms"
        )
        print(json.dumps(result.records, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
