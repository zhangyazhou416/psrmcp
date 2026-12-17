"""Fuzzy natural-language intent matching for vague user requests."""

from __future__ import annotations

import pytest

from psrmcp.intent import match_request


@pytest.mark.parametrize("text,goal,workflow", [
    ("消干扰", "rfi_clean", "quality_first_rfi"),
    ("消除一下RFI", "rfi_clean", "quality_first_rfi"),
    ("帮我把数据弄干净点", "rfi_clean", "quality_first_rfi"),
    ("把数据清洗一下", "rfi_clean", "quality_first_rfi"),
    ("clean the RFI please", "rfi_clean", "quality_first_rfi"),
    ("看看有没有干扰", "rfi_scan", "rfi_diagnose"),
    ("帮我折叠成轮廓", "fold", "fold_request"),
    ("做一下计时分析", "timing", "timing_flow"),
])
def test_match_request_vague_phrases(text, goal, workflow):
    m = match_request(text)
    assert m["matched_goal"] == goal
    assert m["workflow"] == workflow
    assert m["confidence"] > 0.5
    assert m["matched_keywords"]


def test_match_request_multi_subband_vague_requests():
    q1 = ("处理一下当前目录J0332+5434下的文件，合并所有频率子通道和时间，"
          "对于每个子带要在时间上进行压缩，只保留频率通道，然后需要消干扰，"
          "最后合成的最终成品，展示消干扰前后对比图")
    m1 = match_request(q1)
    assert m1["matched_goal"] == "rfi_clean"
    assert m1["workflow"] == "multi_subband_quality_first_rfi"
    assert m1["features"]["multi_subband"] and m1["features"]["time_accumulate"]
    assert m1["features"]["comparison"] and m1["features"]["rfi_clean"]
    assert not m1["ambiguous"]
    seq = " ".join(m1["sequence"]).lower()
    assert "rfi_scan" in seq and "rfi_clean" in seq
    assert "never tscrunch" in " ".join(m1["notes"]).lower()

    q2 = ("处理一下J0332+5434下的文件，合并所有频率子通道和时间，然后进行消干扰，"
          "最后合成的最终成品，需要在时间上累加，生成一个多通道的数据，"
          "还需要生成每个通道的合成数据，也要是消除干扰的，前后可以对比的")
    m2 = match_request(q2)
    assert m2["matched_goal"] == "rfi_clean"
    assert m2["workflow"] == "multi_subband_quality_first_rfi"
    assert m2["features"]["per_channel"] and m2["features"]["comparison"]
    assert any("Per-channel clarification" in n for n in m2["notes"])


def test_match_request_ambiguous_and_fuzzy_fallback():
    m = match_request("随便看看")
    assert m["matched_goal"] == "auto"
    assert m["ambiguous"] is True
    assert m["workflow"] == "clarify"

    m2 = match_request("处理一下数据")
    assert m2["matched_goal"] == "reduce"
    assert m2["workflow"] == "reduce_flow"
    assert "rfi_clean" not in " ".join(m2["recommended_tools"])
    assert m2["features"]["rfi_clean"] is False

    m3 = match_request("合并所有子带和时间，时间累加生成多通道成品")
    assert m3["matched_goal"] == "reduce"
    assert m3["workflow"] == "multi_subband_merge"
    assert m3["features"]["rfi_clean"] is False
    assert "rfi_clean" not in " ".join(m3["recommended_tools"])
    assert any("rfi_clean" in t for t in [m3["recommended_tools"]]) is False


@pytest.mark.parametrize("text,goal", [
    ("消一下干扰", "rfi_clean"),
    ("滤除干扰", "rfi_clean"),
    ("剔除干扰", "rfi_clean"),
    ("去掉坏通道", "rfi_clean"),
    ("clean up the RFI", "rfi_clean"),
    ("zap the bad channels", "rfi_clean"),
    ("把数据合起来", "reduce"),
    ("拼起来", "reduce"),
    ("只留频率", "reduce"),
    ("提取轮廓", "fold"),
    ("算一下旋转量度", "polarization"),
    ("看看轮廓稳不稳定", "stability"),
    ("看一下信噪比", "reduce"),
    ("检查数据质量", "reduce"),
])
def test_match_request_expanded_synonyms(text, goal):
    m = match_request(text)
    assert m["matched_goal"] == goal, (text, m["matched_goal"], m["scores"])
    assert m["workflow"] != "clarify"


def test_compound_request_is_not_ambiguous():
    m = match_request("消干扰之后做计时")
    assert m["matched_goal"] == "timing"
    assert m["features"]["rfi_clean"] is True
    assert m["ambiguous"] is False
    assert "rfi_clean" in m["secondary_goals"]
