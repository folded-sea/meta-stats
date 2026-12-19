"""Facebook Reel metric helpers shared by the CSV report and MCP."""

from __future__ import annotations

from meta_stats.fb_metrics import analyze_retention_graph, retention_end, social_action


def test_social_action_absent_type_in_breakdown_is_zero() -> None:
    obj = {"COMMENT": 1}
    assert social_action(obj, "COMMENT") == 1.0
    assert social_action(obj, "SHARE") == 0.0


def test_social_action_without_breakdown_is_unknown() -> None:
    assert social_action(None, "SHARE") is None
    assert social_action(3, "SHARE") is None
    assert social_action({}, "SHARE") is None
    assert social_action({"OTHER": 2}, "SHARE") is None


# Real post_video_retention_graph values stored on 2026-12-19, checked against Business
# Suite's retention chart for the same Reels (hover at 0:03).
V11B_LENGTH = 10.2  # Reel 1525180572834390
V11B_GRAPH = {
    "0": 1, "1": 1, "2": 1, "3": 1, "4": 0.8, "5": 0.5, "6": 0.5,
    "7": 0.3, "8": 0.2, "9": 0.2, "10": 0.2, "11": 0.2, "12": 0.2,
}
PINLOAD_LENGTH = 12.0  # Reel 1411013067667630
PINLOAD_GRAPH = {
    "0": 1, "1": 1, "2": 1, "3": 1, "4": 0.9841, "5": 0.8095, "6": 0.7302,
    "7": 0.6349, "8": 0.5873, "9": 0.5714, "10": 0.5079, "11": 0.4444,
    "12": 0.3016, "13": 0.2698, "14": 0.2381, "15": 0.2222, "16": 0.1746,
}


def test_retention_3s_matches_business_suite() -> None:
    r3, _ = analyze_retention_graph(V11B_GRAPH, V11B_LENGTH)
    assert r3 is not None and round(r3, 4) == 0.2  # Business Suite at 0:03: 20%
    r3, _ = analyze_retention_graph(PINLOAD_GRAPH, PINLOAD_LENGTH)
    assert r3 is not None and round(r3, 4) == 0.5079  # Business Suite at 0:03: 50.8%


def test_retention_end_blank_when_curve_stops_early() -> None:
    # Meta returned 13 and 17 of the 41 points, so the end of the Reel is not in the data.
    assert retention_end(V11B_GRAPH) is None
    assert retention_end(PINLOAD_GRAPH) is None
    assert retention_end({"0": 1, "20": 0.5, "40": 0.3}) == 0.3


def test_retention_3s_blank_when_curve_stops_before_3s() -> None:
    # 30 s Reel: one interval is 0.75 s, so 3 s is key 4; the curve stops at key 3.
    r3, _ = analyze_retention_graph({"0": 1, "1": 0.9, "2": 0.6, "3": 0.4}, 30.0)
    assert r3 is None
    assert analyze_retention_graph(V11B_GRAPH, None) == (None, None)


def test_biggest_drop_time() -> None:
    # v11b: steepest fall 0.8 -> 0.5 ends at key 5 = 5 * 10.2 / 40 = 1.275 s
    assert analyze_retention_graph(V11B_GRAPH, V11B_LENGTH)[1] == 1.3
    # Business Suite: "most viewers left at 0:01"
    # Pinload: steepest fall 0.9841 -> 0.8095 ends at key 5 = 1.5 s
    assert analyze_retention_graph(PINLOAD_GRAPH, PINLOAD_LENGTH)[1] == 1.5
    # Business Suite: "most viewers left at 0:02"
