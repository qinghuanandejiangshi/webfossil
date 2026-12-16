"""Data contract gatekeeper: blocks silent HTTP-200 failures and classifies drift vs auth/bot."""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

from webfossil.models import DataContract, Diagnosis, FailureKind

_LOGIN_PATH_RE = re.compile(r"/(?:login|signin|sign-in|sso|passport|auth/login)\b", re.IGNORECASE)
_CAPTCHA_MARKERS = (
    "cf-turnstile",
    "g-recaptcha",
    "hcaptcha",
    "verify you are human",
    "enable javascript and cookies to continue",
    "__cf_chl_opt",
)
_AUTH_ERROR_CODES = {401, 403, 40100, 40101, 10001, "401", "403", "UNAUTHENTICATED", "UNAUTHORIZED"}


def _matches_expected_type(val: Any, expected_type: str) -> bool:
    if expected_type == "bool":
        return isinstance(val, bool)
    if expected_type == "int":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected_type == "float":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected_type == "str":
        return isinstance(val, str)
    return True


def _detect_json_auth_error(root: Any, keywords: list[str]) -> str | None:
    if not isinstance(root, dict):
        return None
    for code_key in ("code", "errno", "err_code", "status_code", "errorCode"):
        if code_key in root and root[code_key] in _AUTH_ERROR_CODES:
            return f"API returned auth error {code_key}={root[code_key]!r}"

    for msg_key in ("msg", "message", "error", "detail", "errMsg"):
        val = root.get(msg_key)
        if isinstance(val, str) and val.strip():
            lower_msg = val.lower()
            for kw in keywords:
                if kw.lower() in lower_msg:
                    return f"API message indicates expired auth: {val!r}"
    return None


def evaluate_contract(
    contract: DataContract,
    *,
    status_code: int,
    final_url: str,
    original_url: str,
    raw_body: str,
    unpacked_root: Any | None,
    records: list[dict[str, Any]],
) -> Diagnosis:
    """Validate response against DataContract and classify any failure deterministically."""
    if status_code == 0 or status_code >= 500:
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.TRANSIENT_NETWORK.value,
            reason=f"Upstream network/server failure (HTTP {status_code})",
        )

    body_lower = raw_body[:16384].lower()

    if status_code == 429 or (
        status_code in (403, 503) and any(marker in body_lower for marker in _CAPTCHA_MARKERS)
    ):
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.ANTI_BOT_CHALLENGE.value,
            reason=(
                f"Anti-bot challenge or rate-limit detected (HTTP {status_code}). "
                "Complete verification manually in browser or reduce request frequency."
            ),
        )

    # On HTTP 200, legitimate pages often load recaptcha/hcaptcha scripts for comments or mention
    # them in prose; only classify as an anti-bot wall when structured record extraction failed!
    if (
        status_code == 200
        and len(records) < contract.min_records
        and any(marker in body_lower for marker in _CAPTCHA_MARKERS)
    ):
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.ANTI_BOT_CHALLENGE.value,
            reason=(
                "Anti-bot challenge wall detected on HTTP 200 with zero valid records. "
                "Complete verification manually in browser."
            ),
        )

    if status_code in (401, 403):
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.AUTH_EXPIRED.value,
            reason=f"HTTP {status_code} authentication/authorization rejected",
        )

    # Detect silent 302 redirect to login/SSO page returning HTTP 200
    orig_path = urllib.parse.urlsplit(original_url).path
    final_path = urllib.parse.urlsplit(final_url).path
    if final_path != orig_path and _LOGIN_PATH_RE.search(final_path):
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.AUTH_EXPIRED.value,
            reason=f"Redirected to login endpoint: {final_url}",
        )

    # Detect HTTP-200 JSON auth wall (e.g. {"code": 40101, "msg": "请先登录"})
    auth_json_reason = _detect_json_auth_error(unpacked_root, contract.auth_error_keywords)
    if auth_json_reason:
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.AUTH_EXPIRED.value,
            reason=auth_json_reason,
        )

    # Detect HTTP-200 HTML login wall when structured extraction failed
    if not records and any(kw.lower() in body_lower for kw in contract.auth_error_keywords):
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.AUTH_EXPIRED.value,
            reason="Response body contains login/session-expired prompt",
        )

    if unpacked_root is None:
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.SCHEMA_DRIFT.value,
            reason="Failed to unpack expected structured payload from response body",
        )

    if len(records) < contract.min_records:
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.SCHEMA_DRIFT.value,
            reason=(
                f"Record count {len(records)} below contract minimum {contract.min_records} "
                "(container path likely moved)"
            ),
        )

    drifted_fields: list[str] = []
    n_records = len(records)

    for req_field in contract.required_fields:
        expected_type = contract.field_types.get(req_field)
        valid_count = 0
        for rec in records:
            val = rec.get(req_field)
            if val is None or (isinstance(val, str) and not val.strip()):
                continue
            if expected_type and not _matches_expected_type(val, expected_type):
                continue
            valid_count += 1

        ratio = valid_count / max(1, n_records)
        if ratio < contract.min_non_null_ratio:
            drifted_fields.append(req_field)

    if drifted_fields:
        return Diagnosis(
            ok=False,
            failure_kind=FailureKind.SCHEMA_DRIFT.value,
            reason=(
                f"Required fields fell below {contract.min_non_null_ratio:.0%} valid threshold: "
                f"{', '.join(drifted_fields)}"
            ),
            drifted_fields=drifted_fields,
        )

    return Diagnosis(ok=True, failure_kind=FailureKind.NONE.value, reason="ok")
