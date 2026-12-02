"""Isolated unit tests for pipeline transformation and validation tasks (Stage 3)."""

from __future__ import annotations

from datetime import date

from data.pipelines.tasks import optional_integrity_check, transform_weekly_kpis


def make_event(
    dedup_key: str,
    event_type: str,
    office: str = "valencia",
    programme_id: str = "prog-1",
    total_cost: float | None = 100.0,
    unit_cost: float | None = None,
    quantity: int | None = None,
    currency: str = "EUR",
) -> dict:
    """Build a synthetic telemetry event matching the Nexova telemetry_events schema."""
    tags: dict = {
        "eventId": dedup_key,
        "office": office,
        "programme_id": programme_id,
        "currency": currency,
    }
    if total_cost is not None:
        tags["total_cost"] = total_cost
    if unit_cost is not None:
        tags["unit_cost"] = unit_cost
    if quantity is not None:
        tags["quantity"] = quantity

    return {
        "dedup_key": dedup_key,
        "event_type": event_type,
        "timestamp": "2026-11-20T12:00:00Z",
        "tags": tags,
    }


def test_transform_calculates_hand_verified_kpis_and_isolates_currencies():
    """Verify hand-calculated KPIs per (office, programme_id, week_start) and EUR/USD isolation."""
    window_start = date(2026, 11, 16)
    raw_events = [
        # Valencia: inbound 250.50 (total_cost) + inbound 40 * 3 = 120.0 -> 370.50 EUR
        make_event("ev1", "inbound_order_created", office="valencia", programme_id="ai-core", total_cost=250.50, currency="EUR"),
        make_event("ev2", "inbound_order_created", office="valencia", programme_id="ai-core", total_cost=None, unit_cost=40.0, quantity=3, currency="EUR"),
        make_event("ev3", "outbound_order_created", office="valencia", programme_id="ai-core", total_cost=None, currency="EUR"),
        make_event("ev4", "stock_threshold_triggered", office="valencia", programme_id="ai-core", total_cost=None, currency="EUR"),
        make_event("ev5", "kit_cost_variance_detected", office="valencia", programme_id="ai-core", total_cost=None, currency="EUR"),
        # Miami: separate currency USD
        make_event("ev6", "inbound_order_created", office="miami", programme_id="b2b-sales", total_cost=600.0, currency="USD"),
        make_event("ev7", "outbound_order_created", office="miami", programme_id="b2b-sales", total_cost=None, currency="USD"),
    ]

    aggregates = transform_weekly_kpis.fn(raw_events=raw_events, window_start=window_start)
    assert len(aggregates) == 2

    valencia = next(r for r in aggregates if r["office"] == "valencia")
    assert valencia["programme_id"] == "ai-core"
    assert valencia["week_start"] == window_start
    assert valencia["currency"] == "EUR"
    assert valencia["total_material_cost"] == 370.50
    assert valencia["kits_delivered_count"] == 1
    assert valencia["shortage_events_count"] == 1
    assert valencia["cost_variance_events_count"] == 1

    miami = next(r for r in aggregates if r["office"] == "miami")
    assert miami["currency"] == "USD"
    assert miami["total_material_cost"] == 600.0
    assert miami["kits_delivered_count"] == 1


def test_transform_deduplication_prevents_inflated_kpis():
    """Duplicate events with the same stable dedup_key must only be counted once."""
    window_start = date(2026, 11, 16)
    raw_events = [
        make_event("dup-1", "inbound_order_created", total_cost=150.0),
        make_event("dup-1", "inbound_order_created", total_cost=150.0),
        make_event("dup-2", "outbound_order_created", total_cost=None),
        make_event("dup-2", "outbound_order_created", total_cost=None),
    ]

    aggregates = transform_weekly_kpis.fn(raw_events=raw_events, window_start=window_start)
    assert len(aggregates) == 1
    row = aggregates[0]
    assert row["total_material_cost"] == 150.0
    assert row["kits_delivered_count"] == 1


def test_transform_defensive_rejection_of_malformed_events():
    """Invalid or incomplete events must be safely discarded without corrupting KPI aggregates."""
    window_start = date(2026, 11, 16)
    raw_events = [
        {"event_type": "inbound_order_created"},  # missing tags/office/programme_id
        {"dedup_key": "bad-office", "event_type": "outbound_order_created", "tags": {"office": "madrid", "programme_id": "p1"}},
        {"dedup_key": "missing-prog", "event_type": "outbound_order_created", "tags": {"office": "valencia"}},
        {"dedup_key": "bad-cost", "event_type": "inbound_order_created", "tags": {"office": "valencia", "programme_id": "p1", "total_cost": "not-a-number"}},
        {"dedup_key": "neg-cost", "event_type": "inbound_order_created", "tags": {"office": "valencia", "programme_id": "p1", "total_cost": -50.0}},
    ]

    aggregates = transform_weekly_kpis.fn(raw_events=raw_events, window_start=window_start)
    assert len(aggregates) == 1
    assert aggregates[0]["office"] == "valencia"
    assert aggregates[0]["programme_id"] == "p1"
    assert aggregates[0]["total_material_cost"] == 0.0


def test_optional_integrity_check_flags_high_cost_warning():
    """Optional integrity task emits warning when material cost exceeds threshold."""
    result = optional_integrity_check.fn(
        aggregates=[
            {
                "office": "valencia",
                "programme_id": "ai-core",
                "total_material_cost": 600_000.0,
                "currency": "EUR",
            }
        ],
        simulate_failure=False,
    )
    assert result["status"] == "PASSED_WITH_WARNINGS"
    assert result["checked_rows"] == 1
    assert len(result["warnings"]) == 1
