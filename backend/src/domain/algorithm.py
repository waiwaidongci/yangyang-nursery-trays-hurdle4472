"""Forecast daily tray shortfalls with separate occurrence and size models."""

from collections import defaultdict

import numpy as np
from sklearn.linear_model import LogisticRegression, PoissonRegressor
from sklearn.preprocessing import StandardScaler

from src.domain.numeric import number


VALIDATION_DAYS = 12


def separate_periods(rows):
    pools = defaultdict(list)
    for row in rows:
        pools[row["pool"]].append(row)
    common = None
    hist = []
    future = []
    for pool, series in sorted(pools.items()):
        ordered = sorted(series, key=lambda row: row["day"])
        calendar = [(row["day"], row["observed"]) for row in ordered]
        if any(right[0] != left[0] + 1 for left, right in zip(calendar, calendar[1:])):
            raise ValueError(f"Tray pool {pool} must have exactly one row per consecutive day.")
        if any(right[1] > left[1] for left, right in zip(calendar, calendar[1:])):
            raise ValueError("Future days must come after all observed days.")
        if common is not None and calendar != common:
            raise ValueError("All tray pools must use the same days and observation cutoff.")
        common = calendar
        for row in ordered:
            if row["observed"]:
                hist.append(row)
            elif row["shortage_trays"]:
                raise ValueError("Future days must have zero in shortage_trays.")
            else:
                future.append(row)
    if not common or sum(observed for _, observed in common) < 30:
        raise ValueError("At least 30 observed days per tray pool are required.")
    return hist, future, tuple(sorted(pools))


def features(rows, pools):
    design = []
    for row in rows:
        phase = 2 * np.pi * row["day"] / 7
        design.append([
            row["planned_trays"], row["ready_trays"], np.sin(phase), np.cos(phase),
            *(int(row["pool"] == pool) for pool in pools[1:]),
        ])
    return np.asarray(design, dtype=float)


def predict(train, target, pools):
    shortage = np.asarray([row["shortage_trays"] for row in train])
    positive = shortage > 0
    if min(np.count_nonzero(positive), np.count_nonzero(~positive)) < 8:
        raise ValueError("The fit period must include at least eight zero and eight positive shortages.")
    if np.min(shortage[positive]) == np.max(shortage[positive]):
        raise ValueError("The fit period must include different positive tray shortages.")
    scale = StandardScaler().fit(features(train, pools))
    observed = scale.transform(features(train, pools))
    candidate = scale.transform(features(target, pools))
    occurrence = LogisticRegression(C=2.0, max_iter=500).fit(observed, positive)
    size = PoissonRegressor(alpha=0.2, max_iter=500).fit(observed[positive], shortage[positive] - 1)
    probability = occurrence.predict_proba(candidate)[:, 1]
    positive_size = size.predict(candidate) + 1
    return probability, positive_size


def evaluate(rows, params):
    history, future, pools = separate_periods(rows)
    cutoff = max(row["day"] for row in history) - VALIDATION_DAYS
    train = [row for row in history if row["day"] <= cutoff]
    holdout = [row for row in history if row["day"] > cutoff]
    holdout_prob, holdout_size = predict(train, holdout, pools)
    actual = np.asarray([row["shortage_trays"] for row in holdout])
    prediction = holdout_prob * holdout_size
    baseline = {pool: np.mean([r["shortage_trays"] for r in train if r["pool"] == pool]) for pool in pools}

    probability, size = predict(history, future, pools) if future else (holdout_prob, holdout_size)
    targets = future or holdout
    records = []
    for row, risk, conditional in zip(targets, probability, size):
        expected = risk * conditional
        close_to_threshold = abs(risk - params.reserve_probability) <= 0.1
        records.append({
            "id": row["id"],
            "day": row["day"],
            "tray_pool": row["pool"],
            "shortage_probability": number(risk),
            "positive_shortage_trays": number(conditional),
            "expected_shortage_trays": number(expected),
            "suggested_transfer_trays": int(np.ceil(expected)) if risk >= params.reserve_probability else 0,
            "review": bool(close_to_threshold),
        })
    records.sort(key=lambda row: (row["day"], row["tray_pool"], row["id"]))
    return {
        "metrics": {
            "holdout_expected_trays_mae": number(np.mean(np.abs(actual - prediction))),
            "holdout_pool_average_mae": number(np.mean(np.abs(actual - [baseline[row["pool"]] for row in holdout]))),
            "holdout_occurrence_brier": number(np.mean(np.square((actual > 0) - holdout_prob))),
        },
        "diagnostics": {
            "rated_from_day": cutoff + 1,
            "rated_through_day": cutoff + VALIDATION_DAYS,
            "holdout_rows": len(holdout),
            "release_source": "planned" if future else "held-out-replay",
            "reserve_probability": params.reserve_probability,
            "tray_pools": list(pools),
        },
        "records": records,
    }
