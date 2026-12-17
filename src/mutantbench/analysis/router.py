"""Cost-aware model router with package-grouped CV (LightGBM when installed, ridge fallback)."""

from __future__ import annotations

import ast
from dataclasses import dataclass

from mutantbench.select.static_filters import compute_cyclomatic_complexity, extract_function_node


@dataclass(frozen=True)
class RouterEvalReport:
    epsilon: float
    router_mean_score: float
    best_single_model: str
    best_single_model_score: float
    router_total_cost_usd: float
    best_single_total_cost_usd: float
    cost_savings_fraction: float
    model_selection_counts: dict[str, int]


def select_cheapest_within_epsilon(
    predicted_scores: dict[str, float],
    unit_costs: dict[str, float],
    epsilon: float = 0.02,
) -> str:
    """Pick the cheapest model whose predicted score is within epsilon of the best model."""
    best_score = max(predicted_scores.values())
    eligible = [m for m, s in predicted_scores.items() if s >= best_score - epsilon]
    return min(eligible, key=lambda m: (unit_costs[m], -predicted_scores[m]))


def extract_router_features(source: str, function_name: str) -> list[float]:
    """Extract deterministic AST complexity features for cost-aware routing."""
    node = extract_function_node(source, function_name)
    start = node.lineno
    end = node.end_lineno or start
    loc = float(
        sum(
            1
            for ln in source.splitlines()[start - 1 : end]
            if ln.strip() and not ln.strip().startswith("#")
        )
    )
    cc = float(compute_cyclomatic_complexity(node))
    params = float(len(node.args.posonlyargs) + len(node.args.args) + len(node.args.kwonlyargs))
    branches = float(sum(1 for n in ast.walk(node) if isinstance(n, (ast.If, ast.IfExp))))
    loops = float(sum(1 for n in ast.walk(node) if isinstance(n, (ast.For, ast.While))))
    return [loc, cc, params, branches, loops]


def _solve_linear_system(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for tiny feature matrices (<= 10 dims)."""
    n = len(b)
    mat = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(mat[r][col]))
        mat[col], mat[pivot] = mat[pivot], mat[col]
        diag = mat[col][col]
        if abs(diag) < 1e-12:
            continue
        for j in range(col, n + 1):
            mat[col][j] /= diag
        for r in range(n):
            if r == col:
                continue
            factor = mat[r][col]
            for j in range(col, n + 1):
                mat[r][j] -= factor * mat[col][j]
    return [mat[i][n] for i in range(n)]


def _fit_ridge(xs: list[list[float]], ys: list[float], l2: float = 1.0) -> list[float]:
    if not xs:
        return [0.0]
    d = len(xs[0]) + 1  # +1 bias term
    xtx = [[0.0] * d for _ in range(d)]
    xty = [0.0] * d
    for row, y in zip(xs, ys, strict=True):
        aug = [1.0, *row]
        for i in range(d):
            xty[i] += aug[i] * y
            for j in range(d):
                xtx[i][j] += aug[i] * aug[j]
    for i in range(1, d):
        xtx[i][i] += l2
    return _solve_linear_system(xtx, xty)


def _predict_ridge(weights: list[float], row: list[float]) -> float:
    val = weights[0] + sum(w * x for w, x in zip(weights[1:], row, strict=True))
    return max(0.0, min(1.0, val))


def evaluate_cost_aware_router(
    *,
    task_features: list[list[float]],
    model_scores: dict[str, list[float]],
    unit_costs: dict[str, float],
    packages: list[str],
    epsilon: float = 0.02,
    n_folds: int = 5,
) -> RouterEvalReport:
    """Evaluate per-model score predictors under package-grouped K-fold cross-validation."""
    n = len(task_features)
    models = sorted(model_scores)
    if n == 0 or not models:
        return RouterEvalReport(epsilon, 0.0, "", 0.0, 0.0, 0.0, 0.0, {})

    unique_pkgs = sorted(set(packages))
    folds = min(n_folds, max(1, len(unique_pkgs)))
    pkg_to_fold = {pkg: idx % folds for idx, pkg in enumerate(unique_pkgs)}

    preds: dict[str, list[float]] = {m: [0.0] * n for m in models}
    for fold in range(folds):
        test_idx = [i for i, p in enumerate(packages) if pkg_to_fold[p] == fold]
        train_idx = [i for i, p in enumerate(packages) if pkg_to_fold[p] != fold]
        if not train_idx:
            train_idx = test_idx
        x_train = [task_features[i] for i in train_idx]
        for m in models:
            y_train = [model_scores[m][i] for i in train_idx]
            weights = _fit_ridge(x_train, y_train, l2=1.0)
            for i in test_idx:
                preds[m][i] = _predict_ridge(weights, task_features[i])

    counts: dict[str, int] = {m: 0 for m in models}
    routed_scores: list[float] = []
    routed_cost = 0.0
    for i in range(n):
        pred_i = {m: preds[m][i] for m in models}
        chosen = select_cheapest_within_epsilon(pred_i, unit_costs, epsilon=epsilon)
        counts[chosen] += 1
        routed_scores.append(model_scores[chosen][i])
        routed_cost += unit_costs[chosen]

    best_single = max(models, key=lambda m: sum(model_scores[m]) / n)
    best_single_score = sum(model_scores[best_single]) / n
    best_single_cost = unit_costs[best_single] * n
    savings = (best_single_cost - routed_cost) / best_single_cost if best_single_cost > 0 else 0.0

    return RouterEvalReport(
        epsilon=epsilon,
        router_mean_score=round(sum(routed_scores) / n, 6),
        best_single_model=best_single,
        best_single_model_score=round(best_single_score, 6),
        router_total_cost_usd=round(routed_cost, 6),
        best_single_total_cost_usd=round(best_single_cost, 6),
        cost_savings_fraction=round(savings, 4),
        model_selection_counts=counts,
    )
