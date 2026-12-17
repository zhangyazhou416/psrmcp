"""Server-side checks for deterministic processing rules.

A rule that can be verified from the data is enforced here — as a warning on
the tool result — instead of being repeated in prose (server instructions,
prompts, docs). The model only has to read the result.

Rules:
  * time axis before cleaning: collapsing the sub-integrations of an archive
    that was not RFI-cleaned makes ``rfi_clean`` impossible afterwards
    (``W_TSCRUNCH_BEFORE_CLEAN`` when provenance shows no cleaning,
    ``W_TSCRUNCH_TIME_AXIS`` when the input is a plain file and its
    history is unknown)
  * channel-only zapping leaves the time-domain cleaning undone
    (``W_ZAP_CHANNEL_ONLY``)
"""

from __future__ import annotations

from .models.common import WarningInfo

CLEANING_TOOLS = frozenset({"rfi_clean"})
_MAX_DEPTH = 12


def producer_chain(ctx, resolved, max_depth: int = _MAX_DEPTH) -> list[str]:
    """Provenance tools behind an input, nearest first (the tool that produced
    it, then its parents' producers, ...). Empty for a plain file input."""
    chain: list[str] = []
    seen: set[str] = set()
    queue = [resolved.artifact_id] if getattr(resolved, "artifact_id", None) else []
    while queue and len(chain) < max_depth:
        artifact_id = queue.pop(0)
        if artifact_id in seen:
            continue
        seen.add(artifact_id)
        try:
            ref = ctx.store.get(artifact_id)
        except Exception:  # noqa: BLE001 - a broken lineage must not fail the tool
            break
        chain.append(ref.provenance.tool)
        queue.extend(p for p in (ref.parents or []) if p not in seen)
    return chain


def cleaning_state(ctx, resolved) -> tuple[bool | None, list[str]]:
    """(cleaned, chain): True/False when provenance answers, None for a file."""
    chain = producer_chain(ctx, resolved)
    if not chain:
        return None, []
    return any(tool in CLEANING_TOOLS for tool in chain), chain


def tscrunch_warnings(ctx, resolved, *, tscrunch_to: int | None, nsubint: int | None,
                      input_name: str) -> list[WarningInfo]:
    """Warnings for a time compression that collapses the sub-integration axis."""
    if tscrunch_to != 1 or not nsubint or nsubint <= 1:
        return []
    cleaned, chain = cleaning_state(ctx, resolved)
    if cleaned:
        return []
    hint = (f"run rfi_scan -> rfi_clean on {input_name} first if it should be cleaned "
            "(rfi_clean also averages to one sub-integration)")
    if cleaned is False:
        return [WarningInfo(
            code="W_TSCRUNCH_BEFORE_CLEAN",
            message=f"time-compressing {nsubint} sub-integrations of an archive that was not "
                    f"RFI-cleaned (produced by {' <- '.join(chain[:4])}); the time axis is "
                    "gone afterwards, so rfi_clean can no longer be applied",
            severity="warning",
            details={"hint": hint, "producers": chain[:8], "nsubint": nsubint},
        )]
    return [WarningInfo(
        code="W_TSCRUNCH_TIME_AXIS",
        message=f"time axis collapsed ({nsubint} sub-integrations -> 1): "
                "rfi_clean can no longer be applied to the result",
        severity="info",
        details={"hint": hint, "nsubint": nsubint},
    )]


def zap_warnings(*, nsubint: int | None, channel_only: bool) -> list[WarningInfo]:
    """Note that a channel-only mask leaves time-domain cleaning undone."""
    if not channel_only or not nsubint or nsubint <= 1:
        return []
    return [WarningInfo(
        code="W_ZAP_CHANNEL_ONLY",
        message=f"only channel weights were changed; the archive keeps {nsubint} "
                "sub-integrations, so time-domain RFI is still untreated",
        severity="info",
        details={"hint": "follow with rfi_clean on the same archive "
                         "(it also averages to one sub-integration)"},
    )]
