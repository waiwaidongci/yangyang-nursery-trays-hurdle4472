CREATE TABLE shipments (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    capacity integer NOT NULL CHECK (capacity BETWEEN 0 AND 500),
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','suspended','closed')),
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz
);
CREATE INDEX shipments_state ON shipments (state, created_at);

CREATE TABLE shipment_items (
    shipment_id uuid NOT NULL REFERENCES shipments(id),
    record_id text NOT NULL,
    day integer NOT NULL,
    tray_pool text NOT NULL,
    suggested_trays integer NOT NULL CHECK (suggested_trays >= 0),
    allocated_trays integer NOT NULL CHECK (allocated_trays >= 0),
    loaded_trays integer NOT NULL DEFAULT 0 CHECK (loaded_trays >= 0),
    delivered_trays integer NOT NULL DEFAULT 0
        CHECK (delivered_trays >= 0 AND delivered_trays <= loaded_trays),
    PRIMARY KEY (shipment_id, record_id),
    CHECK (loaded_trays <= allocated_trays)
);
CREATE INDEX shipment_items_shipment ON shipment_items (shipment_id);

CREATE TABLE shipment_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    shipment_id uuid NOT NULL REFERENCES shipments(id),
    seq integer NOT NULL,
    event_type text NOT NULL CHECK (event_type IN
        ('created','loaded','delivered','suspended','resumed','closed')),
    event_key text,
    record_id text,
    trays integer,
    actor_id uuid REFERENCES users(id),
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (shipment_id, seq),
    UNIQUE (shipment_id, event_key)
);
CREATE INDEX shipment_events_shipment ON shipment_events (shipment_id, id);

CREATE TABLE corrections (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    shipment_id uuid NOT NULL REFERENCES shipments(id),
    day integer NOT NULL,
    tray_pool text NOT NULL,
    shortage_trays integer NOT NULL CHECK (shortage_trays BETWEEN 0 AND 300),
    received_trays integer NOT NULL CHECK (received_trays BETWEEN 0 AND 500),
    signed integer NOT NULL CHECK (signed IN (0,1)),
    vehicle_received_trays integer CHECK (vehicle_received_trays BETWEEN 0 AND 1500),
    gate_passed boolean NOT NULL,
    gate_metric text NOT NULL,
    gate_value double precision NOT NULL,
    run_id uuid REFERENCES runs(id),
    actor_id uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (shipment_id, day, tray_pool)
);
CREATE INDEX corrections_shipment ON corrections (shipment_id, day);
