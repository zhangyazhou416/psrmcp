"""Fuzzy natural-language intent matching for vague processing requests.

Maps colloquial / incomplete Chinese or English user requests (e.g.
"消干扰", "把数据弄干净点", "处理一下子带出成品，前后对比") onto canonical
psrmcp goals and the recommended tool sequence. Pure functions, read-only.

The matcher is intentionally forgiving: users rarely name tools exactly, so it
scores synonym keywords, Chinese/English phrasing and proximity patterns
(verb near "RFI"/"干扰") and extracts workflow features (multi-subband,
time accumulation, per-channel products, before/after comparison).
"""

from __future__ import annotations

import re
from typing import Any

# ---------------------------------------------------------------------------
# keyword tables (normalized: lowercase, whitespace removed)
# ---------------------------------------------------------------------------

_GOAL_KEYWORDS: dict[str, list[tuple[str, float]]] = {
    "rfi_clean": [
        ("消干扰", 4), ("消除干扰", 4), ("去除干扰", 4), ("去掉干扰", 4),
        ("去干扰", 3), ("消除射频干扰", 4), ("去除射频干扰", 4),
        ("清洗干扰", 4), ("清理干扰", 4), ("干扰消除", 4), ("干扰去除", 4),
        ("抑制干扰", 3), ("压制干扰", 3), ("减少干扰", 3), ("降低干扰", 3),
        ("消rfi", 3), ("去rfi", 3), ("消除rfi", 4), ("去除rfi", 4),
        ("去掉rfi", 4), ("清洗rfi", 4), ("清理rfi", 4), ("rfi消除", 4),
        ("rfi去除", 4), ("rfi清洗", 4),
        ("cleanrfi", 4), ("removerfi", 4), ("rfiremoval", 4), ("rficlean", 4),
        ("rficleaning", 4), ("eliminaterfi", 4), ("mitigaterfi", 4),
        ("suppressrfi", 4), ("getridofrfi", 4),
        ("弄干净", 3), ("干净点", 3), ("更干净", 3), ("干净一些", 3),
        ("洗干净", 2), ("净化", 2), ("数据清洗", 2), ("清洗数据", 2),
        ("清理数据", 2), ("清洗一下", 2), ("去噪", 2), ("denoise", 2),
    ],
    "rfi_scan": [
        ("扫描rfi", 3), ("查看rfi", 3), ("检查rfi", 3), ("分析rfi", 2),
        ("rfi统计", 3), ("rfi诊断", 3), ("检查干扰", 2), ("查看干扰", 2),
        ("分析干扰", 2), ("扫描干扰", 3), ("看看有没有干扰", 3),
        ("有没有干扰", 2), ("找出干扰", 3), ("找干扰", 2),
        ("scanrfi", 3), ("checkrfi", 3), ("inspectrfi", 3),
        ("diagnoserfi", 3), ("rfidiagnos", 2), ("rfistat", 3),
        ("rfioutlier", 2), ("看看干不干净", 2), ("干不干净", 2),
    ],
    "timing": [
        ("计时", 3), ("计时分析", 4), ("脉冲星计时", 4), ("toa", 3),
        ("toa提取", 4), ("提取toa", 4), (".tim", 2), ("tim文件", 2),
        ("残差", 2), ("timing", 3), ("timingfit", 3), ("计时拟合", 4),
        ("拟合", 2), ("ephemeris", 1), ("par文件", 2),
    ],
    "polarization": [
        ("偏振", 3), ("偏振校准", 4), ("极化", 2), ("法拉第", 3),
        ("rotationmeasure", 3), ("rm拟合", 3), ("rvm", 3), ("偏振角", 3),
        ("polarization", 3), ("polarimetry", 3), ("polarisation", 3),
    ],
    "single_pulse": [
        ("单脉冲", 3), ("单脉冲分析", 4), ("巨脉冲", 3), ("singlepulse", 3),
        ("giantpulse", 3), ("psrspa", 3),
    ],
    "stability": [
        ("稳定性", 3), ("轮廓稳定性", 4), ("主成分", 3), ("profilepca", 3),
        ("pca", 2), ("eigen", 2), ("stability", 3),
    ],
    "fold": [
        ("折叠", 3), ("折叠成", 3), ("转轮廓", 3), ("生成轮廓", 3),
        ("出轮廓", 3), ("轮廓", 1), ("消色散", 3), ("色散校正", 3),
        ("dedisperse", 3), ("fold", 2), ("dspsr", 3),
    ],
    "reduce": [
        ("处理一下", 1), ("处理", 1), ("合并", 2), ("合成", 2),
        ("合成数据", 3), ("最终成品", 3), ("成品", 2), ("最终", 1),
        ("时间累加", 2), ("多通道", 2), ("子带", 2), ("清理一下", 1),
        ("reduce", 2), ("process", 1), ("merge", 2), ("combine", 2),
        ("finalproduct", 3), ("finalarchive", 2), ("fullreduction", 2),
    ],
}

_RFI_TOKENS = ("rfi", "干扰", "射频干扰", "interference", "radiofrequency")
_RFI_CLEAN_PATTERNS = [
    re.compile(
        r"(消除|去除|去掉|清除|清洗|清理|压制|抑制|减少|降低|净化|处理|干掉|弄掉|消除掉|去)"
        r"[^，。,.!?;；]{0,8}(rfi|干扰|射频干扰|interference)"
    ),
    re.compile(
        r"(rfi|干扰|射频干扰|interference)"
        r"[^，。,.!?;；]{0,8}(消除|去除|去掉|清除|清洗|清理|压制|抑制|减少|降低|净化|干掉|弄掉)"
    ),
    re.compile(r"(clean|remove|eliminate|mitigate|suppress|reduce|getridof|denoise)"
               r"(?:the|that|this|some|all|any|of)?(rfi|interference)"),
    re.compile(r"(rfi|interference)(?:clean|removal|remove|mitigat|suppress|reduc)"),
]
_RFI_SCAN_WORDS = (
    "扫描", "查看", "检查", "检测", "统计", "分析", "看看", "有没有", "诊断",
    "排查", "干不干净", "scan", "check", "inspect", "diagnose", "stats",
    "analyze", "analyse", "lookat", "seeif",
)

_FEATURE_KEYWORDS: dict[str, list[str]] = {
    "multi_subband": [
        "子带", "子频带", "所有频率", "所有子带", "多个子带", "每个子带",
        "频率子通道", "频率通道", "多通道", "多通道数据", "每个通道",
        "各个通道", "逐通道", "subband", "sub-band", "frequencychannel",
        "frequencychannels", "multichannel", "multichanneldata",
        "allsubbands", "eachsubband", "allchannels", "perchannel",
        "eachchannel", "individualchannel",
    ],
    "time_accumulate": [
        "时间累加", "时间上累加", "在时间上累加", "时间上压缩", "时间压缩",
        "压缩时间", "只保留频率", "只保留频率通道", "时间平均", "时间上平均",
        "时间积分", "tscrunch", "timeaccumulate", "accumulateintime",
        "averageintime", "sumintime", "integrateintime",
    ],
    "per_channel": [
        "每个通道", "逐通道", "各个通道", "各通道", "单通道", "通道的合成",
        "每个通道的合成", "perchannel", "eachchannel", "individualchannel",
        "singlechannel",
    ],
    "comparison": [
        "对比图", "前后对比", "前后对比图", "前后", "对比", "比较",
        "beforeafter", "before/after", "comparison", "compare",
        "comparisonplot",
    ],
    "plot": [
        "轮廓图", "画轮廓", "画图", "展示", "显示", "plot", "figure",
    ],
}


def _norm(text: str) -> str:
    """Lowercase and remove whitespace so Chinese/English phrases match
    regardless of spacing; punctuation is kept for proximity boundaries."""
    s = (text or "").strip().lower().replace("　", " ")
    return re.sub(r"\s+", "", s)


def _score_goals(n: str) -> tuple[dict[str, float], dict[str, list[str]]]:
    scores: dict[str, float] = {}
    matched: dict[str, list[str]] = {}
    for goal, items in _GOAL_KEYWORDS.items():
        total = 0.0
        hits: list[str] = []
        for phrase, weight in items:
            np = _norm(phrase)
            if np and np in n:
                total += weight
                if phrase not in hits:
                    hits.append(phrase)
        scores[goal] = total
        matched[goal] = hits

    rfi_present = any(tok in n for tok in _RFI_TOKENS)
    if rfi_present:
        clean_hits: list[str] = []
        for rx in _RFI_CLEAN_PATTERNS:
            for m in rx.finditer(n):
                frag = m.group(0)
                if frag not in clean_hits:
                    clean_hits.append(frag)
        if clean_hits:
            scores["rfi_clean"] = scores.get("rfi_clean", 0.0) + max(2.0, 2.0 + len(clean_hits))
            matched.setdefault("rfi_clean", []).extend(clean_hits[:3])
        scan_word = any(w in n for w in _RFI_SCAN_WORDS)
        if scores.get("rfi_clean", 0.0) == 0.0:
            if scan_word:
                scores["rfi_scan"] = scores.get("rfi_scan", 0.0) + 2.0
                matched.setdefault("rfi_scan", []).append("RFI/干扰+扫描/检查")
            else:
                # bare mention of RFI/interference without an action verb:
                # default toward quality-first cleaning, but low confidence so
                # the planner can ask a clarifying question.
                scores["rfi_clean"] = 0.8
                matched.setdefault("rfi_clean", []).append("RFI/干扰")
    return scores, matched


def _features(n: str) -> tuple[dict[str, bool], list[str]]:
    feats: dict[str, bool] = {}
    hits: list[str] = []
    for feat, keys in _FEATURE_KEYWORDS.items():
        found: list[str] = []
        for key in keys:
            nk = _norm(key)
            if nk and nk in n and key not in found:
                found.append(key)
        feats[feat] = bool(found)
        for key in found:
            if key not in hits:
                hits.append(key)
    return feats, hits


def _workflow(goal: str, features: dict[str, bool]) -> dict[str, Any]:
    multi = bool(features.get("multi_subband") or features.get("time_accumulate")
                 or (features.get("per_channel") and goal in ("reduce", "rfi_clean")))
    rfi_policy_notes = [
        "Quality-first RFI: keep the time/sub-integration axis until cleaning is complete; "
        "never tscrunch before rfi_scan/rfi_clean.",
        "Sequence: rfi_scan (psrchive_median, threshold_sigma=3, scan_subints=true) -> "
        "rfi_clean (same archive, zero_channels from scan.suggested_mask.channels, "
        "threshold_sigma=3, weighting=inverse_variance) -> rfi_zap only for flagged bad "
        "subints, narrow-band/edge masks, or nsub=1 archives.",
    ]

    if goal in ("rfi_clean", "reduce") and multi:
        # RFI stages ONLY when the request actually asks for RFI removal
        # (or the goal is explicitly rfi_clean) — never for plain
        # merge/time-accumulate requests.
        wants_rfi = bool(features.get("rfi_clean") or features.get("rfi_scan")) \
            or goal == "rfi_clean"
        sequence = [
            "data_find/archive_inspect: enumerate subband directories and archive dimensions",
            "per subband: archive_merge time files with globs while KEEPING sub-integrations "
            "(parallel workflow_run foreach)",
        ]
        notes: list[str] = []
        if wants_rfi:
            sequence += [
                "per subband: rfi_scan (method=psrchive_median, threshold_sigma=3, scan_subints=true)",
                "optional per subband: rfi_zap only when scan reports bad_subints or narrow-band/"
                "edge masks (subints=[...] or mask.auto.method=tfzap)",
                "per subband: rfi_clean (same archive; zero_channels=${scan.suggested_mask.channels}; "
                "threshold_sigma=3; weighting=inverse_variance) -> nsub=1 cleaned subband archive",
                "archive_merge (append_frequency=true, const_phase=true) over cleaned subbands -> "
                "final nsub=1 multi-channel time-accumulated product",
                "before/after: uncleaned time-compressed baseline of the same shape; "
                "profile_measure(generate_plot=true) on both + rfi_scan(generate_plot=true) mask plot "
                "+ quality_check; compare S/N and width",
            ]
            notes += rfi_policy_notes
            workflow_name = "multi_subband_quality_first_rfi"
            tools = [
                "data_find", "archive_inspect", "archive_merge", "rfi_scan",
                "rfi_zap (optional)", "rfi_clean", "archive_merge",
                "profile_measure", "quality_check", "archive_split (if single channels)",
            ]
        else:
            sequence += [
                "per subband: archive_transform (tscrunch_to=1) -> nsub=1 per-subband archive "
                "(robust to unequal sub-int counts across subbands)",
                "archive_merge (append_frequency=true, const_phase=true) over the per-subband "
                "archives -> final nsub=1 multi-channel time-accumulated product",
                "quality_check on the final product",
            ]
            notes.append(
                "No RFI removal was requested: this plan merges and time-accumulates only, "
                "with no rfi_scan/rfi_clean steps. RFI stages are added only when the user "
                "asks for 消干扰/RFI removal (say so, or pass goal='rfi_clean'); cleaning "
                "must happen while the time axis is intact, before time accumulation."
            )
            workflow_name = "multi_subband_merge"
            tools = [
                "data_find", "archive_inspect", "archive_merge", "archive_transform",
                "quality_check", "archive_split (if single channels)",
            ]
        if features.get("per_channel"):
            sequence.append(
                "per-channel products: archive_split(per_channel=1) on the final product; "
                "confirm whether '每个通道' means the 26 subbands or all individual "
                "frequency channels before splitting"
            )
            notes.append(
                "Per-channel clarification: per-subband archives already exist from the "
                "merge step; single-channel products need archive_split per_channel=1 "
                "(many files) — confirm before running."
            )
        return {
            "name": workflow_name,
            "multi_subband": True,
            "recommended_tools": tools,
            "sequence": sequence,
            "notes": notes,
        }

    if goal == "rfi_clean":
        return {
            "name": "quality_first_rfi",
            "multi_subband": False,
            "recommended_tools": [
                "rfi_scan", "rfi_clean", "rfi_zap (optional)",
                "profile_measure (before/after)", "quality_check",
            ],
            "sequence": [
                "rfi_scan (method=psrchive_median, threshold_sigma=3, scan_subints=true; "
                "generate_plot=true when a mask plot helps)",
                "optional rfi_zap only for scan.statistics.subint_scan.bad_subints, narrow-band/"
                "edge masks, or nsub=1 archives",
                "rfi_clean on the SAME archive (zero_channels=scan.suggested_mask.channels, "
                "threshold_sigma=3, weighting=inverse_variance)",
                "validate before/after: profile_measure(generate_plot=true) S/N+width, "
                "rfi_scan mask plot, quality_check",
            ],
            "notes": rfi_policy_notes + [
                "Use psrmcp tools only; never replace this with ad-hoc shell/Python or "
                "channel-only zapping when multiple sub-integrations exist.",
            ],
        }
    if goal == "rfi_scan":
        return {
            "name": "rfi_diagnose",
            "multi_subband": False,
            "recommended_tools": ["rfi_scan", "rfi_clean (if cleaning requested)"],
            "sequence": [
                "rfi_scan (method=psrchive_median, threshold_sigma=3, scan_subints=true, "
                "generate_plot=true)",
                "report suggested_mask and bad_subints; if cleaning is desired run the "
                "quality-first pipeline rfi_scan -> rfi_clean",
            ],
            "notes": ["Read-only diagnosis; ask for confirmation before cleaning."],
        }
    if goal == "reduce":
        if features.get("rfi_clean") or features.get("rfi_scan"):
            return {
                "name": "quality_first_reduce",
                "multi_subband": False,
                "recommended_tools": [
                    "rfi_scan", "rfi_clean", "profile_standardize", "profile_measure",
                    "quality_check",
                ],
                "sequence": [
                    "fold raw input with dedisperse if needed",
                    "rfi_scan (time axis intact) -> rfi_clean (zero_channels from scan, "
                    "inverse_variance) -> optional rfi_zap for bad subints/edges",
                    "profile_standardize -> profile_measure -> quality_check; compare before/after",
                ],
                "notes": rfi_policy_notes,
            }
        return {
            "name": "reduce_flow",
            "multi_subband": False,
            "recommended_tools": ["profile_standardize", "profile_measure", "quality_check"],
            "sequence": [
                "fold raw input with dedisperse if needed",
                "profile_standardize -> profile_measure (S/N, width) -> quality_check",
            ],
            "notes": [
                "No RFI removal was requested: no rfi_scan/rfi_clean steps are planned. "
                "To include quality-first cleaning (rfi_scan -> rfi_clean, never tscrunch "
                "before cleaning) say 消干扰/clean RFI, or pass goal='rfi_clean'.",
            ],
        }
    if goal == "fold":
        return {
            "name": "fold_request",
            "multi_subband": False,
            "recommended_tools": ["dedisperse"],
            "sequence": [
                "dedisperse ONCE with input/ephemeris (or dm_override)/nchan/nbin "
                "(cuda='0' when GPU expected); check dimensions and warnings",
            ],
            "notes": ["Simple fold request: do not run planning/exploration chains."],
        }
    if goal == "timing":
        return {
            "name": "timing_flow",
            "multi_subband": False,
            "recommended_tools": ["ephemeris_export", "profile_standardize", "toa_extract",
                                  "timing_fit", "timing_diagnose"],
            "sequence": ["plan_processing(goal=timing) -> workflow_run in visible stages"],
            "notes": rfi_policy_notes,
        }
    if goal == "polarization":
        return {
            "name": "polarization_flow",
            "multi_subband": False,
            "recommended_tools": ["polarization_calibrate", "rotation_measure_fit", "rvm_fit"],
            "sequence": ["plan_processing(goal=polarization) -> workflow_run"],
            "notes": rfi_policy_notes,
        }
    if goal == "single_pulse":
        return {
            "name": "single_pulse_flow",
            "multi_subband": False,
            "recommended_tools": ["single_pulse_analyze"],
            "sequence": ["plan_processing(goal=single_pulse) -> workflow_run"],
            "notes": rfi_policy_notes,
        }
    if goal == "stability":
        return {
            "name": "stability_flow",
            "multi_subband": False,
            "recommended_tools": ["profile_standardize", "profile_pca"],
            "sequence": ["plan_processing(goal=stability) -> workflow_run"],
            "notes": rfi_policy_notes,
        }
    return {
        "name": "clarify",
        "multi_subband": multi,
        "recommended_tools": [],
        "sequence": [],
        "notes": [
            "Could not match the request confidently. Ask the user to clarify one of: "
            "RFI cleaning (rfi_scan -> rfi_clean), folding (dedisperse), full reduction, "
            "timing (TOAs/fit), polarization, single-pulse, stability, or multi-subband "
            "merge/time-accumulate/per-channel products. Alternatively pass goal explicitly.",
        ],
    }


def match_request(request: str) -> dict[str, Any]:
    """Match a vague natural-language request to a canonical psrmcp goal and
    recommended workflow. Returns a JSON-serializable dict for tool results."""
    n = _norm(request)
    scores, matched = _score_goals(n)
    features, feat_hits = _features(n)

    specialized = ["rfi_clean", "rfi_scan", "timing", "polarization",
                   "single_pulse", "stability", "fold"]
    other_spec = sorted(
        ((g, scores.get(g, 0.0)) for g in specialized
         if g not in ("rfi_clean", "rfi_scan") and scores.get(g, 0.0) > 0),
        key=lambda kv: (-kv[1], kv[0]),
    )
    best_other, best_other_score = (other_spec[0] if other_spec else ("", 0.0))

    if scores.get("rfi_clean", 0.0) >= 2.0:
        goal = "rfi_clean"
    elif scores.get("rfi_scan", 0.0) >= 2.0:
        goal = "rfi_scan"
    elif best_other_score >= 2.0:
        goal = best_other
    elif scores.get("reduce", 0.0) > 0.0 or any(features.values()):
        goal = "reduce"
    else:
        goal = "auto"

    # competing specialized scores (ignore the generic reduce fallback)
    rival_scores = [
        scores.get(g, 0.0) for g in specialized
        if g != goal and scores.get(g, 0.0) > 0
    ]
    second_score = max(rival_scores) if rival_scores else 0.0

    if goal == "auto":
        top_score = 0.0
        confidence = 0.0
        ambiguous = True
    elif goal == "reduce":
        top_score = scores.get("reduce", 0.0)
        confidence = round(min(0.85, 0.35 + 0.08 * top_score), 2)
        ambiguous = top_score < 1.5 and not any(features.values())
    else:
        top_score = scores.get(goal, 0.0)
        margin = top_score - second_score
        confidence = round(min(0.98, 0.35 + 0.08 * top_score + 0.05 * max(0.0, margin)), 2)
        ambiguous = top_score < 2.0 or (second_score >= top_score * 0.7 and margin < 1.0)

    matched_for = goal if goal != "auto" else (best_other or "reduce")
    keywords: list[str] = []
    for k in matched.get(matched_for, []):
        if k not in keywords:
            keywords.append(k)
    for k in feat_hits:
        if k not in keywords:
            keywords.append(k)

    features = dict(features)
    features["rfi_clean"] = scores.get("rfi_clean", 0.0) >= 2.0
    features["rfi_scan"] = scores.get("rfi_scan", 0.0) >= 2.0

    wf = _workflow(goal, features)
    alternatives = [
        {"goal": g, "score": round(float(sc), 2)}
        for g, sc in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        if sc > 0 and g != goal
    ]

    notes = list(wf["notes"])
    if ambiguous:
        notes.insert(
            0,
            "Low confidence / ambiguous wording: confirm with the user before running "
            "state-changing tools; present the matched intent and recommended workflow.",
        )
        if alternatives and goal != "auto":
            notes.insert(1, "Other possible goals: " + ", ".join(
                f"{a['goal']}({a['score']})" for a in alternatives[:3]))
    if goal == "auto" and not request.strip():
        notes.insert(0, "No request text provided; pass request=<user's original wording> "
                        "for fuzzy intent matching or set goal explicitly.")

    return {
        "query": request,
        "matched_goal": goal,
        "confidence": confidence,
        "ambiguous": bool(ambiguous),
        "matched_keywords": keywords,
        "features": features,
        "workflow": wf["name"],
        "multi_subband": bool(wf["multi_subband"]),
        "recommended_tools": wf["recommended_tools"],
        "sequence": wf["sequence"],
        "notes": notes,
        "scores": {g: round(float(sc), 2) for g, sc in scores.items() if sc > 0},
        "alternatives": alternatives,
    }


__all__ = ["match_request"]
