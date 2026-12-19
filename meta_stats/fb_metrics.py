"""Facebook Reel metric helpers shared by the CSV report and the MCP server."""

from __future__ import annotations

from itertools import pairwise
from typing import Any

# Meta's post_video_retention_graph splits a Reel into 40 equal intervals: key k is the
# share of plays still watching at k/40 of the Reel's length (key 0 = start, key 40 =
# end). Meta returns only the keys up to where viewers dropped off, so a short-watched
# Reel has far fewer than 41 points. Checked against Business Suite's retention chart:
# its time labels match k * length / 40 (v11b, 10.2 s: point 10 at 0:03 reads 20%;
# Pinload, 12 s: point 10 at 0:03 reads 50.8%).
RETENTION_INTERVALS = 40


def _retention_points(graph: Any) -> list[tuple[int, float]]:
    points: list[tuple[int, float]] = []
    if isinstance(graph, dict):
        for k, v in graph.items():
            try:
                points.append((int(k), float(v)))
            except (ValueError, TypeError):
                continue
    elif isinstance(graph, list):
        points = [(i, float(v)) for i, v in enumerate(graph) if isinstance(v, (int, float))]
    points.sort()
    return points


def analyze_retention_graph(
    graph: Any, length_sec: float | None
) -> tuple[float | None, float | None]:
    """Retention at 3 seconds and the time (sec) of the steepest drop.

    Both need the Reel's length to place the curve's points in time. Retention at 3 s
    is read off the curve, interpolating between the two points around 3 s; it is blank
    when the curve Meta returned stops before 3 s.
    """
    points = _retention_points(graph)
    if len(points) < 2 or not length_sec or length_sec <= 0:
        return None, None
    step_sec = length_sec / RETENTION_INTERVALS

    retention_3s: float | None = None
    target = 3.0 / step_sec
    for (k0, v0), (k1, v1) in pairwise(points):
        if k0 <= target <= k1:
            retention_3s = v0 if k1 == k0 else v0 + (v1 - v0) * (target - k0) / (k1 - k0)
            break

    max_drop = 0.0
    drop_key: int | None = None
    for (_, v0), (k1, v1) in pairwise(points):
        if v0 - v1 > max_drop:
            max_drop = v0 - v1
            drop_key = k1
    biggest_drop_sec = round(drop_key * step_sec, 1) if drop_key is not None else None
    return retention_3s, biggest_drop_sec


def retention_end(graph: Any) -> float | None:
    """Share of plays still watching at the end of the Reel (key 40), if Meta returned it."""
    for key, value in _retention_points(graph):
        if key == RETENTION_INTERVALS:
            return value
    return None


SOCIAL_ACTION_TYPES = ("COMMENT", "SHARE")


def social_action(obj: Any, key: str) -> float | None:
    """One action type (COMMENT or SHARE) from FB post_video_social_actions.

    When Meta breaks the value down by type, a type it leaves out had no actions, so it
    counts as 0. When there is no breakdown (a plain number or nothing), it is unknown.
    """
    if not isinstance(obj, dict):
        return None
    counts = {str(k).upper(): v for k, v in obj.items()}
    if not any(t in counts for t in SOCIAL_ACTION_TYPES):
        return None
    value = counts.get(key, 0)
    return float(value) if isinstance(value, (int, float)) else None
