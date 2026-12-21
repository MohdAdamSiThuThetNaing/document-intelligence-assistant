"""Every third-party package imported by the app must be listed in requirements.txt.

A package installed on a developer's machine but missing from requirements.txt works in tests
and fails on a fresh install, so this is checked statically.
"""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Import name -> package name on PyPI, where they differ.
PACKAGE = {"docx": "python-docx", "PIL": "pillow", "jwt": "pyjwt", "google": "google-genai",
           "psycopg_pool": "psycopg-pool", "pydantic_settings": "pydantic-settings", "multipart": "python-multipart"}


def imported_modules() -> set[str]:
    names = set()
    for path in (ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names.add(node.module.split(".")[0])
    return {n for n in names if n not in sys.stdlib_module_names and n not in {"app", "__future__"}}


def test_imports_are_in_requirements():
    listed = {re.split(r"[=<>\[ ]", line, maxsplit=1)[0].lower()
              for line in (ROOT / "requirements.txt").read_text().splitlines() if line and not line.startswith("#")}
    missing = sorted(m for m in imported_modules() if PACKAGE.get(m, m).lower() not in listed)
    assert not missing, f"Add to requirements.txt: {missing}"
