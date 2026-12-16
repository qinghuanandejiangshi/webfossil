# Changelog

All notable changes to **WebFossil** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [1.0.0] - 2026-12-16

### Added
* **Zero-Dependency Core Engine (`dependencies = []`)**: Pure Python 3.11+ standard-library package with full PEP 561 `py.typed` SDK exports and TTY/`NO_COLOR`-aware CLI UI.
* **1-Click Persistent Daily Chrome Bridge (`--cdp auto`, `webfossil browser --authorize`)**: Auto-discovers running Chrome/Edge/Brave via `DevToolsActivePort` and multiplexes unlimited tab operations over a single keep-alive Browser WebSocket (`Target.attachToTarget(flatten=True)`) so users approve once with zero repeat popups or sidebar re-logins.
* **WAF Anti-Self-Sabotage Shield**: Automatic detection of Cloudflare (`cf-ray`, `cf_clearance`), Akamai, DataDome, PerimeterX, and Imperva; locks protected targets to `l2_cdp_fetch` inside genuine browser TLS contexts with human-rhythm pagination jitter and blocks unsafe raw Python `urllib` TLS downgrades.
* **Site-Agnostic 9-Protocol Unpacker**: Unified extraction across REST/GraphQL/XSSI JSON, NDJSON, Next.js `__NEXT_DATA__`, Next.js App Router `self.__next_f.push` RSC Flight streams, Islands/Inertia (`data-props`/`data-page`), generic `<script type="application/json">`, Schema.org `JSON-LD`, RSS 2.0 / Atom XML, and classic/Tailwind HTML DOM (with UTF-8 and GB18030 charset auto-decoding).
* **Interactive Search Compilation & 2-Level Attachment Drill-Down**: Supports `--interactive`, `--fill`, and `--click` CDP capture plus `--follow-details` and `--download-attachments` to extract full detail-page article text and download `.pdf`/`.doc`/`.docx`/`.xlsx`/`.zip` files at `$0` token cost.
* **Multi-Page Auto-Pagination**: Automatic Cursor, Offset, and typed GraphQL `variables.page` traversal with `total` / `hasNextPage` early stopping and duplicate-page loop protection.
* **DataContract Gate & Ambiguity-Guarded Auto-Healing**: Separates silent HTTP-200 auth walls (`auth_expired`), `anti_bot_challenge`, and `schema_drift`. Dual-mode `$0`-token topological fingerprint healer + optional OpenAI-compatible LLM semantic fallback with `Ambiguity Margin Guard` and `.history/` atomic backups.
* **Agent-Native Distribution**: `webfossil export` generates redacted `SKILL.md` bundles + physically isolated `run_skill.py` scripts; `webfossil mcp` exposes unlimited compiled fossils through a constant 2-tool (`list_fossils`, `run_fossil`) stdio MCP server.
