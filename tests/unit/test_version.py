"""Version metadata stays in sync with pyproject.toml."""

from __future__ import annotations

import tomllib
from pathlib import Path

import psrmcp


def test_version_matches_pyproject():
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    with pyproject.open("rb") as fh:
        expected = tomllib.load(fh)["project"]["version"]
    assert psrmcp.__version__ == expected
