"""Gate tests: operator docs stay complete (every env var documented) and house style (no em dashes)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_env_var_the_service_reads_is_documented():
    import ast
    tree = ast.parse((ROOT / "semaje_tts" / "config.py").read_text())
    names = {n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", "") in ("_env", "_bool") and isinstance(n.args[0], ast.Constant)}
    readme = (ROOT / "README.md").read_text()
    assert names and not [n for n in names if f"`{n}`" not in readme]


def test_docs_have_no_em_dashes():
    for path in [ROOT / "README.md", ROOT / "contract.md", ROOT / "CHANGELOG.md", *(ROOT / "docs").glob("*.md")]:
        assert "—" not in path.read_text(), path.name
