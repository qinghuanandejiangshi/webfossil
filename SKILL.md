---
name: webfossil
description: "Compile web explorations (HAR or live Chrome CDP) into deterministic $0-token skills with auto-pagination, HTML/JSON drift self-healing, and constant-context MCP serving."
---

# WebFossil Skill

Use `webfossil` whenever you need to turn a dynamic website, classic HTML page, or authenticated internal dashboard into a fast, repeatable, **\$0-token** CLI command, reusable Skill, or MCP tool instead of repeatedly driving a slow browser agent.

## Core Commands

1. **Run built-in 5-stage benchmark**:
   ```bash
   uv run webfossil demo
   ```
2. **Reuse user's daily logged-in Chrome (`--cdp auto`, zero sidebar re-login!) or launch persistent session**:
   ```bash
   # Check if user's daily Chrome (chrome://inspect/#remote-debugging) or port 9222 is active:
   webfossil browser --check
   # Or launch a persistent loopback Chrome profile:
   webfossil browser --port 9222 --url "<target_url>"
   ```
3. **One-command sample-free compilation (`learn`, supports `--interactive` delta capture)**:
   ```bash
   webfossil learn --cdp auto --interactive --name <slug> --goal "<natural_language_goal>" --export-skill ./skills/<slug>
   ```
4. **Explicit-anchor compilation (`compile`)**:
   ```bash
   uv run webfossil compile --har <capture.har> --name <slug> --goal "<goal>" --samples '<json_array>' -o <slug>.fossil.json
   ```
5. **Execute at \$0 token cost with auto-pagination & drift healing (`run`)**:
   ```bash
   uv run webfossil run <slug>.fossil.json --max-pages 5 --auto-heal --json
   ```
6. **Serve all compiled Fossils via constant-context 2-tool MCP server (`mcp`)**:
   ```bash
   uv run webfossil mcp --dir ./fossils
   ```

## Safety & Failure Handling Rules
- If `webfossil run` reports `failure_kind: "auth_expired"`, ask the user to refresh their session in `webfossil browser` or pass `--header "Cookie: ..."` — never force `webfossil heal` on an unauthenticated login page.
- If `webfossil run` reports `failure_kind: "anti_bot_challenge"`, stop immediately and ask the user to complete verification manually in their browser.
