"""Command-line interface for WebFossil."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from webfossil import __version__
from webfossil._term import Style
from webfossil.browser import (
    build_browser_launch_cmd,
    find_chromium_binary,
    launch_debug_browser,
    probe_cdp_status,
    stop_debug_browser,
)
from webfossil.capture import capture_via_cdp, load_har_exchanges
from webfossil.compiler import compile_fossil, distill_request_and_tier, rank_candidates
from webfossil.demo_target import run_interactive_demo
from webfossil.exporter import export_skill_bundle, sanitize_skill_slug
from webfossil.healer import heal_fossil_from_payload
from webfossil.learner import learn_fossil
from webfossil.mcp_server import serve_mcp_stdio
from webfossil.models import CapturedExchange, Fossil
from webfossil.runner import StdlibHttpTransport, materialize_request, run_fossil


def _parse_samples_arg(samples_arg: str | None) -> list[dict[str, Any]] | None:
    if not samples_arg:
        return None
    candidate_path = Path(samples_arg)
    if candidate_path.is_file():
        raw = json.loads(candidate_path.read_text(encoding="utf-8"))
    else:
        raw = json.loads(samples_arg)
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list) and all(isinstance(x, dict) for x in raw):
        return raw
    raise ValueError("--samples must be a JSON object, array of objects, or path to a JSON file")


def _parse_fill_args(raw_fills: list[str] | None) -> list[tuple[str, str]] | None:
    if not raw_fills:
        return None
    pairs: list[tuple[str, str]] = []
    for item in raw_fills:
        if "=" not in item:
            raise ValueError(f"Invalid --fill {item!r}, expected CSS_SELECTOR=VALUE")
        sel, val = item.split("=", 1)
        pairs.append((sel.strip(), val))
    return pairs


def _load_exchanges_from_args(args: argparse.Namespace) -> list[CapturedExchange]:
    if getattr(args, "har", None):
        return load_har_exchanges(args.har, include_noise=getattr(args, "include_noise", False))
    if getattr(args, "cdp", None):
        return capture_via_cdp(
            args.cdp,
            navigate_url=getattr(args, "url", None),
            duration_sec=getattr(args, "duration", 4.0),
            include_noise=getattr(args, "include_noise", False),
            interactive=getattr(args, "interactive", False),
            click_selector=getattr(args, "click", None),
            fill_inputs=_parse_fill_args(getattr(args, "fill", None)),
        )
    raise ValueError("Specify either --har <file.har> or --cdp <http://127.0.0.1:9222>")


def _print_compiled_summary(fossil: Fossil, out_path: Path) -> None:
    st = Style()
    print(f"{st.bold_green('✔ Compiled Fossil')} -> {st.bold(str(out_path))}")
    waf_tag = (
        st.yellow(f" [WAF shield: {', '.join(fossil.request.waf_signals) or 'browser-locked'}]")
        if fossil.request.waf_protected
        else ""
    )
    print(f"  {st.dim('•')} Tier         : {st.bold_cyan(fossil.tier)} ($0 token replay){waf_tag}")
    print(f"  {st.dim('•')} Endpoint     : {st.cyan(fossil.request.method)} {fossil.request.url}")
    print(
        f"  {st.dim('•')} Record Path  : {fossil.extraction.source_kind} :: "
        f"{st.green(fossil.extraction.record_list_path)}"
    )
    field_list = ", ".join(f.target_field for f in fossil.extraction.fields)
    print(f"  {st.dim('•')} Fields ({len(fossil.extraction.fields)})   : {field_list}")


def _cmd_inspect(args: argparse.Namespace) -> int:
    st = Style()
    exchanges = load_har_exchanges(args.har, include_noise=args.include_noise)
    samples = _parse_samples_arg(args.samples)
    sample_texts = args.sample_text or None

    if not samples and not sample_texts:
        print(
            f"{st.badge('INSPECT', 'cyan')} Loaded {st.bold(str(len(exchanges)))} "
            f"candidate exchanges from {st.cyan(str(args.har))}:"
        )
        for ex in exchanges[: args.top]:
            print(
                f"  {st.dim(f'[{ex.exchange_id}]')} {st.green(str(ex.status_code))} "
                f"{st.cyan(f'{ex.method:<4}')} {ex.url} {st.dim(f'({len(ex.response_body)} B)')}"
            )
        return 0

    ranked = rank_candidates(
        exchanges,
        samples=samples,
        sample_texts=sample_texts,
    )
    if not ranked:
        err_st = Style(enabled=False)
        _ = err_st
        print(
            "✖ No matching candidate endpoints found for the given sample anchors.",
            file=sys.stderr,
        )
        return 1

    print(
        f"{st.badge('PROVENANCE', 'cyan')} Top {st.bold(str(min(args.top, len(ranked))))} matches "
        f"across {len(exchanges)} filtered exchanges:"
    )
    for idx, cand in enumerate(ranked[: args.top], start=1):
        _, tier = distill_request_and_tier(cand.exchange, cand.source_kind)
        fields_preview = ", ".join(f"{k}<-{v[0]}({v[1]})" for k, v in cand.matched_fields.items())
        print(
            f"  {st.bold_cyan(f'#{idx}')} score={st.bold_green(f'{cand.score:<6}')} "
            f"tier={st.cyan(f'{tier.value:<12}')} "
            f"{cand.exchange.method} {cand.exchange.url}"
        )
        print(
            f"     {st.dim('•')} source={cand.source_kind.value} "
            f"path={st.green(cand.record_list_path)} "
            f"records={st.bold(str(cand.record_count))} fields=[{fields_preview}]"
        )
    return 0


def _cmd_compile(args: argparse.Namespace) -> int:
    exchanges = _load_exchanges_from_args(args)
    samples = _parse_samples_arg(args.samples)
    sample_texts = args.sample_text or None

    slug = sanitize_skill_slug(args.name)
    fossil = compile_fossil(
        exchanges,
        name=slug,
        goal=args.goal,
        samples=samples,
        sample_texts=sample_texts,
        auto_expand_fields=args.auto_expand,
        origin_page_url=args.url,
        prefer_browser=args.prefer_browser,
    )
    out_path = Path(args.output) if args.output else Path(f"{slug}.fossil.json")
    fossil.save(out_path, redact_secrets=args.redact)
    _print_compiled_summary(fossil, out_path)
    return 0


def _cmd_learn(args: argparse.Namespace) -> int:
    exchanges = _load_exchanges_from_args(args)
    slug = sanitize_skill_slug(args.name)
    fossil, meta = learn_fossil(
        exchanges,
        name=slug,
        goal=args.goal,
        origin_page_url=args.url,
        use_llm=not args.no_llm,
        prefer_browser=args.prefer_browser,
    )
    out_path = Path(args.output) if args.output else Path(f"{slug}.fossil.json")
    fossil.save(out_path, redact_secrets=args.redact)

    st = Style()
    sample_str = json.dumps(meta["inferred_sample"], ensure_ascii=False)
    tok_used = meta["tokens_used"]
    learn_detail = f"(tokens={tok_used}, sample={sample_str})"
    print(
        f"{st.badge('LEARN', 'cyan')} Anchor synthesized via "
        f"{st.bold_cyan(str(meta['strategy']))} {st.dim(learn_detail)}"
    )
    _print_compiled_summary(fossil, out_path)

    if args.export_skill:
        bundle = export_skill_bundle(fossil, args.export_skill)
        print(f"  {st.dim('•')} Skill Bundle : {st.cyan(str(bundle['skill_md']))}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    fossil_path = Path(args.fossil)
    fossil = Fossil.load(fossil_path)

    runtime_params: dict[str, Any] = {}
    for item in args.param:
        if "=" not in item:
            print(f"Invalid --param {item!r}, expected key=value", file=sys.stderr)
            return 2
        k, v = item.split("=", 1)
        runtime_params[k] = v

    extra_headers: dict[str, str] = {}
    for item in args.header:
        if ":" not in item:
            print(f"Invalid --header {item!r}, expected Name:Value", file=sys.stderr)
            return 2
        hk, hv = item.split(":", 1)
        extra_headers[hk.strip()] = hv.strip()

    res = run_fossil(
        fossil,
        runtime_params=runtime_params,
        extra_headers=extra_headers,
        cdp_endpoint=args.cdp,
        auto_heal=args.auto_heal,
        persist_path=fossil_path if args.auto_heal else None,
        max_pages=args.max_pages,
        page_delay_ms=args.page_delay_ms,
        allow_unsafe_l1=args.allow_unsafe_l1,
        limit=args.limit,
        follow_details=args.follow_details,
        detail_max_chars=args.detail_max_chars,
        download_attachments_dir=args.download_attachments,
    )

    if args.json:
        out = {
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
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        st = Style()
        if res.healed:
            badge = st.badge("OK • HEALED", "magenta")
        elif res.ok:
            badge = st.badge("OK", "green")
        else:
            badge = st.badge(f"FAILED • {res.diagnosis.failure_kind}", "red")

        elapsed_tag = st.green(f"{res.elapsed_ms} ms")
        print(
            f"{badge} {st.bold(res.fossil_name)} {st.dim('|')} tier={st.cyan(res.tier_used)} "
            f"{st.dim('|')} pages={res.pages_fetched} {st.dim('|')} {elapsed_tag} "
            f"{st.dim('|')} tokens={st.bold_green(str(res.tokens_used))} "
            f"{st.dim('|')} records={st.bold(str(len(res.records)))}"
        )
        if res.healed and res.heal_summary:
            print(f"  {st.magenta('🩹 Auto-heal patch:')} {res.heal_summary}")
        if not res.ok:
            err_st = Style(enabled=False)
            _ = err_st
            print(f"  ✖ Reason: {res.diagnosis.reason}", file=sys.stderr)
        else:
            print(json.dumps(res.records, ensure_ascii=False, indent=2))

    return 0 if res.ok else 1


def _cmd_heal(args: argparse.Namespace) -> int:
    fossil_path = Path(args.fossil)
    fossil = Fossil.load(fossil_path)

    if args.from_body:
        raw_body = Path(args.from_body).read_text(encoding="utf-8")
        mime_type = ""
    else:
        method, full_url, headers, body = materialize_request(fossil.request)
        resp = StdlibHttpTransport().send(
            method=method,
            url=full_url,
            headers=headers,
            body=body,
            timeout=15.0,
        )
        raw_body = resp.body
        mime_type = resp.headers.get("Content-Type", "")

    outcome = heal_fossil_from_payload(
        fossil,
        raw_body=raw_body,
        mime_type=mime_type,
        persist_path=None if args.dry_run else fossil_path,
        prefer_llm=args.prefer_llm,
    )
    if not outcome.ok:
        print(f"✖ Heal failed ({outcome.strategy_used}): {outcome.summary}", file=sys.stderr)
        return 1

    st = Style()
    print(
        f"{st.badge('HEALED', 'magenta')} Repaired via {st.bold_cyan(outcome.strategy_used)} "
        f"{st.green(f'(tokens={outcome.tokens_used})')}"
    )
    print(f"  {st.dim('•')} Patch  : {outcome.summary}")
    if outcome.backup_path:
        print(f"  {st.dim('•')} Backup : {st.dim(str(outcome.backup_path))}")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    st = Style()
    fossil = Fossil.load(args.fossil)
    paths = export_skill_bundle(
        fossil,
        args.out_dir,
        embed_sensitive_headers=args.embed_auth,
    )
    print(f"{st.bold_green('✔ Exported Agent Skill Bundle')} for {st.bold(fossil.name)}:")
    for label, p in paths.items():
        print(f"  {st.dim('•')} {st.cyan(f'{label:<8}')}: {p}")
    return 0


def _cmd_browser(args: argparse.Namespace) -> int:
    from webfossil.cdp_bridge import (
        query_running_bridge,
        read_active_port_ws,
        start_persistent_bridge_daemon,
        stop_running_bridge,
    )

    st = Style()
    endpoint = f"http://127.0.0.1:{args.port}"

    if args.authorize:
        print(
            "👉 请在日常 Chrome 弹出的提示框中点击一次『允许 / Allow』...",
            file=sys.stderr,
            flush=True,
        )
        bridge_info = start_persistent_bridge_daemon()
        reused = bridge_info.get("reused_existing", False)
        status_note = "Reused active bridge" if reused else "Authorized persistent bridge"
        print(f"{st.bold_green(f'✔ {status_note}')} (0 future popups across all CLI & MCP calls)")
        print(f"  {st.dim('•')} Open Tabs : {len(bridge_info.get('pages', []))}")
        return 0

    if args.stop:
        closed_port = stop_debug_browser(endpoint)
        closed_bridge = stop_running_bridge() if args.port == 9222 else False
        if closed_port or closed_bridge:
            if closed_port:
                print(f"Stopped CDP browser at {endpoint}")
            if closed_bridge:
                print("Stopped persistent daily Chrome bridge")
        else:
            print(f"No active CDP browser or bridge at {endpoint}")
        return 0

    if args.check:
        port_st = probe_cdp_status(endpoint)
        if args.port != 9222:
            print(json.dumps({"dedicated_port_session": port_st}, ensure_ascii=False, indent=2))
            return 0 if port_st["reachable"] else 1

        # Passive check: NEVER open an unapproved WebSocket to DevToolsActivePort during --check!
        running_bridge = query_running_bridge()
        if running_bridge:
            daily_status: dict[str, Any] = running_bridge
        else:
            passive_port = read_active_port_ws()
            if passive_port is not None:
                daily_status = {
                    "reachable": False,
                    "remote_debugging_enabled": True,
                    "persistent_bridge_authorized": False,
                    "source_file": str(passive_port[0]),
                    "hint": (
                        "Run `webfossil browser --authorize` once and click Allow in Chrome "
                        "so all future `--cdp auto` calls reuse 1 connection without popups."
                    ),
                }
            else:
                daily_status = {
                    "reachable": False,
                    "remote_debugging_enabled": False,
                    "hint": (
                        "Open chrome://inspect/#remote-debugging in daily Chrome "
                        "to share login without re-login"
                    ),
                }

        combined = {
            "daily_main_browser_auto": daily_status,
            "dedicated_port_session": port_st,
        }
        print(json.dumps(combined, ensure_ascii=False, indent=2))
        ok = bool(daily_status.get("reachable")) or bool(port_st["reachable"])
        return 0 if ok else 1

    if args.dry_run:
        binary = find_chromium_binary() or "<chrome-binary>"
        cmd = build_browser_launch_cmd(
            binary,
            port=args.port,
            profile_dir=args.profile_dir,
            start_url=args.url,
            headless=args.headless,
        )
        print(" ".join(f'"{c}"' if " " in c else c for c in cmd))
        return 0

    info = launch_debug_browser(
        port=args.port,
        profile_dir=args.profile_dir,
        start_url=args.url,
        headless=args.headless,
    )
    st = Style()
    brw_label = f"({info.get('browser', 'Chromium')})"
    print(
        f"{st.bold_green('✔ CDP Browser ready')} at {st.bold_cyan(str(info['endpoint']))} "
        f"{st.dim(brw_label)}"
    )
    print(f"  {st.dim('•')} Open Tabs : {len(info.get('pages', []))}")
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    return serve_mcp_stdio(args.dir)


def _cmd_demo(args: argparse.Namespace) -> int:
    m = run_interactive_demo(artifact_dir=args.keep_artifacts)
    ok = (
        m["v1_ok"]
        and m["v1_count"] == 4
        and m["v1_pages"] == 2
        and m["auth_trap_blocked"]
        and m["healed_ok"]
        and m["html_healed_ok"]
    )
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="webfossil",
        description=(
            "WebFossil: Compile web explorations into $0-token deterministic "
            "skills with drift self-healing."
        ),
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # inspect
    p_ins = sub.add_parser(
        "inspect", help="Inspect HAR traffic and rank candidate endpoints by sample provenance"
    )
    p_ins.add_argument("har", help="Path to .har capture file")
    p_ins.add_argument("--samples", help="JSON sample object/array or path to sample JSON file")
    p_ins.add_argument("--sample-text", nargs="+", help="Free-text values visible on the page")
    p_ins.add_argument("--top", type=int, default=5, help="Max candidates to display")
    p_ins.add_argument(
        "--include-noise", action="store_true", help="Do not prune static/telemetry requests"
    )
    p_ins.set_defaults(func=_cmd_inspect)

    # learn (sample-free autonomous compilation)
    p_lrn = sub.add_parser(
        "learn",
        help="One-command sample-free compilation from natural-language goal (HAR or live CDP)",
    )
    lrn_src = p_lrn.add_mutually_exclusive_group(required=True)
    lrn_src.add_argument("--har", help="Path to .har file")
    lrn_src.add_argument("--cdp", help="Local Chrome CDP endpoint (e.g. http://127.0.0.1:9222)")
    p_lrn.add_argument("--name", required=True, help="Skill/Fossil slug name")
    p_lrn.add_argument("--goal", required=True, help="Natural-language extraction goal")
    p_lrn.add_argument("--url", help="Target page URL (optional navigation URL in CDP mode)")
    p_lrn.add_argument("--duration", type=float, default=4.0, help="CDP capture duration (seconds)")
    p_lrn.add_argument(
        "--interactive",
        action="store_true",
        help="Record incremental CDP traffic while you click in Chrome until pressing ENTER",
    )
    p_lrn.add_argument(
        "--fill",
        action="append",
        default=[],
        help="Fill webpage input via CDP before clicking (SELECTOR=VALUE, repeatable)",
    )
    p_lrn.add_argument(
        "--click",
        help="CSS selector to click via CDP (or ENTER to submit filled input)",
    )
    p_lrn.add_argument(
        "--no-llm", action="store_true", help="Force $0-token heuristic anchor synthesis"
    )
    p_lrn.add_argument(
        "--prefer-browser",
        action="store_true",
        help="Lock execution tier to L2 real browser context (anti-bot safe)",
    )
    p_lrn.add_argument("--redact", action="store_true", help="Redact sensitive auth headers")
    p_lrn.add_argument("--export-skill", help="Optional directory to also export SKILL.md bundle")
    p_lrn.add_argument("-o", "--output", help="Output .fossil.json file path")
    p_lrn.set_defaults(func=_cmd_learn)

    # compile (explicit sample anchor compilation)
    p_cmp = sub.add_parser(
        "compile", help="Compile HAR or live Chrome CDP session using explicit sample anchors"
    )
    src_grp = p_cmp.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--har", help="Path to .har file")
    src_grp.add_argument("--cdp", help="Local Chrome CDP endpoint (e.g. http://127.0.0.1:9222)")
    p_cmp.add_argument("--name", required=True, help="Skill/Fossil slug name (e.g. refund-orders)")
    p_cmp.add_argument(
        "--goal", required=True, help="One-line description of what this skill extracts/does"
    )
    p_cmp.add_argument("--samples", help="Structured JSON sample(s) or JSON file path")
    p_cmp.add_argument("--sample-text", nargs="+", help="Quick free-text anchors visible in UI")
    p_cmp.add_argument(
        "--auto-expand", action="store_true", help="Include all sibling fields in matched record"
    )
    p_cmp.add_argument("--url", help="Target page URL (optional navigation URL in CDP mode)")
    p_cmp.add_argument(
        "--duration", type=float, default=4.0, help="CDP network capture window in seconds"
    )
    p_cmp.add_argument(
        "--interactive",
        action="store_true",
        help="Record incremental CDP traffic while you click in Chrome until pressing ENTER",
    )
    p_cmp.add_argument(
        "--fill",
        action="append",
        default=[],
        help="Fill webpage input via CDP before clicking (SELECTOR=VALUE, repeatable)",
    )
    p_cmp.add_argument(
        "--click",
        help="CSS selector to click via CDP (or ENTER to submit filled input)",
    )
    p_cmp.add_argument(
        "--redact", action="store_true", help="Redact sensitive auth headers when saving"
    )
    p_cmp.add_argument(
        "--prefer-browser",
        action="store_true",
        help="Lock execution tier to L2 real browser context (anti-bot safe)",
    )
    p_cmp.add_argument("--include-noise", action="store_true")
    p_cmp.add_argument("-o", "--output", help="Output .fossil.json file path")
    p_cmp.set_defaults(func=_cmd_compile)

    # run
    p_run = sub.add_parser(
        "run", help="Replay a compiled Fossil deterministically at $0 token cost"
    )
    p_run.add_argument("fossil", help="Path to .fossil.json")
    p_run.add_argument(
        "--param", action="append", default=[], help="Override query/body param (key=value)"
    )
    p_run.add_argument(
        "--header", action="append", default=[], help="Override request header (Name:Value)"
    )
    p_run.add_argument(
        "--cdp",
        help="Chrome CDP endpoint ('auto' for daily logged-in Chrome, or http://127.0.0.1:9222)",
    )
    p_run.add_argument(
        "--allow-unsafe-l1",
        action="store_true",
        help="Force raw Python HTTP downgrade even on WAF-protected sites (not recommended)",
    )
    p_run.add_argument(
        "--max-pages", type=int, default=1, help="Auto-paginate up to N pages and deduplicate"
    )
    p_run.add_argument(
        "--page-delay-ms", type=float, default=0.0, help="Polite delay in ms between pages"
    )
    p_run.add_argument("--limit", type=int, help="Cap returned records to top N items")
    p_run.add_argument(
        "--follow-details",
        action="store_true",
        help="Open each record's detail URL to extract concrete body text & attachment links",
    )
    p_run.add_argument(
        "--detail-max-chars",
        type=int,
        default=1500,
        help="Max characters of detail-page article text to extract per record (default: 1500)",
    )
    p_run.add_argument(
        "--download-attachments",
        help="Directory to download discovered attachments (.pdf/.doc/.docx/.xlsx/.zip, etc.)",
    )
    p_run.add_argument(
        "--auto-heal", action="store_true", help="Auto-repair and update Fossil on schema drift"
    )
    p_run.add_argument("--json", action="store_true", help="Emit machine-readable JSON envelope")
    p_run.set_defaults(func=_cmd_run)

    # heal
    p_heal = sub.add_parser(
        "heal", help="Repair a drifted Fossil from live endpoint or saved response file"
    )
    p_heal.add_argument("fossil", help="Path to .fossil.json")
    p_heal.add_argument(
        "--from-body", help="Path to saved new response body (fetches live if omitted)"
    )
    p_heal.add_argument(
        "--prefer-llm", action="store_true", help="Force LLM semantic healer over 0-token healer"
    )
    p_heal.add_argument(
        "--dry-run", action="store_true", help="Preview heal patch without modifying Fossil file"
    )
    p_heal.set_defaults(func=_cmd_heal)

    # export
    p_exp = sub.add_parser(
        "export", help="Export a Fossil into an Agent SKILL.md + standalone 0-dep Python runner"
    )
    p_exp.add_argument("fossil", help="Path to .fossil.json")
    p_exp.add_argument(
        "--out-dir", required=True, help="Target directory for exported Skill bundle"
    )
    p_exp.add_argument(
        "--embed-auth", action="store_true", help="Keep raw auth headers (sets 0600 permissions)"
    )
    p_exp.set_defaults(func=_cmd_export)

    # browser
    p_brw = sub.add_parser(
        "browser", help="Launch or check a persistent local Chrome CDP session on 127.0.0.1"
    )
    p_brw.add_argument("--port", type=int, default=9222, help="Loopback debugging port")
    p_brw.add_argument("--profile-dir", help="Persistent browser profile path")
    p_brw.add_argument("--url", help="Initial URL to open")
    p_brw.add_argument("--headless", action="store_true", help="Run in headless=new mode")
    p_brw.add_argument(
        "--authorize",
        action="store_true",
        help="Authorize daily Chrome ONCE and keep a persistent bridge (0 repeat popups)",
    )
    p_brw.add_argument("--check", action="store_true", help="Passively check CDP status (0 popups)")
    p_brw.add_argument("--stop", action="store_true", help="Close active CDP browser / bridge")
    p_brw.add_argument(
        "--dry-run", action="store_true", help="Print launch command without starting"
    )
    p_brw.set_defaults(func=_cmd_browser)

    # mcp
    p_mcp = sub.add_parser(
        "mcp", help="Start constant-context stdio MCP Server exposing all Fossils in a directory"
    )
    p_mcp.add_argument(
        "--dir", default=".", help="Directory containing *.fossil.json artifacts (default: .)"
    )
    p_mcp.set_defaults(func=_cmd_mcp)

    # demo
    p_demo = sub.add_parser(
        "demo", help="Run 5-stage live local benchmark (learn -> paginate -> trap -> API/HTML heal)"
    )
    p_demo.add_argument(
        "--keep-artifacts", help="Optional directory to save generated demo Fossil & SKILL.md"
    )
    p_demo.set_defaults(func=_cmd_demo)

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
