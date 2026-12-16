"""WebFossil: Compile web explorations into deterministic $0-token skills with drift healing."""

from webfossil.browser import (
    discover_active_browser_ws,
    find_chromium_binary,
    launch_debug_browser,
    probe_cdp_status,
    stop_debug_browser,
)
from webfossil.capture import capture_via_cdp, load_har_exchanges, sync_cdp_credentials
from webfossil.compiler import compile_fossil, detect_waf_signals, rank_candidates
from webfossil.contract import evaluate_contract
from webfossil.detail import extract_detail_content
from webfossil.exporter import export_skill_bundle
from webfossil.healer import HealOutcome, heal_fossil_from_payload
from webfossil.learner import learn_fossil
from webfossil.models import (
    CapturedExchange,
    DataContract,
    Diagnosis,
    ExecutionResult,
    ExecutionTier,
    ExtractionSpec,
    FailureKind,
    FieldFingerprint,
    FieldMapping,
    Fossil,
    ParamSpec,
    PayloadSourceKind,
    RequestSpec,
)
from webfossil.runner import StdlibHttpTransport, run_fossil

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "CapturedExchange",
    "DataContract",
    "Diagnosis",
    "ExecutionResult",
    "ExecutionTier",
    "ExtractionSpec",
    "FailureKind",
    "FieldFingerprint",
    "FieldMapping",
    "Fossil",
    "HealOutcome",
    "ParamSpec",
    "PayloadSourceKind",
    "RequestSpec",
    "StdlibHttpTransport",
    "capture_via_cdp",
    "compile_fossil",
    "detect_waf_signals",
    "discover_active_browser_ws",
    "evaluate_contract",
    "export_skill_bundle",
    "extract_detail_content",
    "find_chromium_binary",
    "heal_fossil_from_payload",
    "launch_debug_browser",
    "learn_fossil",
    "load_har_exchanges",
    "probe_cdp_status",
    "rank_candidates",
    "run_fossil",
    "stop_debug_browser",
    "sync_cdp_credentials",
]
