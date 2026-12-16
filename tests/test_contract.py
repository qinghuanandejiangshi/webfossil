"""Unit tests for DataContract silent-failure classification (Auth vs Bot vs Drift)."""

from __future__ import annotations

from webfossil.contract import evaluate_contract
from webfossil.models import DataContract, FailureKind


def _sample_contract() -> DataContract:
    return DataContract(
        min_records=1,
        min_non_null_ratio=0.8,
        required_fields=["order_id", "amount"],
        field_types={"order_id": "str", "amount": "float"},
    )


def test_blocks_http_200_json_auth_expired_wall() -> None:
    contract = _sample_contract()
    body = '{"code": 40101, "msg": "Session expired, please log in", "data": []}'
    diag = evaluate_contract(
        contract,
        status_code=200,
        final_url="https://portal.example.com/api/orders",
        original_url="https://portal.example.com/api/orders",
        raw_body=body,
        unpacked_root={"code": 40101, "msg": "Session expired, please log in", "data": []},
        records=[],
    )
    assert not diag.ok
    assert diag.failure_kind == FailureKind.AUTH_EXPIRED.value


def test_blocks_silent_302_redirect_to_sso_login() -> None:
    contract = _sample_contract()
    diag = evaluate_contract(
        contract,
        status_code=200,
        final_url="https://sso.example.com/auth/login?next=/api/orders",
        original_url="https://portal.example.com/api/orders",
        raw_body="<html>Sign in</html>",
        unpacked_root=None,
        records=[],
    )
    assert not diag.ok
    assert diag.failure_kind == FailureKind.AUTH_EXPIRED.value


def test_blocks_anti_bot_challenge_and_rate_limit() -> None:
    contract = _sample_contract()
    cf_html = '<html><div class="cf-turnstile">Verify you are human</div></html>'
    diag = evaluate_contract(
        contract,
        status_code=200,
        final_url="https://portal.example.com/api/orders",
        original_url="https://portal.example.com/api/orders",
        raw_body=cf_html,
        unpacked_root=None,
        records=[],
    )
    assert not diag.ok
    assert diag.failure_kind == FailureKind.ANTI_BOT_CHALLENGE.value

    diag_429 = evaluate_contract(
        contract,
        status_code=429,
        final_url="https://portal.example.com/api/orders",
        original_url="https://portal.example.com/api/orders",
        raw_body="Too Many Requests",
        unpacked_root=None,
        records=[],
    )
    assert diag_429.failure_kind == FailureKind.ANTI_BOT_CHALLENGE.value


def test_detects_field_level_schema_drift() -> None:
    contract = _sample_contract()
    # Records exist, but `amount` became None across rows due to field rename
    records = [
        {"order_id": "ORD-1", "amount": None},
        {"order_id": "ORD-2", "amount": None},
    ]
    diag = evaluate_contract(
        contract,
        status_code=200,
        final_url="https://portal.example.com/api/orders",
        original_url="https://portal.example.com/api/orders",
        raw_body='{"items": [{}, {}]}',
        unpacked_root={"items": [{}, {}]},
        records=records,
    )
    assert not diag.ok
    assert diag.failure_kind == FailureKind.SCHEMA_DRIFT.value
    assert diag.drifted_fields == ["amount"]
