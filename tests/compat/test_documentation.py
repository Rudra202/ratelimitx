"""The code in the README and ``examples/`` actually runs.

Redis snippets only build a backend (connections open on first use), so no
server is needed.
"""

import importlib.util
import re
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
BLOCKS = re.findall(
    r"^```python\n(.*?)^```$",
    (ROOT / "README.md").read_text(encoding="utf-8"),
    re.MULTILINE | re.DOTALL,
)


@pytest.mark.parametrize("source", BLOCKS, ids=range(len(BLOCKS)))
def test_readme_block_runs(source):
    if "ratelimitx.backends.redis" in source:
        pytest.importorskip("ratelimitx.backends.redis")
    exec(compile(source, "README.md", "exec"), {"__name__": "__main__"})


@pytest.mark.parametrize(
    "path", sorted((ROOT / "examples").glob("*.py")), ids=lambda p: p.name
)
def test_example_runs(path):
    if path.name == "redis_example.py":
        pytest.importorskip("ratelimitx.backends.redis")
    assert importlib.util.find_spec("ratelimitx")
    runpy.run_path(str(path), run_name="__main__")


def test_readme_warns_about_the_pypi_name():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "not published on PyPI" in text


def test_relative_links_resolve():
    for document in [ROOT / "README.md", *(ROOT / "docs").glob("*.md")]:
        for target in re.findall(r"\]\(([^)#]+)", document.read_text("utf-8")):
            if "://" not in target:
                assert (document.parent / target).exists(), f"{document}: {target}"
