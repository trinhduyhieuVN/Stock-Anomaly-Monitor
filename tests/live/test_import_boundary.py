"""Tests enforcing architectural import boundaries for src/stock_monitor/live/.

System Context Rule B:
- No module in src/stock_monitor/live/ may import app, app_research, or app_upgrade.
- Only src/stock_monitor/live/adapters_research.py is authorized to import from
  src/stock_monitor/research/.
"""
import ast
from pathlib import Path


def _get_imports(py_path: Path) -> list[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.append(node.module)
    return imports


def test_live_modules_import_boundary():
    live_dir = Path(__file__).resolve().parent.parent.parent / "src/stock_monitor/live"
    assert live_dir.is_dir()

    forbidden_apps = {"app", "app_research", "app_upgrade"}

    for py_file in live_dir.rglob("*.py"):
        rel_name = py_file.name
        imports = _get_imports(py_file)

        # 1. No live module may ever import legacy app entrypoints
        for imp in imports:
            for forbidden in forbidden_apps:
                assert not (imp == forbidden or imp.startswith(f"{forbidden}.")), (
                    f"Forbidden import '{imp}' found in {py_file}"
                )

        # 2. Only adapters_research.py may import research
        if rel_name != "adapters_research.py":
            for imp in imports:
                assert "stock_monitor.research" not in imp and "research" not in imp.split("."), (
                    f"Unauthorized research import '{imp}' in {py_file}. "
                    f"Research modules may only be accessed via adapters_research.py"
                )
