# Security Policy & Compliance Boundaries

WebFossil interacts directly with authenticated local browser sessions, HAR network captures, and exported AI Agent skills. Security and user credential isolation are first-class requirements.

---

## Supported Versions

| Version | Supported |
| :--- | :---: |
| `1.0.x` | ✅ Yes |
| `< 1.0` | ❌ No |

---

## Built-In Security Guarantees

1. **Loopback-Only Browser Debugging (`127.0.0.1`)**:
   * `webfossil browser` always passes `--remote-debugging-address=127.0.0.1` so Chrome DevTools Protocol sockets are never exposed to LAN/WAN interfaces.
   * Dedicated browser profile directories (`~/.webfossil/browser-profile`) are created with `0700` permissions on POSIX systems.
2. **Automatic Secret Redaction by Default**:
   * Headers matching authentication patterns (`Cookie`, `Authorization`, `*Token*`, `*Api-Key*`, `*Secret*`, `*Session*`) are automatically tagged in `sensitive_headers`.
   * `webfossil export` redacts all sensitive header values (`<REDACTED:Nchars>`) by default so exported `SKILL.md` bundles and `.fossil.json` recipes can be safely committed to version control. When `--embed-auth` is explicitly requested, output files are restricted to `0600` / `0700` permissions.
3. **Path-Traversal & Injection Prevention**:
   * MCP `run_fossil` and `export_skill_bundle` strictly sanitize skill slugs (`^[a-zA-Z0-9][a-zA-Z0-9_\-]{0,63}$`) and verify resolved parent directories to prevent `../` path traversal.
   * In-page CDP `window.fetch` and selector evaluation serialize all parameters via `json.dumps` rather than raw string interpolation.
4. **Ethical Anti-Bot & Access-Control Compliance**:
   * WebFossil operates exclusively within the user's own authorized session context. It intentionally halts (`anti_bot_challenge`) upon encountering CAPTCHA or rate-limit walls and **never** attempts to bypass, solve, or defeat human-verification gates.

---

## Reporting a Vulnerability

Please **do not** open a public GitHub Issue for security vulnerabilities (such as credential leakage, SSRF/path traversal in MCP mode, or unsafe code execution in exported runners).

Instead, please report vulnerabilities privately via **GitHub Private Vulnerability Reporting** (`Security` tab → `Report a vulnerability`) with:
* Affected version and component (`capture.py`, `mcp_server.py`, `exporter.py`, etc.);
* Minimal reproduction steps;
* Impact assessment.

We aim to acknowledge reports within **48 hours** and ship a verified patch within **7 days**.
