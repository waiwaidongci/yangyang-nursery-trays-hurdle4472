"""装车批次、送达回执、晚到更正与按车回读的业务流程。"""

from src.database import pool
from src.domain import handoff as allocation_domain
from src.domain import ledger
from src.domain.contract import Parameters
from src.enums import ShipmentEvent, ShipmentState, Verdict
from src.errors import Problem
from src.models import audit, datasets, reviews, runs, shipments as model


def _gate_basis(run):
    report = run["report"]
    return {
        "rule": report["handoff"],
        "metrics": report["metrics"],
        "diagnostics": {
            key: report["diagnostics"][key]
            for key in ("censored_rows", "unsigned_days", "imputation",
                        "rated_from_day", "rated_through_day", "reserve_probability")
            if key in report["diagnostics"]
        },
        "dataset_sha256": report["dataset_sha256"],
    }


def create(shipment_input, actor_id):
    run_id = shipment_input.run_id
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
        if review is None or review["verdict"] != Verdict.APPROVE:
            raise Problem(409, "release_not_approved", "Shipments require an approved run.")
        run = runs.retrieve(conn, run_id)
        dataset = datasets.retrieve(conn, run["dataset_id"])
        plan = allocation_domain.plan(
            run["report"]["artifact"]["records"], shipment_input.capacity
        )
        shipment_id, seq = model.create_shipment(
            conn, run_id, shipment_input.capacity, actor_id, plan
        )
        audit.record(conn, actor_id, "shipment.created", shipment_id,
                     {"capacity": shipment_input.capacity, "seq": seq})
    return {"shipment_id": shipment_id, **plan, "state": ShipmentState.OPEN}


def _locked_shipment(conn, shipment_id):
    shipment = model.lock_shipment(conn, shipment_id)
    if shipment is None:
        raise Problem(404, "shipment_missing", "Shipment was not found.")
    return shipment


def _replay_or_conflict(conn, shipment_id, event_key, record_id, trays):
    existing = model.find_event(conn, shipment_id, event_key)
    if existing is None:
        return None
    if existing["record_id"] != record_id or existing["trays"] != trays:
        raise Problem(409, "event_key_conflict",
                      "The idempotency key already identifies a different receipt.")
    return existing


def load(shipment_id, data, actor_id):
    with pool.connection() as conn:
        shipment = _locked_shipment(conn, shipment_id)
        replay = _replay_or_conflict(
            conn, shipment_id, data.event_key, data.record_id, data.trays
        )
        if replay is not None:
            return {"shipment_id": shipment_id, "replayed": True, "event": _event_view(replay)}
        try:
            ledger.ensure_open_for_load(shipment["state"])
            item = model.get_item(conn, shipment_id, data.record_id)
            ledger.check_load(item, data.trays)
        except ledger.LedgerError as error:
            raise Problem(422, "shipment_load_rejected", str(error)) from None
        updated = model.add_loaded(conn, shipment_id, data.record_id, data.trays)
        if updated is None:
            raise Problem(422, "shipment_load_rejected", "Allocated trays were exhausted concurrently.")
        seq = model.append_event(
            conn, shipment_id, ShipmentEvent.LOADED, actor_id,
            event_key=data.event_key, record_id=data.record_id, trays=data.trays,
        )
        audit.record(conn, actor_id, "shipment.loaded", shipment_id,
                     {"record_id": data.record_id, "trays": data.trays, "seq": seq})
        return {"shipment_id": shipment_id, "replayed": False,
                "event": {"seq": seq, "event_type": ShipmentEvent.LOADED.value,
                          "record_id": data.record_id, "trays": data.trays},
                "loaded_trays": updated["loaded_trays"],
                "allocated_trays": updated["allocated_trays"]}


def deliver(shipment_id, data, actor_id):
    with pool.connection() as conn:
        shipment = _locked_shipment(conn, shipment_id)
        replay = _replay_or_conflict(
            conn, shipment_id, data.event_key, data.record_id, data.trays
        )
        if replay is not None:
            return {"shipment_id": shipment_id, "replayed": True, "event": _event_view(replay)}
        # 已装车照送：暂停或开放都允许送达，只有已封车批次拒绝。
        try:
            ledger.ensure_not_closed(shipment["state"])
            item = model.get_item(conn, shipment_id, data.record_id)
            ledger.check_deliver(item, data.trays)
        except ledger.LedgerError as error:
            raise Problem(422, "shipment_delivery_rejected", str(error)) from None
        updated = model.add_delivered(conn, shipment_id, data.record_id, data.trays)
        if updated is None:
            raise Problem(422, "shipment_delivery_rejected",
                          "Loaded trays were consumed by a concurrent receipt.")
        seq = model.append_event(
            conn, shipment_id, ShipmentEvent.DELIVERED, actor_id,
            event_key=data.event_key, record_id=data.record_id, trays=data.trays,
        )
        audit.record(conn, actor_id, "shipment.delivered", shipment_id,
                     {"record_id": data.record_id, "trays": data.trays, "seq": seq})
        return {"shipment_id": shipment_id, "replayed": False,
                "event": {"seq": seq, "event_type": ShipmentEvent.DELIVERED.value,
                          "record_id": data.record_id, "trays": data.trays},
                "delivered_trays": updated["delivered_trays"],
                "loaded_trays": updated["loaded_trays"]}


def correct(shipment_id, data, actor_id):
    with pool.connection() as conn:
        shipment = _locked_shipment(conn, shipment_id)
        try:
            ledger.ensure_not_closed(shipment["state"])
        except ledger.LedgerError as error:
            raise Problem(422, "shipment_correction_rejected", str(error)) from None
        run = runs.retrieve(conn, shipment["run_id"])
        dataset = datasets.retrieve(conn, run["dataset_id"])
        prior = model.list_corrections(conn, shipment_id)
        parameters = Parameters.model_validate(run["parameters"])
        candidate = data.model_dump(exclude_none=False)
        try:
            revalidation = ledger.revalidate(
                dataset["rows"], [*prior, candidate], parameters
            )
        except ledger.LedgerError as error:
            raise Problem(422, "correction_revalidation_failed", str(error)) from None
        saved = model.upsert_correction(conn, shipment_id, {
            **candidate,
            "gate_passed": revalidation["gate_passed"],
            "gate_metric": revalidation["gate_metric"],
            "gate_value": revalidation["gate_value"],
            "run_id": shipment["run_id"],
            "actor_id": actor_id,
        })
        if not revalidation["gate_passed"] and shipment["state"] == ShipmentState.OPEN:
            model.set_state(conn, shipment_id, ShipmentState.SUSPENDED)
            model.append_event(
                conn, shipment_id, ShipmentEvent.SUSPENDED, actor_id,
                details={"gate_metric": revalidation["gate_metric"],
                         "gate_value": revalidation["gate_value"],
                         "threshold": revalidation["threshold"]},
            )
        audit.record(conn, actor_id, "shipment.corrected", shipment_id,
                     {"day": data.day, "tray_pool": data.tray_pool,
                      "gate_passed": revalidation["gate_passed"]})
        return {"shipment_id": shipment_id, "state": _current_state(conn, shipment_id),
                "correction": _correction_view(saved), "revalidation": revalidation}


def resume(shipment_id, actor_id):
    with pool.connection() as conn:
        shipment = _locked_shipment(conn, shipment_id)
        if shipment["state"] != ShipmentState.SUSPENDED:
            raise Problem(409, "shipment_not_suspended",
                          "Only suspended shipments can be resumed.")
        latest = model.latest_correction(conn, shipment_id)
        if latest is None or not latest["gate_passed"]:
            raise Problem(409, "gate_not_met",
                          "Revalidation still exceeds the handoff threshold; loading stays held.")
        model.set_state(conn, shipment_id, ShipmentState.OPEN)
        seq = model.append_event(
            conn, shipment_id, ShipmentEvent.RESUMED, actor_id,
            details={"gate_metric": latest["gate_metric"], "gate_value": latest["gate_value"]},
        )
        audit.record(conn, actor_id, "shipment.resumed", shipment_id, {"seq": seq})
        return {"shipment_id": shipment_id, "state": ShipmentState.OPEN, "seq": seq}


def close(shipment_id, actor_id):
    with pool.connection() as conn:
        shipment = _locked_shipment(conn, shipment_id)
        try:
            ledger.ensure_not_closed(shipment["state"])
        except ledger.LedgerError as error:
            raise Problem(422, "shipment_close_rejected", str(error)) from None
        model.set_state(conn, shipment_id, ShipmentState.CLOSED)
        seq = model.append_event(conn, shipment_id, ShipmentEvent.CLOSED, actor_id)
        audit.record(conn, actor_id, "shipment.closed", shipment_id, {"seq": seq})
        return {"shipment_id": shipment_id, "state": ShipmentState.CLOSED, "seq": seq}


def readback(shipment_id):
    with pool.connection() as conn:
        shipment = model.get_shipment(conn, shipment_id)
        if shipment is None:
            raise Problem(404, "shipment_missing", "Shipment was not found.")
        run = runs.retrieve(conn, shipment["run_id"])
        items = model.list_items(conn, shipment_id)
        events = model.list_events(conn, shipment_id)
        corrections = model.list_corrections(conn, shipment_id)
        return ledger.readback(shipment, items, events, corrections, _gate_basis(run))


def _current_state(conn, shipment_id):
    return model.get_shipment(conn, shipment_id)["state"]


def _event_view(event):
    return {
        "seq": event["seq"], "event_type": event["event_type"],
        "event_key": event["event_key"], "record_id": event["record_id"],
        "trays": event["trays"],
    }


def _correction_view(correction):
    return {
        "day": correction["day"], "tray_pool": correction["tray_pool"],
        "shortage_trays": correction["shortage_trays"],
        "received_trays": correction["received_trays"],
        "signed": correction["signed"],
        "vehicle_received_trays": correction["vehicle_received_trays"],
        "gate_passed": correction["gate_passed"],
        "gate_metric": correction["gate_metric"],
        "gate_value": correction["gate_value"],
    }
