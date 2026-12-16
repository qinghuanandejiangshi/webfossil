"""Constant-context stdio MCP Server exposing all compiled Fossils via 2 lightweight tools."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from webfossil import __version__
from webfossil.exporter import sanitize_skill_slug
from webfossil.models import Fossil
from webfossil.runner import HttpTransport, run_fossil

_MCP_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "list_fossils",
        "description": (
            "List all compiled $0-token WebFossil extractors/skills available in the local "
            "directory, including their goals, runtime parameters, and output schema fields."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "run_fossil",
        "description": (
            "Execute a compiled WebFossil deterministically at $0 LLM token cost with "
            "DataContract validation, auto-pagination, and schema-drift self-healing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Fossil slug name from list_fossils (without .fossil.json)",
                },
                "params": {
                    "type": "object",
                    "description": "Optional query/body parameter overrides (e.g. {'page': 2})",
                },
                "max_pages": {
                    "type": "integer",
                    "description": "Maximum pages to auto-paginate and deduplicate (default: 1)",
                    "default": 1,
                },
                "limit": {
                    "type": "integer",
                    "description": "Optional max number of records to return",
                },
                "follow_details": {
                    "type": "boolean",
                    "description": "Follow each record link to extract article text & attachments",
                    "default": False,
                },
                "auto_heal": {
                    "type": "boolean",
                    "description": "Auto-heal and persist mapping on schema drift (default: true)",
                    "default": True,
                },
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
]


def _discover_fossils(fossil_dir: Path) -> dict[str, Path]:
    mapping: dict[str, Path] = {}
    if not fossil_dir.is_dir():
        return mapping
    for path in sorted(fossil_dir.glob("*.fossil.json")):
        slug = path.name[: -len(".fossil.json")]
        mapping[slug] = path
    return mapping


def _resolve_fossil_path(fossil_dir: Path, name: str) -> Path:
    clean_name = name[: -len(".fossil.json")] if name.endswith(".fossil.json") else name
    slug = sanitize_skill_slug(clean_name)
    root = fossil_dir.resolve()
    candidate = (root / f"{slug}.fossil.json").resolve()
    if candidate.parent != root or not candidate.is_file():
        raise FileNotFoundError(f"Fossil {slug!r} not found in {root}")
    return candidate


def _call_tool(
    tool_name: str,
    arguments: dict[str, Any],
    fossil_dir: Path,
    transport: HttpTransport | None = None,
) -> dict[str, Any]:
    if tool_name == "list_fossils":
        discovered = _discover_fossils(fossil_dir)
        items: list[dict[str, Any]] = []
        for slug, fpath in discovered.items():
            try:
                f = Fossil.load(fpath)
                items.append(
                    {
                        "name": slug,
                        "goal": f.goal,
                        "tier": f.tier,
                        "params": [
                            {"name": p.name, "location": p.location, "default": p.default_value}
                            for p in f.request.params
                        ],
                        "fields": [fm.target_field for fm in f.extraction.fields],
                    }
                )
            except Exception as exc:
                items.append({"name": slug, "error": str(exc)})
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps({"fossils": items}, ensure_ascii=False, indent=2),
                }
            ],
            "isError": False,
        }

    if tool_name == "run_fossil":
        raw_name = str(arguments.get("name", ""))
        fpath = _resolve_fossil_path(fossil_dir, raw_name)
        fossil = Fossil.load(fpath)
        runtime_params = arguments.get("params") or {}
        if not isinstance(runtime_params, dict):
            raise ValueError("'params' must be a JSON object")
        max_pages = max(1, min(50, int(arguments.get("max_pages", 1))))
        raw_limit = arguments.get("limit")
        limit = max(1, int(raw_limit)) if raw_limit is not None else None
        follow_details = bool(arguments.get("follow_details", False))
        auto_heal = bool(arguments.get("auto_heal", True))

        res = run_fossil(
            fossil,
            runtime_params=runtime_params,
            transport=transport,
            auto_heal=auto_heal,
            persist_path=fpath if auto_heal else None,
            max_pages=max_pages,
            limit=limit,
            follow_details=follow_details,
        )
        payload = {
            "ok": res.ok,
            "fossil": res.fossil_name,
            "tier": res.tier_used,
            "pages_fetched": res.pages_fetched,
            "elapsed_ms": res.elapsed_ms,
            "tokens_used": res.tokens_used,
            "healed": res.healed,
            "heal_summary": res.heal_summary,
            "failure_kind": res.diagnosis.failure_kind,
            "reason": res.diagnosis.reason,
            "count": len(res.records),
            "records": res.records,
        }
        return {
            "content": [
                {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}
            ],
            "isError": not res.ok,
        }

    raise ValueError(f"Unknown MCP tool: {tool_name!r}")


def handle_mcp_message(
    msg: dict[str, Any],
    fossil_dir: str | Path,
    *,
    transport: HttpTransport | None = None,
) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 MCP message and return response dict (None for notify)."""
    method = str(msg.get("method", ""))
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    fdir = Path(fossil_dir)

    # Notifications do not carry an 'id' and expect no reply
    if msg_id is None:
        return None

    if method == "initialize":
        client_ver = str(params.get("protocolVersion", "2024-11-05"))
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": client_ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "webfossil", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": _MCP_TOOLS_SCHEMA},
        }

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        try:
            tool_result = _call_tool(tool_name, arguments, fdir, transport=transport)
            return {"jsonrpc": "2.0", "id": msg_id, "result": tool_result}
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}
                    ],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_mcp_stdio(
    fossil_dir: str | Path,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Run newline-delimited JSON-RPC 2.0 MCP server over stdio."""
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    fdir = Path(fossil_dir)
    fdir.mkdir(parents=True, exist_ok=True)

    while True:
        line = in_stream.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue

        # Also tolerate LSP-style Content-Length framing if an older host sends it
        if stripped.lower().startswith("content-length:"):
            length = int(stripped.split(":", 1)[1].strip())
            while True:
                hdr_line = in_stream.readline()
                if not hdr_line or not hdr_line.strip():
                    break
            raw_json = in_stream.read(length)
        else:
            raw_json = stripped

        try:
            msg = json.loads(raw_json)
        except json.JSONDecodeError:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            out_stream.write(json.dumps(err_resp) + "\n")
            out_stream.flush()
            continue

        reply = handle_mcp_message(msg, fdir)
        if reply is not None:
            out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
            out_stream.flush()

    return 0
