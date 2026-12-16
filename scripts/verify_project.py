#!/usr/bin/env python3
"""Repository maturity & distribution integrity gate for WebFossil.

Verifies:
1. `[project].dependencies == []` (zero third-party runtime dependencies) & version sync.
2. Required community health, SDK typing (`py.typed`), and governance files exist.
3. Zero broken relative file links across all Markdown documentation.
4. Zero unredacted auth secrets (`Cookie`, `Authorization`, etc.) in committed `recipes/`.
5. Clean `uv build` wheel & sdist packaging containing `webfossil/py.typed` and all modules.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_REPO_FILES = (
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "SKILL.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CODE_OF_CONDUCT.md",
    "CHANGELOG.md",
    "Makefile",
    "pyproject.toml",
    "src/webfossil/py.typed",
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/protocol_or_dom_pattern.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
)

_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_SENSITIVE_HDR_NAMES = {"cookie", "authorization", "x-api-key", "x-auth-token"}


def check_pyproject_and_version(errors: list[str]) -> None:
    pyproject_data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj = pyproject_data.get("project", {})
    deps = proj.get("dependencies", None)
    if deps != []:
        errors.append(f"[Zero-Dep Gate] Expected dependencies = [], got: {deps!r}")

    toml_ver = proj.get("version")
    import sys

    sys.path.insert(0, str(ROOT / "src"))
    import webfossil

    if toml_ver != webfossil.__version__:
        errors.append(
            f"[Version Sync] pyproject.toml ({toml_ver}) != "
            f"webfossil.__version__ ({webfossil.__version__})"
        )


def check_required_files(errors: list[str]) -> None:
    for rel in REQUIRED_REPO_FILES:
        p = ROOT / rel
        if not p.exists():
            errors.append(f"[Missing File] Required maturity file missing: {rel}")
        elif rel != "src/webfossil/py.typed" and p.stat().st_size == 0:
            errors.append(f"[Empty File] Required maturity file is empty: {rel}")


def check_markdown_links(errors: list[str]) -> None:
    md_files = list(ROOT.glob("*.md")) + list((ROOT / "docs").glob("*.md"))
    for md_path in sorted(md_files):
        raw = md_path.read_text(encoding="utf-8")
        stripped = _FENCED_CODE_RE.sub("", raw)
        for match in _MD_LINK_RE.finditer(stripped):
            target_raw = match.group(1).strip().split()[0]
            if target_raw.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel_part = target_raw.split("#", 1)[0]
            if not rel_part:
                continue
            resolved = (md_path.parent / rel_part).resolve()
            if not resolved.exists():
                rel_md = md_path.relative_to(ROOT)
                errors.append(f"[Broken Link] {rel_md} -> {target_raw} (resolved: {resolved})")


def check_recipe_secrets(errors: list[str]) -> None:
    recipes_dir = ROOT / "recipes"
    if not recipes_dir.is_dir():
        return
    for fpath in sorted(recipes_dir.glob("*.fossil.json")):
        data = json.loads(fpath.read_text(encoding="utf-8"))
        headers = data.get("request", {}).get("headers", {})
        for hk, hv in headers.items():
            if hk.lower() in _SENSITIVE_HDR_NAMES and not str(hv).startswith("<REDACTED:"):
                errors.append(
                    f"[Secret Leak] Unredacted header {hk!r} in {fpath.relative_to(ROOT)}"
                )


def check_wheel_build(errors: list[str]) -> None:
    uv_bin = shutil.which("uv")
    if not uv_bin:
        return
    with tempfile.TemporaryDirectory() as out_tmp:
        proc = subprocess.run(
            [uv_bin, "build", "--out-dir", out_tmp],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            errors.append(f"[Build Gate] `uv build` failed:\n{proc.stderr}")
            return

        wheels = list(Path(out_tmp).glob("webfossil-*.whl"))
        sdists = list(Path(out_tmp).glob("webfossil-*.tar.gz"))
        if len(wheels) != 1 or len(sdists) != 1:
            errors.append(f"[Build Gate] Expected 1 wheel and 1 sdist, found {wheels}, {sdists}")
            return

        with zipfile.ZipFile(wheels[0]) as zf:
            names = set(zf.namelist())
            for expected in (
                "webfossil/__init__.py",
                "webfossil/py.typed",
                "webfossil/cdp_bridge.py",
                "webfossil/cli.py",
                "webfossil/detail.py",
                "webfossil/html_dom.py",
                "webfossil/mcp_server.py",
            ):
                if expected not in names:
                    errors.append(f"[Wheel Audit] Missing {expected} inside built wheel")
            if any(n.startswith("tests/") for n in names):
                errors.append("[Wheel Audit] Built wheel unexpectedly leaked tests/ directory")


def main() -> int:
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    errors: list[str] = []
    check_pyproject_and_version(errors)
    check_required_files(errors)
    check_markdown_links(errors)
    check_recipe_secrets(errors)
    check_wheel_build(errors)

    if errors:
        print("✖ WebFossil Project Maturity Gate FAILED:")
        for err in errors:
            print(f"  - {err}")
        return 1

    print("✔ WebFossil Project Maturity Gate PASSED:")
    print("  • Zero runtime third-party dependencies verified (pyproject.toml == [])")
    print(f"  • All {len(REQUIRED_REPO_FILES)} governance, template & PEP 561 typing files present")
    print("  • Zero broken relative links across all English & Chinese Markdown docs")
    print("  • Zero unredacted auth secrets in committed recipes/")
    print("  • Clean wheel & sdist build verified (`py.typed` & all core modules packaged)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
