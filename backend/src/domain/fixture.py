"""Construct 54 historical and six planned days for three seedling-tray pools."""

import math

import numpy as np


def sample_rows():
    rng = np.random.default_rng(77389)
    rows = []
    for offset, (pool, volume) in enumerate((("north-72", 81), ("shade-50", 58), ("west-105", 96))):
        for day in range(1, 61):
            planned = max(1, round(volume + 8 * math.sin(2 * math.pi * day / 7) + rng.normal(0, 6)))
            ready = max(0, planned + int(rng.integers(-18, 25)))
            deficit = planned - ready
            chance = 1 / (1 + math.exp(-(-1.4 + 0.23 * deficit + 0.35 * offset)))
            short = 1 + rng.poisson(math.exp(0.56 + 0.085 * deficit + 0.12 * offset)) if rng.random() < chance else 0
            rows.append({
                "id": f"{pool}-{day:03d}",
                "day": day,
                "pool": pool,
                "planned_trays": planned,
                "ready_trays": ready,
                "shortage_trays": int(short) if day <= 54 else 0,
                "observed": int(day <= 54),
            })
    return rows
