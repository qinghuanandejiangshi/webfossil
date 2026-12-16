<div align="center">

# WebFossil 🦴⚡

**Compile any logged-in Chrome tab into a deterministic \$0-token skill — 23x–67x faster than sidebar browser agents, with automatic drift self-healing.**

**[English](./README.md)** · **[简体中文](./README.zh-CN.md)** · **[Quickstart](./docs/quickstart.md)** · **[Architecture](./docs/architecture.md)** · **[Troubleshooting](./docs/troubleshooting.md)**

[![CI](https://github.com/qinghuanandejiangshi/webfossil/actions/workflows/ci.yml/badge.svg)](https://github.com/qinghuanandejiangshi/webfossil/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Runtime Deps](https://img.shields.io/badge/runtime_deps-0_(stdlib_only)-22c55e.svg)](./pyproject.toml)
[![Measured Speedup](https://img.shields.io/badge/vs_sidebar_agent-23x--67x_faster-0ea5e9.svg)](#measured-head-to-head-benchmark)
[![Agent Native](https://img.shields.io/badge/Agent-SKILL.md_%2B_2--Tool_MCP-a855f7.svg)](./SKILL.md)
[![Typed](https://img.shields.io/badge/PEP_561-py.typed-64748b.svg)](./src/webfossil/py.typed)
[![Glama MCP Server](https://glama.ai/mcp/servers/qinghuanandejiangshi/webfossil/badges/score.svg)](https://glama.ai/mcp/servers/qinghuanandejiangshi/webfossil)
[![License: MIT](https://img.shields.io/badge/License-MIT-eab308.svg)](./LICENSE)

<br/>

<img src="./assets/demo.gif" alt="WebFossil Live Demo: Measured 269ms vs 18.00s Sidebar Benchmark, WAF Shield & $0-Token Drift Auto-Heal" width="100%"/>

<sub>
  <a href="#measured-head-to-head-benchmark">Benchmarks</a> •
  <a href="#how-it-works">How It Works</a> •
  <a href="#30-second-zero-config-quickstart">30s Quickstart</a> •
  <a href="#production-workflow">Production Workflow</a> •
  <a href="#cli-command-cheat-sheet">CLI Reference</a> •
  <a href="#wild-web-blind-benchmark-14--14-architectures-passed">14/14 Live Matrix</a>
</sub>

</div>

---

## Measured Head-to-Head Benchmark

Today's AI web automation forces developers into an expensive three-way trap:
1. **Isolated Sidebar Webviews Force Constant Re-Login**: Built-in agent browsers open blank sandboxed profiles where you must re-authenticate every SaaS dashboard, 2FA prompt, and corporate SSO gate.
2. **Vision / DOM Loops Burn Seconds & Tens of Thousands of Tokens**: Every repeat run screenshots the page and ships raw DOM/HTML to the cloud.
3. **Raw Python Scrapers Self-Sabotage on WAFs & Silently Corrupt on Redesigns**: Replaying a browser's `cf_clearance` cookie over Python's TLS stack triggers Cloudflare/Akamai blocks, while UI/API refactors return HTTP-200 empty arrays.

We benchmarked **WebFossil** head-to-head against a built-in AI Sidebar Browser Agent on the exact same machine (macOS) and live target (`https://github.com/trending`, 561 KB HTML, extracting all 13 trending repositories):

| Execution Mode | Single-Page Latency | LLM Tokens / Page | Login & Anti-Bot Posture | Schema / DOM Redesign Behavior |
| :--- | :---: | :---: | :--- | :--- |
| **Built-in Agent Sidebar Browser**<br/>*(Measured: Flash model, 1 clean step)* | **18.00 s** | **54,013 tokens**<br/>*(+ screenshot & 19 KB DOM)* | Blank isolated sandbox requires re-login & often fails corporate SSO | Re-runs full cloud vision/DOM LLM inference every time |
| **Hand-Written Python Scraper** | 1.17 s – 1.99 s | 0 tokens | Raw Python TLS clashes with `cf_clearance` cookies → triggers WAF ban | **Silent HTTP-200 empty/corrupt rows**; manual rewrite |
| **WebFossil `L3` (Stdlib HTTP)**<br/>*(Headless CI / Server mode)* | **1.17 s – 1.99 s**<br/>*(**9x – 15x faster**)* | **0 tokens (\$0.00)** | Clean stdlib HTTP for public / token-authenticated endpoints | **DataContract gate + \$0-token fingerprint auto-heal** |
| **WebFossil `L2` (Open Daily Chrome)**<br/>*(Measured: `--cdp auto` live session)* | **0.27 s – 0.78 s**<br/>*(**23x – 67x faster**)* | **0 tokens (\$0.00)**<br/>*(0 bytes sent to LLM)* | **Zero re-login (`--cdp auto`) + warm HTTP/2 pool + WAF anti-sabotage shield** | **DataContract gate + \$0-token / LLM dual-mode auto-heal** |

> [!TIP]
> **Why is `WebFossil L2` (`269 ms` warm / `779 ms` median) even faster than raw Python `urllib` (`1,168 ms`–`1,995 ms`)?**
> Your already-open Chrome tab maintains an active **HTTP/2 & QUIC TLS connection pool** to the origin—eliminating cold DNS, TCP, and TLS handshakes—while `WebFossil` executes `window.fetch` directly in memory (zero tab rendering, zero screenshots) and unpacks the payload locally in `< 5 ms`.

---

## How It Works

```mermaid
flowchart LR
    A["Daily Logged-In Chrome<br/>(--cdp auto / HAR)"] --> B["Universal 9-Protocol<br/>Provenance Compiler"]
    B --> C[".fossil.json Artifact<br/>(Paths + Fingerprints + Contract)"]
    C --> D["$0-Token Tiered Runner<br/>(L1 HTTP / L2 Browser Fetch / L3 SSR)"]
    D --> E{"DataContract Gate"}
    E -- "Valid" --> F["Clean JSON / SKILL.md /<br/>2-Tool Constant MCP"]
    E -- "Auth / WAF Wall" --> G["1st-Second Circuit Breaker<br/>(Protects Account & IP)"]
    E -- "Schema Drift" --> H["Ambiguity-Guarded Healer<br/>(0-Token Topology + Optional LLM)"]
    H -- "Verified Patch" --> C
```

### Six Engineering Pillars

| Pillar | What It Solves & How It Works |
| :--- | :--- |
| **1. Zero-Relogin Daily Chrome (`--cdp auto`)** | Attaches to Chrome's official `DevToolsActivePort` once `chrome://inspect/#remote-debugging` is toggled in daily Chrome/Edge/Brave. No browser restart, no sidebar re-login, zero cookies uploaded to any cloud. |
| **2. WAF Anti-Self-Sabotage Shield** | Detects **Cloudflare (`cf-ray` / `cf_clearance`), Akamai, DataDome, PerimeterX, and Imperva** at compile time. Locks execution to `l2_cdp_fetch` inside genuine Chrome TLS with `1.1s–2.0s` human jitter, and **blocks unsafe raw Python `urllib` downgrades**. |
| **3. Zero-Rule 9-Protocol Unpacker** | Zero domain hardcoding. Unpacks REST/GraphQL/XSSI JSON, NDJSON, Next.js `__NEXT_DATA__`, Next.js App Router `self.__next_f.push` RSC streams, Islands/Inertia (`data-props`/`data-page`), `<script type="application/json">`, `JSON-LD`, RSS/Atom XML, and HTML DOM (UTF-8 & GB18030). |
| **4. Search Action, Pagination & Attachments** | Operates search boxes & sort buttons during compile (`--fill`, `--click`) and parameterizes queries (`--param q=...`). Supports Cursor/Offset/GraphQL pagination plus **2-level detail full-text & `.pdf`/`.docx`/`.xlsx` attachment download** (`--follow-details`, `--download-attachments`). |
| **5. HTTP-200 Trap & Ambiguity-Guarded Heal** | Separates `auth_expired` (e.g. HTTP-200 `{"code": 40101, "msg": "Please log in"}`), `anti_bot_challenge`, and `schema_drift`. Heals moved containers, renamed keys & redesigned HTML at **\$0 token cost**, while refusing blind guesses on tied same-scale columns (`0.08` margin guard). |
| **6. Zero Runtime Deps & 2-Tool MCP** | `dependencies = []` (100% Python 3.11+ stdlib). Exports redacted `SKILL.md` + standalone `run_skill.py` bundles, or hosts 500+ fossils behind a **constant 2-tool (`list_fossils`, `run_fossil`) stdio MCP server** (`< 250` tokens context overhead). |

---

## 30-Second Zero-Config Quickstart

Run the built-in 5-stage local dynamic portal benchmark (no API keys, no internet, no browser setup required):

```bash
uv run webfossil demo
```

Try a live real-world recipe immediately:

```bash
uv run webfossil run recipes/github-trending.fossil.json --json
```

Install globally as a standalone CLI:

```bash
uv tool install .
webfossil --version
```

---

## Production Workflow

### Step 1 · Connect a Browser Session (Choose Mode A or Mode B)

* **Mode A — Reuse Your Daily Logged-In Chrome *(Primary 90% Flagship: Zero Re-Login)***:
  Instantly shares all existing sessions, SSO certs, and warm HTTP/2 pools in your daily Chrome/Edge/Brave. Toggle `chrome://inspect/#remote-debugging` once, then authorize the persistent multiplexed bridge (click **Allow** once; `0` repeat popups all day, valid without expiration until Chrome quits or `webfossil browser --stop` runs):
  ```bash
  webfossil browser --authorize
  webfossil browser --check
  ```
* **Mode B — Dedicated Persistent Profile *(10% Unattended Cron & Account-Isolation Mode)***:
  Like a blank browser on first launch (requires a 1-time initial login), **but fundamentally different from an IDE sidebar webview**: ① launches your machine's genuine Google Chrome (zero `--enable-automation` flag, so corporate SSO & extensions work), ② persists sessions permanently on disk (`~/.webfossil/browser-profile`, `0700`) shared across Claude Code, Cursor, and `--headless` background cron jobs with `0` popups & `0` banners on your daily Chrome, and ③ replays at **`0.27s–0.78s` & `0 tokens`** instead of repeating `18s / 54k-token` cloud vision loops:
  ```bash
  webfossil browser --port 9333 --url "https://target-portal.example.com"
  # Pass --cdp http://127.0.0.1:9333 to learn / compile / run (supports --headless after 1st login):
  webfossil browser --port 9333 --stop
  ```

> [!IMPORTANT]
> **Local-Only Security Boundary**: Chrome's remote debugging socket binds strictly to `127.0.0.1` loopback. Whenever you run `webfossil export` or `save(..., redact_secrets=True)`, sensitive headers (`Cookie`, `Authorization`, `X-Api-Key`) are automatically stripped to `<REDACTED>` so artifacts are safe to commit to Git.

### Step 2 · Compile Any Action or Dashboard (`learn` or `compile`)

```bash
# Option A: Interactive delta capture — click "Search" in Chrome, press ENTER, compile to Skill!
webfossil learn \
  --cdp auto \
  --interactive \
  --name refund-orders \
  --goal "Extract order ID, amount in USD/yuan, and refund reason" \
  --export-skill ./skills/refund-orders

# Option B: Deterministic sample-anchored compile from HAR or live CDP
webfossil compile \
  --har portal.har \
  --name refund-orders \
  --goal "Extract refund orders" \
  --samples '[{"order_id": "ORD-2026-9001", "amount": 199.5, "reason": "Wrong size"}]'
```

### Step 3 · Replay at \$0 Token Cost (Pagination, Detail Text & Attachments, Drift Healing)

```bash
# Fast list replay via open Chrome's HTTP/2 pool (--cdp auto), auto-paginating & auto-healing drift
webfossil run refund-orders.fossil.json --cdp auto --max-pages 5 --auto-heal --json

# Deep 2-level search: override query param, extract full article text, and download PDF/Word/Excel attachments (~1.0s, 0 tokens!)
webfossil run policy-search.fossil.json --param q="medical" --limit 3 --follow-details --download-attachments ./downloads --json
```

### Step 4 · Plug Into Any AI Agent (2-Tool MCP) or Python Pipeline

Add `webfossil mcp` to **Claude Code, Cursor, Codex, Windsurf, or Antigravity**:

```json
{
  "mcpServers": {
    "webfossil": {
      "command": "webfossil",
      "args": ["mcp", "--dir", "/Users/you/.webfossil/fossils"]
    }
  }
}
```

* **Try & Inspect on Glama**: Browse WebFossil's live MCP tool schemas (`list_fossils`, `run_fossil`), check its quality score on [Glama MCP Directory](https://glama.ai/mcp/servers/qinghuanandejiangshi/webfossil), or test tool calls online via [MCP Inspector](https://glama.ai/mcp/inspector).

Or call the typed zero-dependency Python SDK directly ([`examples/sdk_quickstart.py`](./examples/sdk_quickstart.py)):

```python
from webfossil import Fossil, run_fossil

fossil = Fossil.load("recipes/github-trending.fossil.json")
result = run_fossil(fossil, cdp_endpoint="auto", auto_heal=True)
if result.ok:
    print(f"Extracted {len(result.records)} rows in {result.elapsed_ms} ms (0 tokens)")
```

---

## CLI Command Cheat Sheet

| Command | Purpose | Common Flags |
| :--- | :--- | :--- |
| `webfossil demo` | Run 5-stage offline dynamic benchmark (compile → paginate → auth trap → API/HTML heal) | `--keep-artifacts <dir>` |
| `webfossil browser` | Check daily Chrome `DevToolsActivePort` or launch/stop a dedicated persistent profile | `--check`, `--port 9222`, `--stop` |
| `webfossil learn` | Sample-free compilation from natural-language goal over live CDP or HAR | `--cdp auto`, `--interactive`, `--fill`, `--click` |
| `webfossil compile` | Precision sample-anchored compilation from visible UI values or JSON rows | `--samples`, `--fill`, `--click`, `--prefer-browser` |
| `webfossil inspect` | Prune HAR noise and rank candidate endpoints by sample provenance score | `--samples`, `--sample-text`, `--top 5` |
| `webfossil run` | Deterministic \$0-token replay with pagination, detail/attachment drill-down & auto-heal | `--cdp auto`, `--follow-details`, `--download-attachments` |
| `webfossil heal` | Repair and preview schema/DOM drift patches from live traffic or saved payloads | `--dry-run`, `--from-body`, `--prefer-llm` |
| `webfossil export` | Export redacted `SKILL.md` + zero-dependency standalone `run_skill.py` bundle | `--out-dir <dir>`, `--embed-auth` |
| `webfossil mcp` | Start constant-context 2-tool (`list_fossils`, `run_fossil`) stdio MCP server | `--dir <fossils_dir>` |

---

## Wild-Web Blind Benchmark (`14 / 14` Architectures Passed)

Verified live across **14 diverse public web architectures** with **zero site-specific rules** (reproducible anytime via [`benchmarks/live_matrix.py`](./benchmarks/live_matrix.py)), plus 5 ready-to-run artifacts in [`recipes/`](./recipes):

* **Ready-to-Run Recipes**: [`github-trending.fossil.json`](./recipes/github-trending.fossil.json) · [`hacker-news.fossil.json`](./recipes/hacker-news.fossil.json) · [`hn-algolia-frontpage.fossil.json`](./recipes/hn-algolia-frontpage.fossil.json) · [`hf-daily-papers.fossil.json`](./recipes/hf-daily-papers.fossil.json) · [`crates-summary.fossil.json`](./recipes/crates-summary.fossil.json)

<details>
<summary><b>View Full 14-Site Live Architecture &amp; Protocol Matrix (Click to expand)</b></summary>

<br/>

| # | Live Target | Web Architecture / Protocol | Key Torture-Test Challenge Verified | Status |
| :-: | :--- | :--- | :--- | :-: |
| 1 | `crates.io` | Pure Client SPA (`ember` + live Chrome CDP) | Distilled background `/api/v1/summary` XHR from live browser render → L1 JSON replay | ✅ Pass |
| 2 | `graphql.anilist.co` | GraphQL `POST` API | Disambiguated same-URL queries + 3-page typed `variables.page` auto-pagination | ✅ Pass |
| 3 | `huggingface.co/papers` | Modern Islands SSR (`data-props`) | Unpacked HTML-escaped JSON hydration props inside custom island attributes | ✅ Pass |
| 4 | `github.com/.../issues` | React Embedded `<script type="application/json">` | Located deep issue list inside `react-app.embeddedData` payload | ✅ Pass |
| 5 | `en.wikipedia.org` | Dense Multi-Table SSR HTML (10+ tables) | Selected primary data table while ignoring `hcaptcha` script string false positives | ✅ Pass |
| 6 | `dev.to` | Feed HTML with Row-0 Sponsored Billboard | Consensus medoid row selection skipped row-0 ad card automatically | ✅ Pass |
| 7 | `v2ex.com` | Nested Layout Wrapper Boxes | Leaf-density filter rejected 628-leaf outer container to lock onto real topic rows | ✅ Pass |
| 8 | `news.ycombinator.com` | Legacy Split-Row Nested `<table>` | Grouped `<tr class="athing">` + subtext companion rows & stripped dynamic numeric IDs | ✅ Pass |
| 9 | `github.com/trending` | Tailwind Utility-Class Card List (561 KB) | Measured `269 ms` warm L2 replay (`67x` faster than `18.00 s` sidebar agent) | ✅ Pass |
| 10 | `books.toscrape.com` | Classic E-Commerce Product Grid | Value-shape morphology extracted `£51.77` prices, titles, and relative links | ✅ Pass |
| 11 | `lobste.rs` | Semantic `<ol>` Story Stream | Zero-sample heuristic anchor synthesis extracted titles, URLs, and tags | ✅ Pass |
| 12 | `pypi.org` | RSS 2.0 XML Feed | Automatic XML-to-isomorphic-record unpacking without external XML libraries | ✅ Pass |
| 13 | `github.com/python/cpython` | Atom Namespace XML Feed | Namespace-agnostic Atom `<entry>` & `<link href>` normalization | ✅ Pass |
| 14 | `registry.npmjs.org` | Deep 80-Field Search REST JSON | Variance bonus & depth penalty skipped constant `score=1.0` & nested avatar noise | ✅ Pass |

</details>

---

## Honest Engineering Scope: The 95% Sweet Spot vs. 5% Boundaries

WebFossil is built as **compliant deterministic infrastructure for workflows you already have legitimate access to**—never a grey-hat anti-bot cracker. Stating exact physical boundaries upfront saves engineering time:

* **✅ The 95% Sweet Spot (Where WebFossil Excels)**:
  * **Session- & TLS-Bound Protected Portals (`L2`)**: Corporate SSO / 2FA dashboards, SaaS admin panels, and sites behind **Cloudflare (`cf_clearance`), Akamai, or DataDome** where executing inside your own authenticated Chrome TLS stack (`--cdp auto`, 1-click persistent multiplexed bridge) avoids raw Python TLS-mismatch blocks and eliminates sidebar re-logins.
  * **Modern & Legacy Data Surfaces (`L1` / `L3`)**: REST, GraphQL (`variables.page` pagination), Next.js `__NEXT_DATA__` & App Router RSC streams, Islands `data-props`, RSS/Atom XML, complex HTML tables, and 2-level detail full-text + `.pdf`/`.docx`/`.xlsx` attachment downloads.
* **⛔ The 5% Deliberate Out-of-Scope Boundaries**:
  * **Per-Request Obfuscated JS VM Ciphertext Gates**: High-security dynamic polymorphism WAFs (e.g., financial/enterprise obfuscated JS VMs like Kasada / RuiShu) that generate one-time-use encrypted URL/cookie tokens per click to prevent request replay and actively block DevTools debuggers.
  * **Non-Text & Encrypted Binary Surfaces**: Pure `<canvas>` / WebGL pixel-rendered text, custom encrypted font glyph maps, or encrypted binary/Protobuf responses.
  * **CAPTCHA Bypass & Blind Write RPA**: Never solves or bypasses human verification challenges (halts immediately for human confirmation) and focuses on deterministic read/search/download compilation rather than multi-step stateful form submissions.

---

## Documentation & Governance

| Resource | Description |
| :--- | :--- |
| [简体中文完整文档 (`README.zh-CN.md`)](./README.zh-CN.md) | Full Simplified Chinese overview, measured benchmarks, and CLI cheat sheet |
| [Quickstart & Agent Integration (`docs/quickstart.md`)](./docs/quickstart.md) | Daily Chrome `--cdp auto` setup, `learn` vs `compile`, MCP & Python SDK recipes |
| [Architecture & Algorithms (`docs/architecture.md`)](./docs/architecture.md) | 5-layer compiler pipeline, 9-protocol unpacker, and ambiguity-guarded healing |
| [Troubleshooting & Boundaries (`docs/troubleshooting.md`)](./docs/troubleshooting.md) | Diagnosing `auth_expired` / `anti_bot_challenge` / `schema_drift` & honest physical limits |
| [Python SDK Quickstart (`examples/sdk_quickstart.py`)](./examples/sdk_quickstart.py) | Runnable end-to-end Python SDK script (`learn_fossil`, `run_fossil`, drift healing) |
| [Contributing](./CONTRIBUTING.md) · [Security](./SECURITY.md) · [Changelog](./CHANGELOG.md) | Zero-dependency contribution rules, credential redaction policy & release history |

## License

MIT © [William Echo (Jinyang Zhao)](./LICENSE)
