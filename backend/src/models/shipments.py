"""装车台账的数据访问与按入账先后的事件序号。

并发装车/更正都在同一事务内对 shipment 行加 ``FOR UPDATE`` 锁，
事件序号在锁内单调递增，入账先后即序号先后；重试回执通过
``(shipment_id, event_key)`` 唯一约束去重，不重复计盘。
"""

from uuid import uuid4

from psycopg.types.json import Jsonb

from src.enums import ShipmentEvent, ShipmentState


EVENT_COLUMNS = "id, shipment_id, seq, event_type, event_key, record_id, trays, details, created_at"


def create_shipment(conn, run_id, capacity, actor_id, plan):
    shipment_id = uuid4()
    conn.execute(
        """INSERT INTO shipments(id, run_id, capacity, state, created_by)
        VALUES (%s,%s,%s,%s,%s)""",
        (shipment_id, run_id, capacity, ShipmentState.OPEN, actor_id),
    )
    conn.executemany(
        """INSERT INTO shipment_items(shipment_id, record_id, day, tray_pool,
        suggested_trays, allocated_trays) VALUES (%s,%s,%s,%s,%s,%s)""",
        [
            (
                shipment_id, item["id"], item["day"], item["tray_pool"],
                item["suggested_transfer_trays"], item["allocated_trays"],
            )
            for item in plan["items"]
        ],
    )
    seq = append_event(
        conn, shipment_id, ShipmentEvent.CREATED, actor_id,
        details={"capacity": capacity, "items": len(plan["items"]),
                 "trays_allocated": plan["trays_allocated"]},
    )
    return shipment_id, seq


def lock_shipment(conn, shipment_id):
    return conn.execute(
        "SELECT * FROM shipments WHERE id=%s FOR UPDATE", (shipment_id,),
    ).fetchone()


def get_shipment(conn, shipment_id):
    return conn.execute("SELECT * FROM shipments WHERE id=%s", (shipment_id,)).fetchone()


def next_seq(conn, shipment_id):
    row = conn.execute(
        "SELECT coalesce(max(seq), 0) + 1 AS seq FROM shipment_events WHERE shipment_id=%s",
        (shipment_id,),
    ).fetchone()
    return row["seq"]


def append_event(conn, shipment_id, event_type, actor_id, *, event_key=None,
                 record_id=None, trays=None, details=None):
    seq = next_seq(conn, shipment_id)
    conn.execute(
        """INSERT INTO shipment_events(shipment_id, seq, event_type, event_key,
        record_id, trays, actor_id, details) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (shipment_id, seq, event_type.value, event_key, record_id, trays,
         actor_id, Jsonb(details or {})),
    )
    return seq


def find_event(conn, shipment_id, event_key):
    if event_key is None:
        return None
    return conn.execute(
        f"SELECT {EVENT_COLUMNS} FROM shipment_events WHERE shipment_id=%s AND event_key=%s",
        (shipment_id, event_key),
    ).fetchone()


def get_item(conn, shipment_id, record_id):
    return conn.execute(
        "SELECT * FROM shipment_items WHERE shipment_id=%s AND record_id=%s FOR UPDATE",
        (shipment_id, record_id),
    ).fetchone()


def add_loaded(conn, shipment_id, record_id, trays):
    return conn.execute(
        """UPDATE shipment_items SET loaded_trays = loaded_trays + %s
        WHERE shipment_id=%s AND record_id=%s
        AND loaded_trays + %s <= allocated_trays RETURNING *""",
        (trays, shipment_id, record_id, trays),
    ).fetchone()


def add_delivered(conn, shipment_id, record_id, trays):
    return conn.execute(
        """UPDATE shipment_items SET delivered_trays = delivered_trays + %s
        WHERE shipment_id=%s AND record_id=%s
        AND delivered_trays + %s <= loaded_trays RETURNING *""",
        (trays, shipment_id, record_id, trays),
    ).fetchone()


def set_state(conn, shipment_id, state):
    if state == ShipmentState.CLOSED:
        conn.execute(
            "UPDATE shipments SET state=%s, closed_at=now() WHERE id=%s",
            (state, shipment_id),
        )
    else:
        conn.execute(
            "UPDATE shipments SET state=%s, closed_at=NULL WHERE id=%s",
            (state, shipment_id),
        )


def list_items(conn, shipment_id):
    return conn.execute(
        "SELECT * FROM shipment_items WHERE shipment_id=%s ORDER BY day, tray_pool, record_id",
        (shipment_id,),
    ).fetchall()


def list_events(conn, shipment_id):
    return conn.execute(
        f"SELECT {EVENT_COLUMNS} FROM shipment_events WHERE shipment_id=%s ORDER BY seq",
        (shipment_id,),
    ).fetchall()


def list_corrections(conn, shipment_id):
    return conn.execute(
        "SELECT * FROM corrections WHERE shipment_id=%s ORDER BY id", (shipment_id,),
    ).fetchall()


def latest_correction(conn, shipment_id):
    return conn.execute(
        "SELECT * FROM corrections WHERE shipment_id=%s ORDER BY id DESC LIMIT 1",
        (shipment_id,),
    ).fetchone()


def upsert_correction(conn, shipment_id, payload):
    return conn.execute(
        """INSERT INTO corrections(shipment_id, day, tray_pool, shortage_trays,
        received_trays, signed, vehicle_received_trays, gate_passed, gate_metric,
        gate_value, run_id, actor_id)
        VALUES (%(shipment_id)s,%(day)s,%(tray_pool)s,%(shortage_trays)s,
        %(received_trays)s,%(signed)s,%(vehicle_received_trays)s,%(gate_passed)s,
        %(gate_metric)s,%(gate_value)s,%(run_id)s,%(actor_id)s)
        ON CONFLICT (shipment_id, day, tray_pool) DO UPDATE SET
            shortage_trays=EXCLUDED.shortage_trays,
            received_trays=EXCLUDED.received_trays,
            signed=EXCLUDED.signed,
            vehicle_received_trays=EXCLUDED.vehicle_received_trays,
            gate_passed=EXCLUDED.gate_passed,
            gate_metric=EXCLUDED.gate_metric,
            gate_value=EXCLUDED.gate_value,
            run_id=EXCLUDED.run_id,
            actor_id=EXCLUDED.actor_id,
            created_at=now()
        RETURNING *""",
        {"shipment_id": shipment_id, **payload},
    ).fetchone()
