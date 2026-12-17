"""Reference test suite shipped with toy_pkg."""

from __future__ import annotations

import pytest
from toy_pkg.intervals import merge_weighted_intervals


def test_ref_basic_merge_and_filter() -> None:
    data = [(1, 3, 2.0), (3, 5, 4.0), (10, 11, 1.0), (20, 22, 0.2)]
    result = merge_weighted_intervals(data, min_weight=0.5, max_gap=0)
    assert result == [(1, 5, 3.0), (10, 11, 1.0)]


def test_ref_empty_and_validation() -> None:
    assert merge_weighted_intervals([]) == []
    with pytest.raises(ValueError):
        merge_weighted_intervals([(5, 2, 1.0)])
    with pytest.raises(ValueError):
        merge_weighted_intervals([(1, 2, 1.0)], max_gap=-1)
