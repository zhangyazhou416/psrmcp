"""MCP server wrapping pulsar astronomy software (dspsr, psrchive, tempo2, psrcat, PINT)."""

from __future__ import annotations

import tomllib
from importlib.metadata import PackageNotFoundError, version as _pkg_version
from pathlib import Path


def _detect_version() -> str:
    """Keep ``__version__`` in sync with ``pyproject.toml``.

    In a source checkout (including ``PYTHONPATH=src``) read the version
    directly from ``pyproject.toml``; in an installed wheel/package fall back
    to the installed distribution metadata.
    """
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    if pyproject.is_file():
        try:
            with pyproject.open("rb") as fh:
                data = tomllib.load(fh)
            value = data.get("project", {}).get("version")
            if isinstance(value, str) and value:
                return value
        except (OSError, tomllib.TOMLDecodeError):
            pass
    try:
        return _pkg_version("psrmcp")
    except PackageNotFoundError:
        return "0.0.0"


__version__ = _detect_version()

SERVER_NAME = "psrmcp"
