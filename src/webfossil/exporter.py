"""Agent-native distribution exporter: compiles a Fossil into SKILL.md + standalone 0-dep script."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from webfossil.models import Fossil

_SAFE_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_\-]{0,63}$")


def sanitize_skill_slug(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_\-]+", "-", name.strip()).strip("-").lower()
    if not slug or not _SAFE_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid skill name {name!r}; use alphanumeric/hyphen characters.")
    return slug


def export_skill_bundle(
    fossil: Fossil,
    out_dir: str | Path,
    *,
    embed_sensitive_headers: bool = False,
) -> dict[str, Path]:
    """Export a Fossil into a portable Agent Skill directory (`SKILL.md` + `run_skill.py`)."""
    slug = sanitize_skill_slug(fossil.name)
    target_dir = Path(out_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    fossil_filename = f"{slug}.fossil.json"
    fossil_out = target_dir / fossil_filename
    fossil.save(fossil_out, redact_secrets=not embed_sensitive_headers)
    if embed_sensitive_headers and os.name != "nt":
        os.chmod(fossil_out, 0o600)

    script_path = target_dir / "run_skill.py"
    script_path.write_text(
        _render_standalone_script(fossil, redact=not embed_sensitive_headers),
        encoding="utf-8",
    )
    if os.name != "nt":
        os.chmod(script_path, 0o755 if not embed_sensitive_headers else 0o700)

    skill_md_path = target_dir / "SKILL.md"
    skill_md_path.write_text(
        _render_skill_markdown(fossil, slug, fossil_filename), encoding="utf-8"
    )

    return {
        "skill_md": skill_md_path,
        "script": script_path,
        "fossil": fossil_out,
    }


def _render_skill_markdown(fossil: Fossil, slug: str, fossil_filename: str) -> str:
    params_lines: list[str] = []
    if fossil.request.params:
        params_lines.append("| 参数名 | 位置 | 默认值 |")
        params_lines.append("|---|---|---|")
        for p in fossil.request.params:
            params_lines.append(f"| `{p.name}` | `{p.location}` | `{p.default_value}` |")
    else:
        params_lines.append("无动态分页/筛选参数（可直接无参执行）。")

    fields_lines = [
        "| 输出字段 | 类型契约 | 必填 | 提取路径 (`transform`) |",
        "|---|---|---|---|",
    ]
    for fm in fossil.extraction.fields:
        req_flag = "是" if fm.required else "否"
        fields_lines.append(
            f"| `{fm.target_field}` | `{fm.fingerprint.inferred_type}` | {req_flag} | "
            f"`{fm.source_rel_path}` (`{fm.transform}`) |"
        )

    auth_note = ""
    if fossil.request.sensitive_headers:
        hdr_list = ", ".join(f"`{h}`" for h in fossil.request.sensitive_headers)
        auth_note = (
            f"\n> **鉴权安全说明**：该端点依赖敏感请求头（{hdr_list}）。默认导出已自动脱敏，"
            "运行时可通过环境变量 `WEBFOSSIL_AUTH_COOKIE` / `WEBFOSSIL_AUTH_HEADER` "
            "或 `--header` 注入最新会话。\n"
        )

    params_section = "\n".join(params_lines)
    fields_section = "\n".join(fields_lines)

    return f"""---
name: {slug}
description: "{fossil.goal} (Compiled $0-token deterministic WebFossil skill)"
---

# {slug}

{fossil.goal}

* **执行层级**：`{fossil.tier}`（0 LLM Token 消耗，确定性结构化提取 + 数据契约强校验）
* **数据源路径**：`{fossil.extraction.source_kind}` -> `{fossil.extraction.record_list_path}`
{auth_note}
## 快速调用

### 方式 A：通过 `webfossil` CLI（支持改版自动自愈）
```bash
webfossil run ./{fossil_filename} --auto-heal
```

### 方式 B：零依赖独立脚本（仅需 Python 3.11+ 标准库）
```bash
python3 ./run_skill.py
```

## 可选运行时参数 (`--param key=value`)

{params_section}

## 输出数据契约 (Schema)

{fields_section}
"""


def _inline_html_dom_source() -> str:
    raw = Path(__file__).with_name("html_dom.py").read_text(encoding="utf-8")
    lines = [
        line for line in raw.splitlines() if line.strip() != "from __future__ import annotations"
    ]
    return "\n".join(lines) + "\n"


def _render_standalone_script(fossil: Fossil, *, redact: bool) -> str:
    embedded_spec = json.dumps(fossil.to_dict(redact_secrets=redact), ensure_ascii=False, indent=2)
    html_helper = _inline_html_dom_source() if fossil.extraction.source_kind == "html_dom" else ""
    return f'''#!/usr/bin/env python3
"""Standalone $0-token deterministic WebFossil runner for '{fossil.name}' (stdlib only)."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import urllib.parse
import urllib.request

{html_helper}
FOSSIL_SPEC = json.loads({embedded_spec!r})
_REL_SEG_RE = re.compile(r"([^\\.\\[\\]]+)(?:\\[(\\d+|\\*)\\])?")


def _extract_records(root, list_path: str):
    path = list_path.strip()
    if path in ("$", "$[*]"):
        if isinstance(root, list):
            return [x for x in root if isinstance(x, dict)]
        return [root] if isinstance(root, dict) else []
    if path.startswith("$."):
        path = path[2:]
    nodes = [root]
    for part in path.split("."):
        m = _REL_SEG_RE.fullmatch(part)
        if not m:
            return []
        key, idx = m.group(1), m.group(2)
        nxt = []
        for n in nodes:
            if isinstance(n, dict) and key in n:
                v = n[key]
                if idx is None:
                    nxt.append(v)
                elif idx == "*" and isinstance(v, list):
                    nxt.extend(v)
                elif idx and idx.isdigit() and isinstance(v, list) and int(idx) < len(v):
                    nxt.append(v[int(idx)])
        nodes = nxt
    return [x for x in nodes if isinstance(x, dict)]


def _extract_val(rec: dict, rel_path: str, transform: str):
    cur = rec
    for part in rel_path.split("."):
        m = _REL_SEG_RE.fullmatch(part)
        if not m or not isinstance(cur, dict) or m.group(1) not in cur:
            return None
        cur = cur[m.group(1)]
        idx = m.group(2)
        if idx is not None:
            if not isinstance(cur, list) or not cur:
                return None
            cur = cur[0] if idx == "*" else (cur[int(idx)] if int(idx) < len(cur) else None)
    if cur is None or transform == "identity":
        return cur
    if transform == "div_100":
        return round(float(cur) / 100.0, 4)
    if transform == "to_float":
        return float(re.sub(r"[^\\d\\.\\-]", "", str(cur)))
    if transform == "to_int":
        return int(re.sub(r"[^\\d\\-]", "", str(cur)))
    return cur


def main() -> int:
    parser = argparse.ArgumentParser(description=FOSSIL_SPEC["goal"])
    parser.add_argument("--param", action="append", default=[], help="Override param key=value")
    parser.add_argument("--header", action="append", default=[], help="Override header Name:Value")
    args = parser.parse_args()

    req_spec = FOSSIL_SPEC["request"]
    query = dict(req_spec.get("query_params", {{}}))
    body = req_spec.get("body")
    body_json = json.loads(body) if body and body.lstrip().startswith("{{") else None

    for item in args.param:
        if "=" not in item:
            raise SystemExit(f"Invalid --param {{item!r}}, expected key=value")
        k, v = item.split("=", 1)
        if body_json is not None and k in body_json:
            body_json[k] = v
        else:
            query[k] = v

    if body_json is not None:
        body = json.dumps(body_json, ensure_ascii=False)

    url = req_spec["url"]
    if query:
        url = f"{{url}}{{'&' if '?' in url else '?'}}{{urllib.parse.urlencode(query)}}"

    headers = {{
        k: v for k, v in req_spec.get("headers", {{}}).items()
        if not str(v).startswith("<REDACTED:")
    }}
    if os.environ.get("WEBFOSSIL_AUTH_COOKIE"):
        headers["Cookie"] = os.environ["WEBFOSSIL_AUTH_COOKIE"]
    if os.environ.get("WEBFOSSIL_AUTH_HEADER"):
        hk, hv = os.environ["WEBFOSSIL_AUTH_HEADER"].split(":", 1)
        headers[hk.strip()] = hv.strip()
    for item in args.header:
        hk, hv = item.split(":", 1)
        headers[hk.strip()] = hv.strip()

    req = urllib.request.Request(
        url,
        data=body.encode("utf-8") if body else None,
        headers=headers,
        method=req_spec["method"],
    )
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        raw = resp.read()
        if "gzip" in resp.headers.get("Content-Encoding", "").lower():
            raw = gzip.decompress(raw)
        text = raw.decode("utf-8", errors="replace")

    ext = FOSSIL_SPEC["extraction"]
    src_kind = ext.get("source_kind", "json")
    if src_kind == "next_data":
        m_nd = re.search(
            r"<script[^>]*\\bid=[\\"']__NEXT_DATA__[\\"'][^>]*>(.*?)</script>",
            text,
            re.IGNORECASE | re.DOTALL,
        )
        root = json.loads(m_nd.group(1).strip()) if m_nd else {{}}
    elif src_kind == "html_dom":
        root = parse_html_dom_payload(text) or {{}}
    else:
        cleaned = text.lstrip()
        if cleaned.startswith(")]}}',"):
            cleaned = cleaned[5:].lstrip()
        root = json.loads(cleaned)
    rows = [
        {{
            f["target_field"]: _extract_val(r, f["source_rel_path"], f["transform"])
            for f in ext["fields"]
        }}
        for r in _extract_records(root, ext["record_list_path"])
    ]
    if len(rows) < FOSSIL_SPEC["contract"].get("min_records", 1):
        err = "Contract violation: insufficient records (possible drift or expired auth)"
        print(json.dumps({{"ok": False, "error": err}}, ensure_ascii=False), file=sys.stderr)
        return 2
    out_obj = {{"ok": True, "count": len(rows), "records": rows}}
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(out_obj, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''
