"""The package's public surface stays importable and consistent."""
import re
from pathlib import Path

import memorylib


def test_all_exports_resolve():
    for name in memorylib.__all__:
        assert hasattr(memorylib, name), name


def test_version_matches_pyproject():
    text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
    declared = re.search(r'^version = "([^"]+)"', text, re.M).group(1)
    assert memorylib.__version__ == declared
