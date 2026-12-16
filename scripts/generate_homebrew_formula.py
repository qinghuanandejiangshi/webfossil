#!/usr/bin/env python3
"""Generate a clean zero-resource Homebrew Formula for WebFossil."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path


def render_formula(*, url: str, sha256: str) -> str:
    return f'''class Webfossil < Formula
  include Language::Python::Virtualenv

  desc "Compile web explorations into deterministic $0-token skills with drift self-healing"
  homepage "https://github.com/qinghuanandejiangshi/webfossil"
  url "{url}"
  sha256 "{sha256}"
  license "MIT"

  depends_on "python@3.12"

  def install
    virtualenv_install_with_resources
  end

  test do
    system bin/"webfossil", "demo"
  end
end
'''


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Homebrew Formula for WebFossil.")
    parser.add_argument("--sdist", required=True, help="Path to built webfossil-*.tar.gz sdist")
    parser.add_argument("--url", required=True, help="Public download URL for the sdist tarball")
    parser.add_argument(
        "-o", "--output", help="Optional output .rb file path (prints to stdout if omitted)"
    )
    args = parser.parse_args()

    sdist_path = Path(args.sdist)
    digest = hashlib.sha256(sdist_path.read_bytes()).hexdigest()
    formula_text = render_formula(url=args.url, sha256=digest)

    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(formula_text, encoding="utf-8")
        print(f"Wrote Homebrew Formula -> {out} (sha256={digest})")
    else:
        print(formula_text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
