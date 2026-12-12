"""Every package loads first in a fresh interpreter: an import cycle only shows in that order."""

import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "smart_basket.seed",
        "smart_basket.matching",
        "smart_basket.recommender.catalog",
        "smart_basket.agent.catalog_entry",
    ],
)
def test_the_module_imports_first(module: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
