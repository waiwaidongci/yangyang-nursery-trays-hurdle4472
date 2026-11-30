"""服务层流程测试：打桩模型层，覆盖锁内状态机、幂等与更正停发。"""

import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.domain import fixture  # noqa: E402
from src.domain.contract import Parameters  # noqa: E402
from src.enums import ShipmentEvent, ShipmentState  # noqa: E402
from src.errors import Problem  # noqa: E402
from src.models import shipments as model  # noqa: E402
from src.schemas.shipments import CorrectionInput, LoadInput  # noqa: E402
from src.services import shipments as service  # noqa: E402


SHIPMENT_ID = uuid4()
RUN_ID = uuid4()
DATASET_ID = uuid4()
ACTOR = uuid4()


class StubConn:
    pass


@pytest.fixture
def patched(monkeypatch):
    state = {
        "shipment": {
            "id": SHIPMENT_ID, "run_id": RUN_ID, "state": ShipmentState.OPEN,
            "capacity": 20,
        },
        "item": {
            "shipment_id": SHIPMENT_ID, "record_id": "r-1", "day": 55,
            "tray_pool": "north-72", "suggested_trays": 8, "allocated_trays": 8,
            "loaded_trays": 0, "delivered_trays": 0,
        },
        "events": [], "corrections": [], "next_seq": 1, "replay_event": None,
    }

    @contextmanager
    def fake_pool():
        yield StubConn()

    monkeypatch.setattr(service.pool, "connection", fake_pool)
    monkeypatch.setattr(model, "lock_shipment", lambda conn, sid: dict(state["shipment"]))
    monkeypatch.setattr(model, "get_shipment", lambda conn, sid: dict(state["shipment"]))
    monkeypatch.setattr(model, "get_item", lambda conn, sid, rid: dict(state["item"]))
    def fake_find_event(conn, sid, key):
        if key is None:
            return None
        for event in state["events"]:
            if event["event_key"] == key:
                return dict(event)
        return None

    monkeypatch.setattr(model, "find_event", fake_find_event)
    monkeypatch.setattr(model, "list_corrections", lambda conn, sid: [dict(c) for c in state["corrections"]])
    monkeypatch.setattr(
        model, "latest_correction",
        lambda conn, sid: dict(state["corrections"][-1]) if state["corrections"] else None,
    )

    def fake_next_seq(conn, sid):
        value = state["next_seq"]
        state["next_seq"] += 1
        return value

    def fake_append_event(conn, sid, event_type, actor, *, event_key=None,
                          record_id=None, trays=None, details=None):
        seq = fake_next_seq(conn, sid)
        state["events"].append({
            "id": seq, "shipment_id": sid, "seq": seq,
            "event_type": event_type.value, "event_key": event_key,
            "record_id": record_id, "trays": trays, "created_at": None,
        })
        return seq

    monkeypatch.setattr(model, "next_seq", fake_next_seq)
    monkeypatch.setattr(model, "append_event", fake_append_event)

    def fake_add_loaded(conn, sid, rid, trays):
        item = state["item"]
        if item["loaded_trays"] + trays > item["allocated_trays"]:
            return None
        item["loaded_trays"] += trays
        return dict(item)

    def fake_add_delivered(conn, sid, rid, trays):
        item = state["item"]
        if item["delivered_trays"] + trays > item["loaded_trays"]:
            return None
        item["delivered_trays"] += trays
        return dict(item)

    monkeypatch.setattr(model, "add_loaded", fake_add_loaded)
    monkeypatch.setattr(model, "add_delivered", fake_add_delivered)
    monkeypatch.setattr(model, "set_state", lambda conn, sid, new_state: state["shipment"].__setitem__("state", new_state))

    def fake_upsert(conn, sid, payload):
        saved = {"id": len(state["corrections"]) + 1, **payload}
        state["corrections"].append(saved)
        return dict(saved)

    monkeypatch.setattr(model, "upsert_correction", fake_upsert)
    monkeypatch.setattr(service.runs, "retrieve", lambda conn, run_id: {
        "id": RUN_ID, "dataset_id": DATASET_ID, "parameters": Parameters().model_dump(),
        "report": {"metrics": {}, "diagnostics": {}, "handoff": {}, "dataset_sha256": "x"},
    })
    monkeypatch.setattr(service.datasets, "retrieve", lambda conn, dataset_id: {
        "id": DATASET_ID, "rows": fixture.sample_rows(),
    })
    monkeypatch.setattr(service.audit, "record", lambda *args: None)
    return state


def test_load_then_replayed_receipt_does_not_double_count(patched):
    data = LoadInput(record_id="r-1", trays=3, event_key="key-1")
    first = service.load(SHIPMENT_ID, data, ACTOR)
    assert first["replayed"] is False
    assert patched["item"]["loaded_trays"] == 3

    second = service.load(SHIPMENT_ID, data, ACTOR)
    assert second["replayed"] is True
    assert patched["item"]["loaded_trays"] == 3  # 重试不重复计盘
    assert len(patched["events"]) == 1


def test_same_event_key_with_different_payload_is_conflict(patched):
    service.load(SHIPMENT_ID, LoadInput(record_id="r-1", trays=3, event_key="k"), ACTOR)
    patched["replay_event"] = {
        "id": 1, "shipment_id": SHIPMENT_ID, "seq": 1,
        "event_type": ShipmentEvent.LOADED.value, "event_key": "k",
        "record_id": "r-1", "trays": 3, "created_at": None,
    }
    with pytest.raises(Problem) as exc:
        service.load(SHIPMENT_ID, LoadInput(record_id="r-1", trays=4, event_key="k"), ACTOR)
    assert exc.value.status == 409


def test_suspended_shipment_holds_load_but_loaded_trays_still_deliver(patched):
    patched["shipment"]["state"] = ShipmentState.SUSPENDED
    with pytest.raises(Problem) as exc:
        service.load(SHIPMENT_ID, LoadInput(record_id="r-1", trays=1, event_key="k2"), ACTOR)
    assert "suspended" in exc.value.detail

    patched["item"]["loaded_trays"] = 5
    receipt = service.deliver(
        SHIPMENT_ID, LoadInput(record_id="r-1", trays=2, event_key="d1"), ACTOR
    )
    assert receipt["replayed"] is False
    assert patched["item"]["delivered_trays"] == 2


def test_correction_breaching_gate_suspends_shipment(patched):
    # 留出窗内连续注入大缺口，把最坏池 MAE 推过 4.5 的装车门槛。
    breach_days = (44, 45, 46)
    for day in breach_days:
        bad = CorrectionInput(
            day=day, tray_pool="north-72", shortage_trays=60,
            received_trays=0, signed=1, vehicle_received_trays=None,
        )
        out = service.correct(SHIPMENT_ID, bad, ACTOR)
    assert patched["shipment"]["state"] == ShipmentState.SUSPENDED
    assert out["state"] == ShipmentState.SUSPENDED
    assert out["revalidation"]["gate_metric"] == "holdout_worst_pool_mae"
    assert out["revalidation"]["gate_passed"] is False
    assert patched["corrections"][-1]["gate_passed"] is False


def test_resume_requires_passing_revalidation(patched):
    patched["shipment"]["state"] = ShipmentState.SUSPENDED
    patched["corrections"].append({
        "id": 1, "gate_passed": False,
        "gate_metric": "holdout_worst_pool_mae", "gate_value": 9.9,
    })
    with pytest.raises(Problem) as exc:
        service.resume(SHIPMENT_ID, ACTOR)
    assert exc.value.status == 409

    patched["corrections"][0]["gate_passed"] = True
    resumed = service.resume(SHIPMENT_ID, ACTOR)
    assert resumed["state"] == ShipmentState.OPEN
    assert patched["shipment"]["state"] == ShipmentState.OPEN


def test_events_are_numbered_in_posting_order(patched):
    service.load(SHIPMENT_ID, LoadInput(record_id="r-1", trays=2, event_key="k1"), ACTOR)
    service.deliver(SHIPMENT_ID, LoadInput(record_id="r-1", trays=1, event_key="d1"), ACTOR)
    service.load(SHIPMENT_ID, LoadInput(record_id="r-1", trays=1, event_key="k2"), ACTOR)
    assert [event["seq"] for event in patched["events"]] == [1, 2, 3]
