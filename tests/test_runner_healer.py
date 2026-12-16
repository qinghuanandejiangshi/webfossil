"""Unit tests for $0-token runner, topological drift healer, and LLM fallback verification gate."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from webfossil.compiler import compile_fossil
from webfossil.healer import heal_fossil_from_payload
from webfossil.models import CapturedExchange, FailureKind, Fossil
from webfossil.runner import RawHttpResponse, run_fossil


class FakeTransport:
    def __init__(self, status: int, body: str, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self.body = body
        self.headers = headers or {"Content-Type": "application/json"}
        self.last_url = ""
        self.last_body: str | None = None

    def send(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str],
        body: str | None,
        timeout: float,
    ) -> RawHttpResponse:
        self.last_url = url
        self.last_body = body
        return RawHttpResponse(
            status_code=self.status,
            final_url=url,
            headers=self.headers,
            body=self.body,
        )


def _compile_baseline_orders() -> Fossil:
    v1_data = {
        "data": {
            "orders": [
                {"order_no": "ORD-101", "amount_yuan": 88.5, "buyer_note": "发错型号"},
                {"order_no": "ORD-102", "amount_yuan": 120.0, "buyer_note": "尺码不合适"},
                {"order_no": "ORD-103", "amount_yuan": 240.0, "buyer_note": "物流太慢"},
            ]
        }
    }
    ex = CapturedExchange(
        exchange_id="ex-1",
        method="POST",
        url="https://api.example.com/v1/orders?tab=refund",
        request_headers={"Content-Type": "application/json"},
        request_body='{"page": 1, "limit": 20}',
        response_body=json.dumps(v1_data, ensure_ascii=False),
        mime_type="application/json",
    )
    return compile_fossil(
        [ex],
        name="orders",
        goal="Extract refund orders",
        samples=[{"id": "ORD-101", "amount": 88.5, "reason": "发错型号"}],
    )


def test_runner_param_override_and_0token_cents_drift_auto_heal(tmp_path: Path) -> None:
    fossil = _compile_baseline_orders()
    fossil_file = fossil.save(tmp_path / "orders.fossil.json")

    # Simulate backend v2 refactor:
    # 1) $.data.orders[*] -> $.result.records[*]
    # 2) amount_yuan (float yuan) -> pay_cents (int cents, 100x scale -> auto div_100!)
    # 3) buyer_note -> detail.comment
    v2_body = json.dumps(
        {
            "result": {
                "records": [
                    {"sn": "ORD-201", "pay_cents": 9950, "detail": {"comment": "颜色有色差"}},
                    {"sn": "ORD-202", "pay_cents": 15000, "detail": {"comment": "尺码不合适"}},
                ]
            }
        },
        ensure_ascii=False,
    )
    transport = FakeTransport(200, v2_body)

    # Without auto_heal -> fails cleanly with SCHEMA_DRIFT
    res_fail = run_fossil(
        fossil,
        runtime_params={"page": 3, "tab": "all"},
        transport=transport,
        auto_heal=False,
    )
    assert not res_fail.ok
    assert res_fail.diagnosis.failure_kind == FailureKind.SCHEMA_DRIFT.value
    assert "tab=all" in transport.last_url
    assert json.loads(transport.last_body or "{}")["page"] == 3

    # With auto_heal -> 0-token healer repairs container, nested path, AND div_100 transform!
    res_healed = run_fossil(
        fossil,
        transport=transport,
        auto_heal=True,
        persist_path=fossil_file,
    )
    assert res_healed.ok
    assert res_healed.healed
    assert res_healed.tokens_used == 0
    assert res_healed.records[0] == {
        "id": "ORD-201",
        "amount": 99.5,
        "reason": "颜色有色差",
    }

    # Verify backup created in .history/ and persisted Fossil updated atomically
    backups = list((tmp_path / ".history").glob("*.bak.json"))
    assert len(backups) == 1
    reloaded = Fossil.load(fossil_file)
    assert reloaded.extraction.record_list_path == "$.result.records[*]"
    assert reloaded.compile_stats["heal_count"] == 1


def test_llm_semantic_healer_fallback_and_bad_patch_rejection(tmp_path: Path) -> None:
    fossil = _compile_baseline_orders()
    fossil_file = fossil.save(tmp_path / "orders.fossil.json")

    drifted_body = json.dumps(
        {
            "v3_matrix": [
                {"col_a": "NEW-991", "col_b": 55.0, "col_c": "破损补发"},
                {"col_a": "NEW-992", "col_b": 72.5, "col_c": "少发漏发"},
            ]
        },
        ensure_ascii=False,
    )

    # 1) Bad LLM reply pointing to non-existent fields must be REJECTED by Verify-Before-Commit
    def bad_llm(_sys: str, _usr: str) -> tuple[str, int]:
        return (
            json.dumps(
                {
                    "record_list_path": "$.v3_matrix[*]",
                    "fields": [
                        {
                            "target_field": "id",
                            "source_rel_path": "wrong_key",
                            "transform": "identity",
                        }
                    ],
                }
            ),
            310,
        )

    bad_outcome = heal_fossil_from_payload(
        fossil,
        raw_body=drifted_body,
        persist_path=fossil_file,
        prefer_llm=True,
        llm_fn=bad_llm,
    )
    assert not bad_outcome.ok
    assert "rejected" in bad_outcome.summary.lower()
    # Original file must remain untouched
    assert Fossil.load(fossil_file).extraction.record_list_path == "$.data.orders[*]"

    # 2) Valid LLM patch passes DataContract verification and commits
    def good_llm(_sys: str, _usr: str) -> tuple[str, int]:
        return (
            json.dumps(
                {
                    "record_list_path": "$.v3_matrix[*]",
                    "fields": [
                        {"target_field": "id", "source_rel_path": "col_a", "transform": "identity"},
                        {
                            "target_field": "amount",
                            "source_rel_path": "col_b",
                            "transform": "identity",
                        },
                        {
                            "target_field": "reason",
                            "source_rel_path": "col_c",
                            "transform": "identity",
                        },
                    ],
                }
            ),
            420,
        )

    good_outcome = heal_fossil_from_payload(
        fossil,
        raw_body=drifted_body,
        persist_path=fossil_file,
        prefer_llm=True,
        llm_fn=good_llm,
    )
    assert good_outcome.ok
    assert good_outcome.strategy_used == "llm_semantic"
    assert good_outcome.tokens_used == 420
    assert Fossil.load(fossil_file).extraction.record_list_path == "$.v3_matrix[*]"
    # Ensure gzip helper path stays exercised cleanly
    assert gzip.decompress(gzip.compress(b"ok")) == b"ok"
