"""Backend probing and binary resolution (adapters layer, DESIGN.md §3)."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..config import Config
from ..errors import PsrmcpError, env_missing
from ..execution.runner import ProcessRunner
from ..models.common import BackendInfo

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackendSpec:
    """How to locate and version-check one backend."""

    name: str
    # Ordered candidate binaries: (path-or-name, version_args, version_regex)
    probes: tuple[tuple[str, tuple[str, ...], str], ...] = ()
    capabilities: tuple[str, ...] = ()
    python: bool = False  # python-package backend (PINT), probed via interpreter import


DSPSR_SPEC = BackendSpec(
    name="dspsr",
    probes=(("dspsr", ("--version",), r"([0-9]+\.[0-9]+[.\-][^\s]*|DSPSR v?[0-9][^\s]*)"),),
    capabilities=("dedisperse",),
)

PSRCHIVE_SPEC = BackendSpec(
    name="psrchive",
    probes=(
        # Verified: psrstat/psradd/psrconv --version print "PSRCHIVE <date> <commit>";
        # psrchive_config only dumps config with no version; vap/pat reject --version.
        ("psrstat", ("--version",), r"(PSRCHIVE\s+\S+\s+\S+|[0-9]+\.[^\s]+)"),
        ("psrchive-config", ("--version",), r"([0-9]+\.[^\s]+)"),
    ),
    capabilities=("inspect", "convert", "merge", "zap", "profile", "toa"),
)

TEMPO2_SPEC = BackendSpec(
    name="tempo2",
    probes=(("tempo2", ("-v",), r"(tempo2[^\s]*|[0-9]{4}[^\s]*)"),),
    capabilities=("timing_fit", "timing_diagnose"),
)

PSRCAT_SPEC = BackendSpec(
    name="psrcat",
    probes=(("psrcat", ("-v",), r"([0-9]{4}[^\s]*|[0-9]+\.[^\s]+)"),),
    capabilities=("catalog_search", "catalog_get", "ephemeris_export"),
)

PRESTO_SPEC = BackendSpec(
    name="presto",
    # PRESTO binaries have no --version flag; accelsearch's usage text ends
    # with "version: <date>" and exits non-zero after printing it.
    probes=(("accelsearch", (), r"version:\s*(\S+)"),),
    capabilities=("search_mode",),
)

PINT_SPEC = BackendSpec(name="pint", python=True, capabilities=("timing_fit", "timing_diagnose", "ephemeris_export"))

ALL_SPECS: dict[str, BackendSpec] = {
    s.name: s for s in (PRESTO_SPEC, DSPSR_SPEC, PSRCHIVE_SPEC, TEMPO2_SPEC, PSRCAT_SPEC, PINT_SPEC)
}

PRESTO_TOOLS: tuple[str, ...] = (
    "rfifind", "prepdata", "prepsubband", "accelsearch", "prepfold",
    "single_pulse_search.py",
)


class BackendManager:
    """Resolves binaries from config paths or PATH, probes versions, caches results."""

    def __init__(self, cfg: Config, runner: ProcessRunner, *, python_exe: str | None = None) -> None:
        self._cfg = cfg
        self._runner = runner
        self._python_exe = python_exe or "python3"
        self._cache: dict[str, BackendInfo] = {}
        self._presto_python_cache: str | None = None
        self._cuda_devices: list[str] | None = None

    def configured_path(self, name: str) -> str | None:
        b = self._cfg.backends
        return {
            "dspsr": b.dspsr,
            "psrchive": b.psrchive_bin,
            "tempo2": b.tempo2,
            "psrcat": b.psrcat,
            "presto": b.presto_bin,
        }.get(name)

    def resolve_presto_tool(self, tool: str) -> str | None:
        """Resolve a PRESTO suite binary/script (prepfold, accelsearch, ...)."""
        base = self._cfg.backends.presto_bin
        if base:
            p = Path(base).expanduser()
            if p.is_file() and p.name == tool:
                return str(p)
            directory = p if p.is_dir() else p.parent
            candidate = directory / tool
            if candidate.is_file():
                return str(candidate)
        return shutil.which(tool)

    async def presto_python(self) -> str:
        """Resolve a Python interpreter that can import the ``presto`` package
        (single_pulse_search.py needs it). Raises E_ENV_MISSING when none works."""
        if self._presto_python_cache:
            return self._presto_python_cache
        candidates: list[str] = []
        for cand in (
            self._cfg.backends.presto_python,
            os.environ.get("PULSAR_PYTHON"),
            self._python_exe,
            shutil.which("python3"),
            shutil.which("python"),
        ):
            if cand:
                s = str(cand)
                if s not in candidates:
                    candidates.append(s)
        for py in candidates:
            if "/" in py and not Path(py).exists():
                continue
            try:
                result = await self._runner.run(
                    [py, "-c", "import presto"], timeout_s=30.0)
            except PsrmcpError:
                continue
            if result.exit_code == 0:
                self._presto_python_cache = py
                return py
        raise env_missing(
            "presto",
            "no Python interpreter that can import the presto package was found",
        )

    def resolve(self, binary: str) -> str | None:
        """Resolve a binary name to an executable path, or None."""
        if "/" in binary:
            return binary if Path(binary).exists() else None
        if binary in PRESTO_TOOLS:
            return self.resolve_presto_tool(binary)
        configured = self.configured_path(binary)
        if configured:
            if Path(configured).is_file():
                return str(configured)
            found = shutil.which(configured)
            if found:
                return found
        return shutil.which(binary)

    async def cuda_devices(self) -> list[str]:
        """CUDA devices usable by the installed dspsr, probed once.

        Requires BOTH: the dspsr usage text lists -cuda (compiled with CUDA
        support) and an NVIDIA driver is present (nvidia-smi -L). Returns an
        empty list when either check fails, so callers fall back to CPU."""
        if self._cuda_devices is not None:
            return self._cuda_devices
        devices: list[str] = []
        binary = self.resolve("dspsr")
        if binary:
            try:
                help_run = await self._runner.run([binary, "-h"], timeout_s=20.0)
                if "-cuda" in (help_run.stdout_text + help_run.stderr_text):
                    gpu = await self._runner.run(["nvidia-smi", "-L"], timeout_s=15.0)
                    if gpu.exit_code == 0:
                        for line in gpu.stdout_text.splitlines():
                            m = re.match(r"GPU\s+(\d+)\s*:", line.strip())
                            if m:
                                devices.append(m.group(1))
            except PsrmcpError:
                pass
        self._cuda_devices = devices
        return devices

    def resolve_psrchive_tool(self, tool: str) -> str | None:
        """Resolve a psrchive suite binary (vap, psrstat, ...)."""
        base = self._cfg.backends.psrchive_bin
        if base:
            candidate = Path(base) / tool
            if candidate.is_file():
                return str(candidate)
        return shutil.which(tool)

    async def probe_all(self, *, refresh: bool = False) -> dict[str, BackendInfo]:
        if refresh:
            self._cache.clear()
        missing = [name for name in ALL_SPECS if name not in self._cache]
        if missing:
            # Probe concurrently: the slowest probe (PINT) no longer pays for
            # every other backend's startup time.
            results = await asyncio.gather(
                *(self._probe(ALL_SPECS[name]) for name in missing)
            )
            for name, info in zip(missing, results):
                self._cache[name] = info
        return dict(self._cache)

    async def get(self, name: str, *, refresh: bool = False) -> BackendInfo:
        if refresh or name not in self._cache:
            self._cache[name] = await self._probe(ALL_SPECS[name])
        return self._cache[name]

    def cached(self, name: str) -> BackendInfo | None:
        return self._cache.get(name)

    async def require(self, name: str) -> BackendInfo:
        info = await self.get(name)
        if not info.available:
            reason = info.reason or "unavailable"
            raise env_missing(name, reason)
        return info

    async def _probe(self, spec: BackendSpec) -> BackendInfo:
        if spec.python:
            return await self._probe_python(spec)
        if spec.name == "presto" and not self._cfg.backends.presto_enabled:
            return BackendInfo(available=False, reason="presto_enabled=false in config",
                               capabilities=list(spec.capabilities))
        for binary, args, regex in spec.probes:
            if spec.name == "psrchive":
                path = self.resolve_psrchive_tool(binary)
            elif spec.name == "presto":
                path = self.resolve_presto_tool(binary)
            else:
                path = self.resolve(binary)
            if path is None:
                continue
            info = await self._probe_binary(spec, path, list(args), regex)
            if info.available:
                return info
        reasons = {
            "dspsr": "dspsr not found on PATH or in the configured path",
            "psrchive": "psrchive toolchain not found (psrstat/psrchive-config)",
            "tempo2": "tempo2 not found, or tempo2 not enabled",
            "psrcat": "psrcat binary not found",
            "presto": "PRESTO tools not found (prepfold/accelsearch/rfifind); "
                      "set [backends].presto_bin to the PRESTO bin directory or add it to PATH",
        }
        unavailable_reason = reasons.get(spec.name, f"{spec.name} not found")
        if spec.name == "tempo2" and not self._cfg.backends.tempo2_enabled:
            unavailable_reason = "tempo2_enabled=false in config"
        return BackendInfo(available=False, reason=unavailable_reason, capabilities=list(spec.capabilities))

    async def _probe_binary(self, spec: BackendSpec, path: str, args: list[str], regex: str) -> BackendInfo:
        try:
            result = await self._runner.run([path, *args], timeout_s=20.0)
        except PsrmcpError as exc:
            return BackendInfo(available=False, path=path, reason=str(exc.message))
        text = (result.stdout_text + result.stderr_text).strip()
        if result.exit_code != 0 and not text:
            return BackendInfo(
                available=False, path=path, reason=f"version probe exited with code {result.exit_code}"
            )
        m = re.search(regex, text)
        version = m.group(1) if m else text.splitlines()[0][:80] if text else None
        return BackendInfo(available=True, path=path, version=version, capabilities=list(spec.capabilities))

    async def _probe_python(self, spec: BackendSpec) -> BackendInfo:
        if spec.name == "pint" and not self._cfg.backends.pint_enabled:
            return BackendInfo(available=False, reason="pint_enabled=false in config")
        # Check distribution metadata first: importing PINT pulls in astropy
        # and friends (~1.8 s), while metadata lookup takes ~0.3 s. Fall back
        # to a real import (and its error message) when metadata is absent.
        dist_names = {
            "pint": ("pint-pulsar", "pint"),
        }.get(spec.name, (spec.name,))
        probe_code = (
            "import importlib.metadata as m\n"
            f"names = {dist_names!r}\n"
            "for n in names:\n"
            "    try:\n"
            "        print(m.version(n)); raise SystemExit(0)\n"
            "    except m.PackageNotFoundError:\n"
            "        pass\n"
            "import importlib\n"
            f"mod = importlib.import_module({spec.name!r})\n"
            "print(getattr(mod, '__version__', '?'))\n"
        )
        try:
            result = await self._runner.run(
                [self._python_exe, "-c", probe_code],
                timeout_s=60.0,
            )
        except PsrmcpError as exc:
            return BackendInfo(available=False, reason=exc.message)
        version = result.stdout_text.strip() or None
        if result.exit_code != 0 or version is None:
            return BackendInfo(
                available=False,
                reason=f"python package {spec.name} failed to import: {result.stderr_tail(400)}",
            )
        return BackendInfo(available=True, version=version, capabilities=list(spec.capabilities))
