"""Allocate pooled trays in date order, respecting review holds and stock."""

from collections import Counter


def plan(records, capacity: int) -> dict:
    candidates = sorted(
        (row for row in records if row["suggested_transfer_trays"] and not row["review"]),
        key=lambda row: (row["day"], -row["shortage_probability"], -row["expected_shortage_trays"], row["id"]),
    )
    items = []
    by_pool = Counter()
    remaining = capacity
    for row in candidates:
        if remaining == 0:
            break
        allocation = min(remaining, row["suggested_transfer_trays"])
        items.append({**row, "allocated_trays": allocation})
        by_pool[row["tray_pool"]] += allocation
        remaining -= allocation
    return {
        "capacity_unit": "shared_nursery_trays",
        "items": items,
        "trays_allocated": capacity - remaining,
        "trays_remaining": remaining,
        "unfilled_trays": sum(row["suggested_transfer_trays"] for row in candidates) - (capacity - remaining),
        "allocation_by_pool": dict(sorted(by_pool.items())),
        "recount_ids": sorted(row["id"] for row in records if row["review"]),
    }
