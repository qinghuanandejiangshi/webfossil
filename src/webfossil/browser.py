"""Zero-friction local Chromium/Chrome launcher with persistent login profile & loopback safety."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

_MAC_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
)
_LINUX_BINS = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
)


def find_chromium_binary() -> str | None:
    """Locate an installed Chrome/Chromium/Edge executable across macOS, Linux, and Windows."""
    env_override = os.environ.get("WEBFOSSIL_CHROME_PATH", "").strip()
    if env_override and Path(env_override).exists():
        return env_override

    if sys.platform == "darwin":
        for candidate in _MAC_CANDIDATES:
            if Path(candidate).is_file():
                return candidate

    for bin_name in _LINUX_BINS:
        found = shutil.which(bin_name)
        if found:
            return found

    if os.name == "nt":
        roots = [
            os.environ.get("PROGRAMFILES", ""),
            os.environ.get("PROGRAMFILES(X86)", ""),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_paths = (
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
        )
        for root in roots:
            if not root:
                continue
            for rel in rel_paths:
                cand = Path(root) / rel
                if cand.is_file():
                    return str(cand)

    return None


def default_profile_dir() -> Path:
    return Path.home() / ".webfossil" / "browser-profile"


def candidate_active_port_files() -> list[Path]:
    """Return standard OS locations where daily Chrome/Edge/Brave write `DevToolsActivePort`."""
    home = Path.home()
    paths: list[Path] = []
    env_file = os.environ.get("WEBFOSSIL_ACTIVE_PORT_FILE", "").strip()
    if env_file:
        paths.append(Path(env_file))

    if sys.platform == "darwin":
        app_sup = home / "Library" / "Application Support"
        for sub in (
            "Google/Chrome",
            "Google/Chrome Canary",
            "Microsoft Edge",
            "BraveSoftware/Brave-Browser",
            "Chromium",
        ):
            paths.append(app_sup / sub / "DevToolsActivePort")
    elif os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
        for sub in (
            r"Google\Chrome\User Data",
            r"Microsoft\Edge\User Data",
            r"BraveSoftware\Brave-Browser\User Data",
        ):
            paths.append(local / sub / "DevToolsActivePort")
    else:
        cfg = home / ".config"
        for sub in ("google-chrome", "chromium", "microsoft-edge", "BraveSoftware/Brave-Browser"):
            paths.append(cfg / sub / "DevToolsActivePort")

    # Also check WebFossil's own persistent profile directory
    paths.append(default_profile_dir() / "DevToolsActivePort")
    return paths


def discover_active_browser_ws(
    extra_port_files: list[Path] | None = None,
) -> dict[str, Any] | None:
    """Auto-discover user's already-open daily Chrome via `DevToolsActivePort` (zero re-login!).

    Uses the persistent local `CdpMultiplexBridge` so the user clicks Chrome's 'Allow' prompt
    at most ONCE per browser session instead of on every CLI invocation.
    """
    from webfossil.capture import MinimalCdpSocket
    from webfossil.cdp_bridge import (
        query_running_bridge,
        read_active_port_ws,
        start_persistent_bridge_daemon,
    )

    env_override = os.environ.get("WEBFOSSIL_ACTIVE_PORT_FILE", "").strip()
    if not extra_port_files and not env_override:
        running = query_running_bridge()
        if running and running.get("pages"):
            return running
        passive = read_active_port_ws()
        if passive is not None:
            dt_file, target_ws = passive
            print(
                "👉 首次连接日常 Chrome：请在浏览器弹窗中点击一次『允许 / Allow』"
                "（已启用本地长连接多路复用，后续所有调用不再重复弹窗）...",
                file=sys.stderr,
                flush=True,
            )
            started = start_persistent_bridge_daemon(upstream_ws=target_ws)
            started["source_file"] = str(dt_file)
            return started
        return None

    files = list(extra_port_files or []) + candidate_active_port_files()
    for dt_file in files:
        if not dt_file.is_file():
            continue
        try:
            lines = [
                ln.strip() for ln in dt_file.read_text(encoding="utf-8").splitlines() if ln.strip()
            ]
            if len(lines) < 2 or not lines[0].isdigit():
                continue
            port = int(lines[0])
            ws_path = lines[1] if lines[1].startswith("/") else f"/{lines[1]}"
            browser_ws = f"ws://127.0.0.1:{port}{ws_path}"
            with MinimalCdpSocket(browser_ws, timeout=1.5) as cdp:
                targets = cdp.call("Target.getTargets")
            pages = [
                {
                    "targetId": str(t["targetId"]),
                    "title": str(t.get("title", "")),
                    "url": str(t.get("url", "")),
                    "ws": f"ws://127.0.0.1:{port}/devtools/page/{t['targetId']}",
                }
                for t in targets.get("targetInfos", [])
                if isinstance(t, dict) and t.get("type") == "page" and t.get("targetId")
            ]
            if pages:
                return {
                    "reachable": True,
                    "mode": "main_browser_active_port",
                    "port": port,
                    "source_file": str(dt_file),
                    "browser_ws": browser_ws,
                    "pages": pages,
                }
        except Exception:
            continue
    return None


def build_browser_launch_cmd(
    binary: str,
    *,
    port: int = 9222,
    profile_dir: str | Path | None = None,
    start_url: str | None = None,
    headless: bool = False,
) -> list[str]:
    """Build a loopback-only (`127.0.0.1`) remote-debugging launch command."""
    prof = Path(profile_dir) if profile_dir else default_profile_dir()
    cmd = [
        binary,
        "--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={int(port)}",
        f"--user-data-dir={prof}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if headless:
        cmd.append("--headless=new")
    if start_url:
        cmd.append(start_url)
    return cmd


def probe_cdp_status(cdp_endpoint: str = "http://127.0.0.1:9222") -> dict[str, Any]:
    """Check whether a local Chrome CDP endpoint is reachable and list open page tabs."""
    base = cdp_endpoint.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/json/version", timeout=1.5) as resp:
            ver = json.loads(resp.read().decode("utf-8"))
        with urllib.request.urlopen(f"{base}/json/list", timeout=1.5) as resp:
            tabs = json.loads(resp.read().decode("utf-8"))
        pages = [
            {
                "title": t.get("title", ""),
                "url": t.get("url", ""),
                "ws": t.get("webSocketDebuggerUrl", ""),
            }
            for t in tabs
            if isinstance(t, dict) and t.get("type") == "page"
        ]
        return {
            "reachable": True,
            "endpoint": base,
            "browser": ver.get("Browser", "Chromium"),
            "ws_url": ver.get("webSocketDebuggerUrl", ""),
            "pages": pages,
        }
    except Exception as exc:
        return {
            "reachable": False,
            "endpoint": base,
            "error": str(exc),
            "pages": [],
        }


def launch_debug_browser(
    *,
    port: int = 9222,
    profile_dir: str | Path | None = None,
    start_url: str | None = None,
    headless: bool = False,
    wait_sec: float = 6.0,
) -> dict[str, Any]:
    """Ensure a loopback CDP browser session is running with a persistent login profile."""
    endpoint = f"http://127.0.0.1:{int(port)}"
    existing = probe_cdp_status(endpoint)
    if existing["reachable"]:
        existing["reused_existing"] = True
        return existing

    binary = find_chromium_binary()
    if not binary:
        raise RuntimeError(
            "Could not auto-detect Chrome/Chromium/Edge binary. "
            "Set WEBFOSSIL_CHROME_PATH to your browser executable."
        )

    prof = Path(profile_dir) if profile_dir else default_profile_dir()
    prof.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(prof, 0o700)

    cmd = build_browser_launch_cmd(
        binary,
        port=port,
        profile_dir=prof,
        start_url=start_url,
        headless=headless,
    )
    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=(os.name != "nt"),
    )

    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        status = probe_cdp_status(endpoint)
        if status["reachable"]:
            status["reused_existing"] = False
            status["profile_dir"] = str(prof)
            return status
        time.sleep(0.25)

    raise RuntimeError(
        f"Launched {binary} on port {port}, but CDP did not respond within {wait_sec}s"
    )


def stop_debug_browser(cdp_endpoint: str = "http://127.0.0.1:9222", wait_sec: float = 3.0) -> bool:
    """Gracefully close a running local debug browser via CDP `Browser.close` and wait for exit."""
    from webfossil.capture import MinimalCdpSocket

    st = probe_cdp_status(cdp_endpoint)
    if not st["reachable"] or not st.get("ws_url"):
        return False
    try:
        with MinimalCdpSocket(str(st["ws_url"]), timeout=3.0) as cdp:
            cdp.call("Browser.close")
    except Exception:
        pass

    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        if not probe_cdp_status(cdp_endpoint)["reachable"]:
            return True
        time.sleep(0.1)
    return not probe_cdp_status(cdp_endpoint)["reachable"]
