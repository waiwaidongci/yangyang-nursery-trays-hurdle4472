"""纯领域规则测试：闭棚删失重构、装车状态机、晚到更正重验。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain import algorithm, censoring, fixture, ledger  # noqa: E402
from src.domain.contract import Parameters  # noqa: E402
from src.domain.decision import RULE, handoff  # noqa: E402


def _observed_row(row_id, day, pool, shortage, received=0, signed=1, vehicle=None):
    return {
        "id": row_id, "day": day, "pool": pool,
        "planned_trays": 40, "ready_trays": 30,
        "shortage_trays": shortage, "observed": 1,
        "received_trays": received, "signed": signed,
        "vehicle_received_trays": vehicle,
    }


def test_residual_shortage_reconstructs_exact_original():
    rows = [_observed_row("a-1", 1, "a", shortage=3, received=4)]
    view, _ = censoring.reconstruct(rows)
    assert view[0]["lower"] == view[0]["upper"] == 7
    assert view[0]["target"] == 7
    assert view[0]["positive"] is True
    assert view[0]["censored"] is False


def test_filled_shortage_is_right_censored_by_receipts():
    rows = [_observed_row("a-1", 1, "a", shortage=0, received=5)]
    view, _ = censoring.reconstruct(rows)
    assert view[0]["lower"] == 1
    assert view[0]["upper"] == 5
    assert view[0]["target"] == 5  # 保守上界插补
    assert view[0]["censored"] is True


def test_no_transfer_no_shortage_is_zero():
    rows = [_observed_row("a-1", 1, "a", shortage=0, received=0)]
    view, _ = censoring.reconstruct(rows)
    assert view[0]["target"] == 0
    assert view[0]["positive"] is False


def test_unsigned_day_requires_vehicle_total_equal_to_pool_receipts():
    rows = [
        _observed_row("a-1", 1, "a", shortage=0, received=4, signed=0, vehicle=9),
        _observed_row("b-1", 1, "b", shortage=1, received=5, signed=0, vehicle=9),
    ]
    view, info = censoring.reconstruct(rows)
    assert info[1]["signed"] == 0
    assert {v["row"]["id"]: v["target"] for v in view} == {"a-1": 4, "b-1": 6}

    bad = [
        _observed_row("a-1", 1, "a", shortage=0, received=4, signed=0, vehicle=8),
        _observed_row("b-1", 1, "b", shortage=1, received=5, signed=0, vehicle=8),
    ]
    with pytest.raises(censoring.CensoringError):
        censoring.reconstruct(bad)


def test_unsigned_day_without_vehicle_total_is_rejected_when_batch_uses_vehicle():
    good_day = _observed_row("a-2", 2, "a", shortage=0, received=1, signed=0, vehicle=1)
    missing = [
        _observed_row("a-1", 1, "a", shortage=0, received=4, signed=0),
        _observed_row("b-1", 1, "b", shortage=1, received=5, signed=0),
        good_day,
        _observed_row("b-2", 2, "b", shortage=0, received=0, signed=0, vehicle=1),
    ]
    with pytest.raises(censoring.CensoringError):
        censoring.reconstruct(missing)


def test_signed_day_vehicle_total_must_match_pool_receipts():
    rows = [
        _observed_row("a-1", 1, "a", shortage=0, received=4, signed=1, vehicle=10),
        _observed_row("b-1", 1, "b", shortage=1, received=5, signed=1, vehicle=10),
    ]
    with pytest.raises(censoring.CensoringError):
        censoring.reconstruct(rows)


def test_fixture_pipeline_meets_worst_pool_gate():
    rows = fixture.sample_rows()
    result = algorithm.evaluate(rows, Parameters())
    metrics = result["metrics"]
    assert RULE["metric"] == "holdout_worst_pool_mae"
    assert metrics["holdout_worst_pool_mae"] <= RULE["threshold"]
    # 最坏池不小于总体均值，且与分池明细一致。
    assert metrics["holdout_worst_pool_mae"] >= metrics["holdout_expected_trays_mae"]
    assert metrics["holdout_worst_pool_mae"] == max(metrics["holdout_pool_mae"].values())
    verdict = handoff(result)
    assert verdict["eligible"] is True
    assert result["diagnostics"]["unsigned_days"] == [9, 23, 37, 48]
    assert result["diagnostics"]["censored_rows"] > 0


def _item(record_id, allocated, loaded=0, delivered=0):
    return {
        "record_id": record_id, "day": 1, "tray_pool": "a",
        "suggested_trays": allocated, "allocated_trays": allocated,
        "loaded_trays": loaded, "delivered_trays": delivered,
    }


def test_suspended_shipment_blocks_load_but_allows_delivery():
    with pytest.raises(ledger.LedgerError):
        ledger.ensure_open_for_load("suspended")
    ledger.ensure_open_for_load("open")
    # 已装车照送：暂停态允许登记送达。
    ledger.ensure_not_closed("suspended")
    with pytest.raises(ledger.LedgerError):
        ledger.ensure_not_closed("closed")


def test_load_cannot_exceed_allocation_and_delivery_cannot_exceed_load():
    item = _item("r1", allocated=10, loaded=6, delivered=2)
    with pytest.raises(ledger.LedgerError):
        ledger.check_load(item, 5)
    ledger.check_load(item, 4)
    with pytest.raises(ledger.LedgerError):
        ledger.check_deliver(item, 5)  # 在途仅 4
    ledger.check_deliver(item, 4)
    with pytest.raises(ledger.LedgerError):
        ledger.check_load(None, 1)


def test_correction_keeps_actuals_on_original_day_and_revalidates_gate():
    rows = fixture.sample_rows()
    target = next(
        row for row in rows
        if row["observed"] and row["pool"] == "shade-50" and row["shortage_trays"] > 0
    )
    correction = {
        "day": target["day"], "tray_pool": target["pool"],
        "shortage_trays": 0, "received_trays": 1, "signed": 1,
        "vehicle_received_trays": None,
    }
    adjusted = ledger.apply_corrections(rows, [correction])
    changed = next(row for row in adjusted if row["id"] == target["id"])
    assert changed["shortage_trays"] == 0
    assert changed["received_trays"] == 1
    # 原始批次不被修改。
    assert target["shortage_trays"] != 0 or target["received_trays"] != 1
    report = ledger.revalidate(rows, [correction], Parameters())
    assert set(report["metrics"]) >= {"holdout_worst_pool_mae", "holdout_occurrence_brier"}
    assert report["gate_metric"] == "holdout_worst_pool_mae"
    assert isinstance(report["gate_passed"], bool)


def test_inconsistent_unsigned_correction_fails_revalidation():
    rows = fixture.sample_rows()
    correction = {
        "day": 9, "tray_pool": "north-72",
        "shortage_trays": 0, "received_trays": 99, "signed": 0,
        "vehicle_received_trays": 1,
    }
    with pytest.raises(ledger.LedgerError):
        ledger.revalidate(rows, [correction], Parameters())


def test_correction_for_unknown_row_is_rejected():
    rows = fixture.sample_rows()
    correction = {
        "day": 999, "tray_pool": "north-72",
        "shortage_trays": 1, "received_trays": 0, "signed": 1,
        "vehicle_received_trays": None,
    }
    with pytest.raises(ledger.LedgerError):
        ledger.revalidate(rows, [correction], Parameters())


def test_readback_contains_gate_basis_and_ordered_events():
    shipment = {"id": "s1", "run_id": "r1", "state": "open", "capacity": 5}
    items = [_item("x-1", allocated=5, loaded=3, delivered=1)]
    events = [
        {"seq": 1, "event_type": "created", "event_key": None, "record_id": None,
         "trays": None, "created_at": __import__("datetime").datetime(2026, 11, 30, 8)},
        {"seq": 2, "event_type": "loaded", "event_key": "k1", "record_id": "x-1",
         "trays": 3, "created_at": __import__("datetime").datetime(2026, 11, 30, 9)},
    ]
    snapshot = ledger.readback(
        shipment, items, events, [], {"rule": {"metric": RULE["metric"]}}
    )
    assert snapshot["loading_gate_basis"]["rule"]["metric"] == "holdout_worst_pool_mae"
    assert [event["seq"] for event in snapshot["events"]] == [1, 2]
    assert snapshot["items"][0]["in_transit_trays"] == 2
