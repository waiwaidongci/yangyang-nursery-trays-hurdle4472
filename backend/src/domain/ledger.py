"""装车与晚到更正的纯领域规则。

规则口径：

* 已装车照送：``suspended`` 只拦截新的装车，不拦截送达回执；
* 未装的停发：暂停时 ``load`` 一律拒绝，重验达标并恢复后才开；
* 重试回执不重复计盘：相同 ``event_key`` 的请求直接回放原事件；
* 实收仍归原日：更正按 ``(day, pool)`` 覆盖，不改事件入账日；
* 按车回读：回读快照含装车时刻的留验依据与按入账先后排列的事件。
"""

from src.domain.algorithm import evaluate
from src.domain.censoring import CensoringError
from src.domain.contract import Observation, Parameters
from src.domain.decision import RULE


class LedgerError(ValueError):
    """装车台账状态或数量不满足规则。"""


def ensure_open_for_load(state):
    if state == "closed":
        raise LedgerError("Shipment is closed.")
    if state == "suspended":
        raise LedgerError("Shipment is suspended pending revalidation; unloaded trays are held.")


def ensure_not_closed(state):
    if state == "closed":
        raise LedgerError("Shipment is closed and no longer accepts receipts or corrections.")


def check_load(item, trays):
    if item is None:
        raise LedgerError("Record is not part of this shipment plan.")
    if trays <= 0:
        raise LedgerError("Loaded tray count must be positive.")
    free = item["allocated_trays"] - item["loaded_trays"]
    if trays > free:
        raise LedgerError(
            f"Only {free} of {item['allocated_trays']} allocated trays remain unloaded."
        )


def check_deliver(item, trays):
    if item is None:
        raise LedgerError("Record is not part of this shipment plan.")
    if trays <= 0:
        raise LedgerError("Delivered tray count must be positive.")
    pending = item["loaded_trays"] - item["delivered_trays"]
    if trays > pending:
        raise LedgerError(f"Only {pending} loaded trays await delivery for this record.")


def apply_corrections(rows, corrections):
    """以更正覆盖原观测，返回同结构的新行列表（原始批次不变）。"""
    known = {(row["day"], row["pool"]) for row in rows if row["observed"]}
    for correction in corrections:
        key = (correction["day"], correction["tray_pool"])
        if key not in known:
            raise LedgerError(
                f"Correction day {correction['day']} / pool {correction['tray_pool']} "
                "is not an observed row of this batch."
            )
    latest = {}
    for correction in corrections:
        latest[(correction["day"], correction["tray_pool"])] = correction
    adjusted = []
    for row in rows:
        override = latest.get((row["day"], row["pool"]))
        if override is None:
            adjusted.append(dict(row))
            continue
        updated = dict(row)
        updated["shortage_trays"] = override["shortage_trays"]
        updated["received_trays"] = override["received_trays"]
        updated["signed"] = override["signed"]
        updated["vehicle_received_trays"] = override["vehicle_received_trays"]
        adjusted.append(updated)
    # 触发与导入同等级别的字段校验。
    [Observation.model_validate(row) for row in adjusted]
    return adjusted


def revalidate(rows, corrections, parameters):
    """应用晚到更正后重训两部模型，返回指标、门槛结论与诊断。"""
    adjusted = apply_corrections(rows, corrections)
    try:
        result = evaluate(adjusted, parameters or Parameters())
    except CensoringError as error:
        raise LedgerError(str(error)) from None
    metric = RULE["metric"]
    value = result["metrics"][metric]
    return {
        "gate_passed": value <= RULE["threshold"],
        "gate_metric": metric,
        "gate_value": value,
        "threshold": RULE["threshold"],
        "metrics": result["metrics"],
        "diagnostics": result["diagnostics"],
    }


def readback(shipment, items, events, corrections, gate_basis):
    """组装按车回读：留验依据、台账行、入账事件与更正链。"""
    return {
        "shipment_id": shipment["id"],
        "run_id": shipment["run_id"],
        "state": shipment["state"],
        "capacity": shipment["capacity"],
        "loading_gate_basis": gate_basis,
        "items": [
            {
                "record_id": item["record_id"],
                "day": item["day"],
                "tray_pool": item["tray_pool"],
                "suggested_trays": item["suggested_trays"],
                "allocated_trays": item["allocated_trays"],
                "loaded_trays": item["loaded_trays"],
                "delivered_trays": item["delivered_trays"],
                "in_transit_trays": item["loaded_trays"] - item["delivered_trays"],
            }
            for item in items
        ],
        "events": [
            {
                "seq": event["seq"],
                "event_type": event["event_type"],
                "event_key": event["event_key"],
                "record_id": event["record_id"],
                "trays": event["trays"],
                "created_at": event["created_at"].isoformat(),
            }
            for event in events
        ],
        "corrections": [
            {
                "day": correction["day"],
                "tray_pool": correction["tray_pool"],
                "shortage_trays": correction["shortage_trays"],
                "received_trays": correction["received_trays"],
                "signed": correction["signed"],
                "vehicle_received_trays": correction["vehicle_received_trays"],
                "gate_passed": correction["gate_passed"],
                "gate_value": correction["gate_value"],
            }
            for correction in corrections
        ],
    }
