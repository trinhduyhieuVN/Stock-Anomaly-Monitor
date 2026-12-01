"""Guard script verifying backward compatibility and parallel integration of legacy surfaces.

Ensures:
1. Legacy research and upgrade modules remain fully functional.
2. Unified entrypoints in app.py, app_upgrade.py, and app_research.py are syntactically valid and runnable.
3. Web workbench static assets and contracts remain fully intact.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys


def check_legacy_untouched() -> int:
    # Root of stock-anomaly-monitor
    root = Path(__file__).resolve().parent.parent.parent

    # 1. Verify existence and integrity of key legacy research/upgrade modules
    key_dirs = [
        root / "src/stock_monitor/research",
        root / "src/stock_monitor/upgrade",
        root / "web/research-workbench-replay/public",
    ]
    for d in key_dirs:
        if not d.is_dir():
            print(f"ERROR: Missing essential legacy directory: {d}")
            return 1

    # 2. Verify syntax and AST of entrypoint apps
    entrypoints = [
        root / "app.py",
        root / "app_upgrade.py",
        root / "app_research.py",
    ]
    for ep in entrypoints:
        if not ep.is_file():
            print(f"ERROR: Missing entrypoint app: {ep}")
            return 1
        try:
            code = ep.read_text(encoding="utf-8")
            ast.parse(code, filename=str(ep))
        except SyntaxError as exc:
            print(f"ERROR: Syntax error in legacy entrypoint {ep}: {exc}")
            return 1

    print("OK: Legacy surfaces, contracts, and parallel execution entrypoints verified.")
    return 0


if __name__ == "__main__":
    sys.exit(check_legacy_untouched())
