"""Handoff criterion for 苗圃周转育苗盘跨区调拨."""


RULE = {
    "metric": "holdout_worst_pool_mae",
    "operator": "<=",
    "threshold": 4.5,
    "success_action": "allocate_shared_nursery_trays",
    "fallback_action": "recount_ready_nursery_trays",
}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE,
        "observed": value,
        "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
        "worst_pool": result["metrics"].get("holdout_worst_pool"),
        "pool_mae": result["metrics"].get("holdout_pool_mae"),
    }
