"""Core typed data models for WebFossil (zero external dependencies)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any


class ExecutionTier(StrEnum):
    """Deterministic execution tier ordered by runtime efficiency."""

    L1_HTTP = "l1_http"
    L2_CDP_FETCH = "l2_cdp_fetch"
    L3_SSR_HTML = "l3_ssr_html"


class PayloadSourceKind(StrEnum):
    """Structured payload extraction source inside an HTTP response."""

    JSON = "json"
    NDJSON = "ndjson"
    NEXT_DATA = "next_data"
    RSC_FLIGHT = "rsc_flight"
    EMBEDDED_JSON = "embedded_json"
    INITIAL_STATE = "initial_state"
    JSON_LD = "json_ld"
    XML_FEED = "xml_feed"
    HTML_DOM = "html_dom"


class FailureKind(StrEnum):
    """Classified runtime failure categories preventing silent data corruption."""

    NONE = "none"
    AUTH_EXPIRED = "auth_expired"
    ANTI_BOT_CHALLENGE = "anti_bot_challenge"
    SCHEMA_DRIFT = "schema_drift"
    TRANSIENT_NETWORK = "transient_network"


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


@dataclass(slots=True)
class CapturedExchange:
    """Normalized HTTP request/response exchange from HAR or live CDP capture."""

    exchange_id: str
    method: str
    url: str
    request_headers: dict[str, str] = field(default_factory=dict)
    request_body: str | None = None
    status_code: int = 200
    response_headers: dict[str, str] = field(default_factory=dict)
    response_body: str = ""
    mime_type: str = ""
    duration_ms: float = 0.0


@dataclass(slots=True)
class FieldFingerprint:
    """Compact structural & value signature enabling 0-token drift self-healing."""

    inferred_type: str = "str"
    prefix_hint: str | None = None
    pattern_kind: str | None = None
    sample_values: list[Any] = field(default_factory=list)
    numeric_range: list[float] | None = None
    source_key_tokens: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FieldFingerprint:
        return cls(
            inferred_type=str(data.get("inferred_type", "str")),
            prefix_hint=data.get("prefix_hint"),
            pattern_kind=data.get("pattern_kind"),
            sample_values=list(data.get("sample_values", [])),
            numeric_range=list(data["numeric_range"]) if data.get("numeric_range") else None,
            source_key_tokens=list(data.get("source_key_tokens", [])),
        )


@dataclass(slots=True)
class FieldMapping:
    """Maps a relative path inside each record item to a target output field."""

    target_field: str
    source_rel_path: str
    transform: str = "identity"
    required: bool = True
    fingerprint: FieldFingerprint = field(default_factory=FieldFingerprint)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FieldMapping:
        return cls(
            target_field=str(data["target_field"]),
            source_rel_path=str(data["source_rel_path"]),
            transform=str(data.get("transform", "identity")),
            required=bool(data.get("required", True)),
            fingerprint=FieldFingerprint.from_dict(data.get("fingerprint", {})),
        )


@dataclass(slots=True)
class ParamSpec:
    """Runtime-overridable query or JSON body parameter discovered during compilation."""

    name: str
    location: str  # "query" | "json_body"
    path_or_key: str
    default_value: Any = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ParamSpec:
        return cls(
            name=str(data["name"]),
            location=str(data["location"]),
            path_or_key=str(data["path_or_key"]),
            default_value=data.get("default_value"),
        )


@dataclass(slots=True)
class RequestSpec:
    """Minimized, replayable HTTP request blueprint."""

    method: str
    url: str
    query_params: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    sensitive_headers: list[str] = field(default_factory=list)
    dynamic_signature_headers: list[str] = field(default_factory=list)
    waf_protected: bool = False
    waf_signals: list[str] = field(default_factory=list)
    body: str | None = None
    params: list[ParamSpec] = field(default_factory=list)

    def redacted_headers(self) -> dict[str, str]:
        sensitive = {h.lower() for h in self.sensitive_headers}
        out: dict[str, str] = {}
        for k, v in self.headers.items():
            if k.lower() in sensitive:
                out[k] = f"<REDACTED:{len(v)}chars>"
            else:
                out[k] = v
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RequestSpec:
        return cls(
            method=str(data["method"]).upper(),
            url=str(data["url"]),
            query_params={str(k): str(v) for k, v in data.get("query_params", {}).items()},
            headers={str(k): str(v) for k, v in data.get("headers", {}).items()},
            sensitive_headers=list(data.get("sensitive_headers", [])),
            dynamic_signature_headers=list(data.get("dynamic_signature_headers", [])),
            waf_protected=bool(data.get("waf_protected", False)),
            waf_signals=list(data.get("waf_signals", [])),
            body=data.get("body"),
            params=[ParamSpec.from_dict(p) for p in data.get("params", [])],
        )


@dataclass(slots=True)
class ExtractionSpec:
    """Deterministic extraction path and field projections over unpacked payload."""

    source_kind: str = PayloadSourceKind.JSON.value
    record_list_path: str = "$"
    fields: list[FieldMapping] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExtractionSpec:
        return cls(
            source_kind=str(data.get("source_kind", PayloadSourceKind.JSON.value)),
            record_list_path=str(data.get("record_list_path", "$")),
            fields=[FieldMapping.from_dict(f) for f in data.get("fields", [])],
        )


@dataclass(slots=True)
class DataContract:
    """Runtime invariant contract preventing silent HTTP-200 garbage propagation."""

    min_records: int = 1
    min_non_null_ratio: float = 0.5
    required_fields: list[str] = field(default_factory=list)
    field_types: dict[str, str] = field(default_factory=dict)
    auth_error_keywords: list[str] = field(
        default_factory=lambda: [
            "login required",
            "please log in",
            "token expired",
            "session expired",
            "unauthorized",
            "not authenticated",
            "请先登录",
            "登录已过期",
            "未登录",
        ]
    )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DataContract:
        default_kw = cls().auth_error_keywords
        return cls(
            min_records=int(data.get("min_records", 1)),
            min_non_null_ratio=float(data.get("min_non_null_ratio", 0.5)),
            required_fields=list(data.get("required_fields", [])),
            field_types={str(k): str(v) for k, v in data.get("field_types", {}).items()},
            auth_error_keywords=list(data.get("auth_error_keywords", default_kw)),
        )


@dataclass(slots=True)
class Fossil:
    """Compiled zero-token artifact ready for replay, self-healing, and Skill export."""

    name: str
    goal: str
    tier: str
    request: RequestSpec
    extraction: ExtractionSpec
    contract: DataContract
    schema_version: str = "1.0"
    origin_page_url: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    compile_stats: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, *, redact_secrets: bool = False) -> dict[str, Any]:
        payload = asdict(self)
        if redact_secrets:
            payload["request"]["headers"] = self.request.redacted_headers()
        return payload

    def save(self, path: str | Path, *, redact_secrets: bool = False) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(
            json.dumps(self.to_dict(redact_secrets=redact_secrets), ensure_ascii=False, indent=2)
            + "\n",
            encoding="utf-8",
        )
        tmp.replace(target)
        return target

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Fossil:
        return cls(
            schema_version=str(data.get("schema_version", "1.0")),
            name=str(data["name"]),
            goal=str(data.get("goal", "")),
            tier=str(data.get("tier", ExecutionTier.L1_HTTP.value)),
            origin_page_url=data.get("origin_page_url"),
            created_at=str(data.get("created_at", utc_now_iso())),
            updated_at=str(data.get("updated_at", utc_now_iso())),
            request=RequestSpec.from_dict(data["request"]),
            extraction=ExtractionSpec.from_dict(data["extraction"]),
            contract=DataContract.from_dict(data.get("contract", {})),
            compile_stats=dict(data.get("compile_stats", {})),
        )

    @classmethod
    def load(cls, path: str | Path) -> Fossil:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)


@dataclass(slots=True)
class Diagnosis:
    """Contract evaluation diagnosis."""

    ok: bool
    failure_kind: str = FailureKind.NONE.value
    reason: str = "ok"
    drifted_fields: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ExecutionResult:
    """Structured result of running a Fossil."""

    ok: bool
    fossil_name: str
    tier_used: str
    records: list[dict[str, Any]]
    elapsed_ms: float
    status_code: int
    diagnosis: Diagnosis
    tokens_used: int = 0
    healed: bool = False
    heal_summary: str | None = None
    pages_fetched: int = 1
