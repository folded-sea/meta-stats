"""Facebook Reel metric helpers shared by the CSV report and the MCP server."""

from __future__ import annotations

from typing import Any


def analyze_retention_graph(
    graph: Any, length_sec: float | None
) -> tuple[float | None, float | None]:
    """Compute approximate retention at 3s and timestamp (sec) of largest drop."""
    if not graph:
        return None, None

    points: list[tuple[int, float]] = []
    if isinstance(graph, dict):
        for k, v in graph.items():
            try:
                idx = int(k)
                val = float(v)
                points.append((idx, val))
            except (ValueError, TypeError):
                continue
        points.sort(key=lambda item: item[0])
    elif isinstance(graph, list):
        for idx, v in enumerate(graph):
            if isinstance(v, (int, float)):
                points.append((idx, float(v)))

    if len(points) < 2:
        return None, None

    values = [p[1] for p in points]
    num_intervals = max(1, len(values) - 1)
    step_sec = (length_sec / num_intervals) if (length_sec and length_sec > 0) else 1.0

    # Retention around 3 seconds
    idx_3s = min(len(values) - 1, max(0, round(3.0 / step_sec)))
    retention_3s = values[idx_3s]

    # Steepest drop between consecutive buckets
    max_drop = -1.0
    drop_idx = 1
    for i in range(1, len(values)):
        drop = values[i - 1] - values[i]
        if drop > max_drop:
            max_drop = drop
            drop_idx = i

    biggest_drop_sec = round(drop_idx * step_sec, 1) if max_drop > 0 else None
    return retention_3s, biggest_drop_sec



def retention_end(graph: Any) -> float | None:
    """Last point of Meta's retention curve: the share of plays still watching at the end."""
    points: list[tuple[int, float]] = []
    if isinstance(graph, dict):
        for k, v in graph.items():
            try:
                points.append((int(k), float(v)))
            except (ValueError, TypeError):
                continue
    elif isinstance(graph, list):
        points = [(i, float(v)) for i, v in enumerate(graph) if isinstance(v, (int, float))]
    if len(points) < 2:
        return None
    return max(points)[1]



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
