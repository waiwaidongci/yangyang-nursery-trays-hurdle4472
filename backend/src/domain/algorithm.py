"""Forecast daily tray shortfalls with separate occurrence and size models.

闭棚台账记录的是调拨 *之后* 的残缺口，原缺盘经
:mod:`src.domain.censoring` 重构：精确行取真值，已补齐的右删失行
按分区实收上界保守插补。Logistic 用可精确识别的是否发生短缺标签，
位移 Poisson 用重构后的正短缺量，留出窗按 *最坏分区* 的期望盘数
MAE 作为装车门槛。
"""

from collections import defaultdict

import numpy as np
from sklearn.linear_model import LogisticRegression, PoissonRegressor
from sklearn.preprocessing import StandardScaler

from src.domain.censoring import reconstruct
from src.domain.numeric import number


VALIDATION_DAYS = 12
MIN_CLASS_ROWS = 8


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
            elif row["shortage_trays"] or row.get("received_trays") or row.get("signed") == 0:
                raise ValueError("Future days must be empty of shortages, receipts and sign-offs.")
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


def fit_predict(train_view, target_rows, pools):
    positive = np.asarray([view["positive"] for view in train_view])
    targets = np.asarray([view["target"] for view in train_view], dtype=float)
    if min(np.count_nonzero(positive), np.count_nonzero(~positive)) < MIN_CLASS_ROWS:
        raise ValueError("The fit period must include at least eight zero and eight positive shortages.")
    if np.min(targets[positive]) == np.max(targets[positive]):
        raise ValueError("The fit period must include different positive tray shortages.")
    train_rows = [view["row"] for view in train_view]
    scale = StandardScaler().fit(features(train_rows, pools))
    observed = scale.transform(features(train_rows, pools))
    candidate = scale.transform(features(target_rows, pools))
    occurrence = LogisticRegression(C=2.0, max_iter=500).fit(observed, positive)
    size = PoissonRegressor(alpha=0.2, max_iter=500).fit(observed[positive], targets[positive] - 1)
    probability = occurrence.predict_proba(candidate)[:, 1]
    positive_size = size.predict(candidate) + 1
    return probability, positive_size


def evaluate(rows, params):
    history, future, pools = separate_periods(rows)
    view, day_info = reconstruct(rows)
    view_by_id = {view["row"]["id"]: view for view in view}
    history_view = [view_by_id[row["id"]] for row in history]

    cutoff = max(row["day"] for row in history) - VALIDATION_DAYS
    train_view = [view for view in history_view if view["row"]["day"] <= cutoff]
    holdout_view = [view for view in history_view if view["row"]["day"] > cutoff]
    holdout_rows = [view["row"] for view in holdout_view]

    holdout_prob, holdout_size = fit_predict(train_view, holdout_rows, pools)
    actual = np.asarray([view["target"] for view in holdout_view], dtype=float)
    prediction = holdout_prob * holdout_size
    baseline = {
        pool: float(np.mean([
            view["target"] for view in train_view if view["row"]["pool"] == pool
        ]))
        for pool in pools
    }

    pool_mae = {}
    for pool in pools:
        mask = np.asarray([row["pool"] == pool for row in holdout_rows])
        pool_mae[pool] = float(np.mean(np.abs(actual[mask] - prediction[mask])))
    worst_pool = max(pool_mae, key=pool_mae.get)

    if future:
        probability, size = fit_predict(history_view, future, pools)
        targets = future
    else:
        probability, size = holdout_prob, holdout_size
        targets = holdout_rows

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

    censored = [view for view in history_view if view["censored"]]
    unsigned_days = sorted(day for day, info in day_info.items() if not info["signed"])
    return {
        "metrics": {
            "holdout_expected_trays_mae": number(np.mean(np.abs(actual - prediction))),
            "holdout_worst_pool_mae": number(pool_mae[worst_pool]),
            "holdout_worst_pool": worst_pool,
            "holdout_pool_mae": {pool: number(value) for pool, value in sorted(pool_mae.items())},
            "holdout_pool_average_mae": number(
                np.mean(np.abs(actual - [baseline[row["pool"]] for row in holdout_rows]))
            ),
            "holdout_occurrence_brier": number(np.mean(np.square((actual > 0) - holdout_prob))),
        },
        "diagnostics": {
            "rated_from_day": cutoff + 1,
            "rated_through_day": cutoff + VALIDATION_DAYS,
            "holdout_rows": len(holdout_rows),
            "release_source": "planned" if future else "held-out-replay",
            "reserve_probability": params.reserve_probability,
            "tray_pools": list(pools),
            "censored_rows": len(censored),
            "censored_ids": sorted(view["row"]["id"] for view in censored),
            "unsigned_days": unsigned_days,
            "imputation": "right_censored_receipt_upper_bound",
        },
        "records": records,
    }
