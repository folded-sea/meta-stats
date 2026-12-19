"""Facebook Reel metric helpers shared by the CSV report and MCP."""

from __future__ import annotations

from meta_stats.fb_metrics import social_action


def test_social_action_absent_type_in_breakdown_is_zero() -> None:
    obj = {"COMMENT": 1}
    assert social_action(obj, "COMMENT") == 1.0
    assert social_action(obj, "SHARE") == 0.0


def test_social_action_without_breakdown_is_unknown() -> None:
    assert social_action(None, "SHARE") is None
    assert social_action(3, "SHARE") is None
    assert social_action({}, "SHARE") is None
    assert social_action({"OTHER": 2}, "SHARE") is None
