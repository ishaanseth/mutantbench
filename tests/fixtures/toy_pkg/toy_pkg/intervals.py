"""Weighted interval merging utility for MutantBench vertical slice testing."""

from __future__ import annotations


def merge_weighted_intervals(
    intervals: list[tuple[int, int, float]],
    min_weight: float = 0.0,
    max_gap: int = 0,
) -> list[tuple[int, int, float]]:
    """Filter, merge, and compute span-weighted averages over closed integer intervals.

    Each input tuple is ``(start, end, weight)`` with ``start <= end``.
    Intervals whose weight is strictly below ``min_weight`` are dropped.
    Adjacent sorted intervals merge when ``next_start <= cur_end + max_gap``.
    """
    if max_gap < 0:
        raise ValueError("max_gap must be non-negative")
    if not intervals:
        return []

    filtered: list[tuple[int, int, float]] = []
    for start, end, weight in intervals:
        if start > end:
            raise ValueError(f"invalid interval: start {start} > end {end}")
        if weight >= min_weight and weight >= 0.0:
            filtered.append((start, end, float(weight)))

    if not filtered:
        return []

    filtered.sort(key=lambda item: (item[0], item[1]))
    merged: list[tuple[int, int, float]] = []

    cur_start, cur_end, cur_weight = filtered[0]
    cur_span = (cur_end - cur_start) + 1
    weighted_sum = cur_weight * cur_span

    for idx in range(1, len(filtered)):
        nxt_start, nxt_end, nxt_weight = filtered[idx]
        nxt_span = (nxt_end - nxt_start) + 1
        if nxt_start <= cur_end + max_gap:
            if nxt_end > cur_end:
                cur_end = nxt_end
            cur_span = cur_span + nxt_span
            weighted_sum = weighted_sum + (nxt_weight * nxt_span)
        else:
            avg_weight = round(weighted_sum / cur_span, 6)
            merged.append((cur_start, cur_end, avg_weight))
            cur_start, cur_end = nxt_start, nxt_end
            cur_span = nxt_span
            weighted_sum = nxt_weight * nxt_span

    final_avg = round(weighted_sum / cur_span, 6)
    merged.append((cur_start, cur_end, final_avg))
    return merged
