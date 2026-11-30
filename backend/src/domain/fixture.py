"""Construct 54 historical and six planned days for three seedling-tray pools.

历史行先产生真实原缺盘 D，再模拟闭棚调拨：分区实收 r、
残缺口 s=max(D-r, 0) 才是台账 ``shortage_trays``。部分日子分区未签收，
此时以整车签收数 ``vehicle_received_trays`` 等于各区实收之和入账。
"""

import math

import numpy as np


POOLS = (("north-72", 81), ("shade-50", 58), ("west-105", 96))
HISTORY_DAYS = 54
TOTAL_DAYS = 60
UNSIGNED_DAYS = frozenset({9, 23, 37, 48})


def sample_rows():
    rng = np.random.default_rng(77389)
    raw = {}
    for offset, (pool, volume) in enumerate(POOLS):
        for day in range(1, TOTAL_DAYS + 1):
            planned = max(1, round(volume + 8 * math.sin(2 * math.pi * day / 7) + rng.normal(0, 6)))
            ready = max(0, planned + int(rng.integers(-18, 25)))
            deficit = planned - ready
            chance = 1 / (1 + math.exp(-(-1.4 + 0.23 * deficit + 0.35 * offset)))
            true_short = (
                1 + rng.poisson(math.exp(0.56 + 0.085 * deficit + 0.12 * offset))
                if rng.random() < chance else 0
            )
            raw[(pool, day)] = {
                "planned": planned, "ready": ready, "true_shortage": int(true_short),
            }

    rows = []
    for offset, (pool, _volume) in enumerate(POOLS):
        for day in range(1, TOTAL_DAYS + 1):
            item = raw[(pool, day)]
            observed = day <= HISTORY_DAYS
            received = 0
            residual = 0
            if observed:
                true_short = item["true_shortage"]
                if true_short > 0:
                    roll = rng.random()
                    if roll < 0.45:
                        # 补齐甚至多收：原缺盘右删失，上界为实收。
                        received = true_short + int(rng.integers(0, 3))
                    elif roll < 0.7:
                        # 部分调拨，残缺口仍在，原缺盘可精确反推。
                        received = int(rng.integers(1, max(2, true_short)))
                        residual = true_short - received
                    else:
                        # 未调拨：残缺口即原缺盘。
                        residual = true_short
                signed = 0 if day in UNSIGNED_DAYS else 1
            else:
                signed = 1
            rows.append({
                "id": f"{pool}-{day:03d}",
                "day": day,
                "pool": pool,
                "planned_trays": item["planned"],
                "ready_trays": item["ready"],
                "shortage_trays": residual,
                "observed": int(observed),
                "received_trays": received,
                "signed": int(signed),
                "vehicle_received_trays": None,
            })

    # 未签收日：整车签收数等于当日三个分区实收之和。
    for day in UNSIGNED_DAYS:
        total = sum(
            row["received_trays"] for row in rows
            if row["day"] == day and row["observed"]
        )
        for row in rows:
            if row["day"] == day:
                row["vehicle_received_trays"] = total
    return rows
