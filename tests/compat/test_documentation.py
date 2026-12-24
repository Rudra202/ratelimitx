"""The code in the README and ``examples/`` actually runs.

Without a server, snippets that call Redis are skipped. With
``RATELIMITX_REDIS_URL`` set they are pointed at it instead.
"""

import importlib.util
import os
import re
import runpy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ratelimitx import BackendError

ROOT = Path(__file__).parents[2]
DOCUMENTS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
BLOCKS = [
    pytest.param(source, id=f"{document.name}-{index}")
    for document in DOCUMENTS
    for index, source in enumerate(
        re.findall(
            r"^```python\n(.*?)^```$",
            document.read_text(encoding="utf-8"),
            re.MULTILINE | re.DOTALL,
        )
    )
]
REDIS_URL = os.environ.get("RATELIMITX_REDIS_URL")


@pytest.mark.parametrize("source", BLOCKS)
def test_documented_code_runs(source):
    if "ratelimitx.backends.redis" in source:
        pytest.importorskip("ratelimitx.backends.redis")
        if REDIS_URL:  # point the snippet at the server we were given
            source = re.sub(r"redis://127\.0\.0\.1:6379/\d", REDIS_URL, source)
    namespace = {"__name__": "__main__"}
    try:
        exec(compile(source, "documentation", "exec"), namespace)
    except BackendError:
        if REDIS_URL:
            raise
        pytest.skip("this snippet calls Redis; set RATELIMITX_REDIS_URL")
    if "app" in namespace:  # defining an app proves little; send it a request
        with TestClient(namespace["app"]) as client:
            assert client.get("/", headers={"X-API-Key": "demo-key-1"}).status_code in (
                200,
                404,  # snippets that define no routes
            )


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
