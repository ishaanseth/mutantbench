# toy_pkg

Pure-Python weighted interval merging utilities used as the MutantBench vertical slice fixture.

## Public API

- `merge_weighted_intervals(intervals, min_weight=0.0, max_gap=0)`:
  Validates `(start, end, weight)` tuples, filters out intervals with `weight < min_weight`,
  merges overlapping or within-`max_gap` intervals, and computes span-weighted average weights.
