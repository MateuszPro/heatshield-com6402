"""Exercise the simulator against independent, temporary SQLite records."""

from contextlib import closing
import sqlite3
from dataclasses import replace

import pytest
from sqlalchemy import event, text

from auth_helpers import staff_headers
from backend.heatshield_api.db import get_engine, get_session, transaction
from backend.heatshield_api.errors import ApplicationError
from backend.heatshield_api.services import closure_impact_service as service
from db_helpers import database_state


@pytest.fixture
def scenario(db_path, app, authorised_client, valid_payload):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.executemany(
            "INSERT INTO cooling_centres(id,name,is_open,capacity) VALUES(?,?,?,?)",
            [
                (1, "Fictional source", 1, 6),
                (2, "Fictional destination", 1, 2),
                (3, "Full centre", 1, 0),
                (4, "Closed centre", 0, 3),
            ],
        )
        db.execute(
            "UPDATE cooling_centres SET latitude=0,longitude=0,location_source='manual' WHERE id=2"
        )
    bookings = []
    for priority, centre_id in [("urgent", 1), ("high", 1), ("medium", 1), ("low", 2)]:
        request = authorised_client.post(
            "/api/requests", json={**valid_payload, "priority": priority}
        )
        assert request.status_code == 201
        response = authorised_client.post(
            "/api/bookings",
            json={"request_id": request.json["id"], "centre_id": centre_id},
        )
        assert response.status_code == 201
        bookings.append(response.json)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE bookings SET needs_reassignment=1 WHERE centre_id=2")
        db.execute(
            "UPDATE support_requests SET postcode='BL3 5AB',latitude=0,longitude=0.0001 WHERE priority='high'"
        )
    return bookings


def run_simulation(app):
    with app.app_context():
        return service.ClosureImpactService().simulate(1)


def test_snapshot_reconciles_flagged_occupancy_and_keeps_records_unchanged(
    app, db_path, scenario
):
    before = database_state(db_path)
    result = run_simulation(app)
    assert result["mode"] == "prospective_closure"
    assert result["impact"] == {
        "affected": 3,
        "eligible": 3,
        "ineligible": 0,
        "has_open_alternative": True,
        "available_places": 1,
    }
    assert [row["id"] for row in result["destinations"]] == [2]
    assert [row["booking_id"] for row in result["bookings"]] == [
        b["id"] for b in scenario[:3]
    ]
    for plan in result["plans"].values():
        assert [row["reason"] for row in plan["outcomes"]] == [
            "recommended",
            "insufficient_capacity",
            "insufficient_capacity",
        ]
        assert plan["outcomes"][0]["distance_state"] == "resident_missing"
        assert plan["outcomes"][0]["approx_distance_m"] is None
        assert plan["projections"] == [
            {
                "centre_id": 2,
                "incoming": 1,
                "projected_active": 2,
                "projected_available": 0,
            }
        ]
    assert database_state(db_path) == before


def test_existing_closure_defensive_records_and_short_distance(app, db_path, scenario):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE cooling_centres SET is_open=0 WHERE id=1")
        db.execute(
            "UPDATE bookings SET needs_reassignment=1 WHERE id=?", (scenario[1]["id"],)
        )
        db.execute(
            "UPDATE support_requests SET deleted_at='2026-05-01' WHERE id=?",
            (scenario[2]["request_id"],),
        )
    before = database_state(db_path)
    result = run_simulation(app)
    assert result["mode"] == "existing_closure"
    assert [row["ineligibility"] for row in result["bookings"]] == [
        "not_flagged",
        None,
        "request_unavailable",
    ]
    assert result["bookings"][2]["priority"] is None
    for plan in result["plans"].values():
        assert plan["outcomes"][1]["distance_state"] == "known"
        assert (
            plan["outcomes"][1]["approx_distance_m"]
            == plan["approx_known_total_m"]
            == 0
        )
    assert database_state(db_path) == before


def test_writer_between_queries_sees_one_snapshot_and_solver_runs_outside_it(
    app, db_path, scenario, monkeypatch
):
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
    statements = []
    interleaved = []
    original = service.optimise

    def record(connection, cursor, statement, params, ctx, many):
        statements.append(statement.strip().upper())
        if (
            statement.startswith("SELECT")
            and "FROM cooling_centres" in statement
            and not interleaved
        ):
            with closing(sqlite3.connect(db_path)) as writer, writer:
                writer.execute("UPDATE cooling_centres SET capacity=3 WHERE id=2")
                writer.execute(
                    "UPDATE support_requests SET priority='low' WHERE priority='urgent'"
                )
            interleaved.append(True)

    def checked_optimise(*args, **kwargs):
        assert not get_session().in_transaction()
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "optimise", checked_optimise)
    with app.app_context():
        engine = get_engine()
        event.listen(engine, "after_cursor_execute", record)
        try:
            old = service.ClosureImpactService().simulate(1)
        finally:
            event.remove(engine, "after_cursor_execute", record)
    assert interleaved and statements.count("BEGIN") == 1
    assert all(s.startswith(("SELECT", "BEGIN", "PRAGMA")) for s in statements)
    assert sum(s.startswith("SELECT") for s in statements) <= 5
    new = run_simulation(app)
    assert (old["impact"]["available_places"], old["bookings"][0]["priority"]) == (
        1,
        "urgent",
    )
    assert (new["impact"]["available_places"], new["bookings"][0]["priority"]) == (
        2,
        "low",
    )


@pytest.mark.parametrize(
    ("guard", "maximum"),
    [
        ("MAX_AFFECTED", 2),
        ("MAX_DESTINATIONS", 0),
        ("MAX_PAIRS", 2),
        ("MAX_EDGE_INSPECTIONS", 27),
    ],
)
def test_all_guards_reject_before_distances_without_partial_results(
    app, db_path, scenario, monkeypatch, guard, maximum
):
    before = database_state(db_path)
    monkeypatch.setattr(service, guard, maximum)
    monkeypatch.setattr(
        service,
        "coordinates_for_requests",
        lambda *_: pytest.fail("oversize problem loaded positions"),
    )
    with pytest.raises(ApplicationError) as raised:
        run_simulation(app)
    assert (raised.value.code, raised.value.http_status) == (
        "simulation_limit_exceeded",
        409,
    )
    assert database_state(db_path) == before


@pytest.mark.parametrize(
    ("open_alternative", "reason"),
    [(False, "no_feasible_destination"), (True, "insufficient_capacity")],
)
def test_zero_spare_capacity_explains_every_eligible_booking(
    app, db_path, scenario, open_alternative, reason
):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE cooling_centres SET capacity=1 WHERE id=2")
        db.execute(
            "UPDATE cooling_centres SET is_open=? WHERE id IN (2,3)",
            (open_alternative,),
        )
    result = run_simulation(app)
    assert result["impact"]["has_open_alternative"] is open_alternative
    assert result["destinations"] == []
    for plan in result["plans"].values():
        assert plan["allocated"] == 0
        assert all(row["reason"] == reason for row in plan["outcomes"])
    graph = result["plans"]["ssap_v1"]["graph"]
    assert all(value == 0 for value in graph.values())


def test_no_affected_uses_python_sums_for_large_capacities(app, db_path, scenario):
    maximum = 2**63 - 1
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE bookings SET status='cancelled'")
        db.execute(
            "UPDATE cooling_centres SET capacity=? WHERE id IN (2,3)", (maximum,)
        )
    result = run_simulation(app)
    assert result["impact"]["affected"] == 0
    assert result["impact"]["available_places"] == maximum * 2
    assert all(p["outcomes"] == [] for p in result["plans"].values())


def test_public_total_is_rounded_independently_after_summing_known_metres(
    app, db_path, scenario
):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE cooling_centres SET capacity=4 WHERE id=2")
        # Each known distance is approximately 44 m; their independent public
        # bands are both zero while their aggregate lies in the 100 m band.
        db.execute(
            "UPDATE support_requests SET postcode='BL3 5AB',latitude=0,longitude=0.0004 WHERE priority IN ('urgent','high')"
        )
    result = run_simulation(app)
    for plan in result["plans"].values():
        assert plan["known_count"] == 2 and plan["unknown_count"] == 1
        assert [r["approx_distance_m"] for r in plan["outcomes"]] == [0, 0, None]
        assert plan["approx_known_total_m"] == 100


def test_historical_labels_are_bounded_and_displayable(app, db_path, scenario):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE cooling_centres SET name=? WHERE id=1", ("x" * 9000,))
        db.execute("UPDATE cooling_centres SET name=? WHERE id=2", ("\t",))
    result = run_simulation(app)
    assert result["source"]["name"] == "Centre #1"
    assert result["destinations"][0]["name"] == "Centre #2"


def test_invalid_solver_result_fails_independent_reconciliation(
    app, db_path, scenario, monkeypatch
):
    original = service.optimise

    def duplicate_booking(*args, **kwargs):
        plan = original(*args, **kwargs)
        return replace(plan, assignments=plan.assignments * 2)

    before = database_state(db_path)
    monkeypatch.setattr(service, "optimise", duplicate_booking)
    with pytest.raises(RuntimeError, match="reconciliation"):
        run_simulation(app)
    assert database_state(db_path) == before


def test_real_affected_and_occupancy_queries_use_active_index_with_history(
    app, db_path, scenario
):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.executemany(
            "INSERT INTO bookings(request_id,centre_id,status,created_at,updated_at) "
            "VALUES(?,?,'cancelled','2026-01-01','2026-01-01')",
            ((scenario[0]["request_id"], 1 + i % 2) for i in range(4096)),
        )
        db.execute("ANALYZE")
    plans = []

    def capture(connection, cursor, statement, params, context, many):
        if statement.startswith("SELECT") and "bookings" in statement:
            steps = connection.connection.driver_connection.execute(
                "EXPLAIN QUERY PLAN " + statement, params
            )
            plans.append([detail for _, _, _, detail in steps])

    with app.app_context():
        engine = get_engine()
        event.listen(engine, "before_cursor_execute", capture)
        try:
            result = service.ClosureImpactService().simulate(1)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
    assert len(plans) == 2
    assert all(
        any("idx_bookings_active_centre" in step for step in steps) for steps in plans
    )
    assert result["impact"]["affected"] == 3
    assert result["destinations"][0]["active"] == 1
    assert result["impact"]["available_places"] == 1


@pytest.mark.parametrize("exit_kind", ["complete", "interrupt", "exception"])
def test_read_guards_restore_timeout_and_remove_progress_callback_on_every_exit(
    app, exit_kind
):
    query = text(
        "WITH RECURSIVE n(v) AS (SELECT 1 UNION ALL SELECT v+1 FROM n WHERE v<1000) SELECT MAX(v) FROM n"
    )
    with app.app_context():
        session = get_session()
        with transaction(session, write=False):
            raw = session.connection().connection.driver_connection
            raw.execute("PRAGMA busy_timeout=678")
            if exit_kind == "interrupt":
                with pytest.raises(ApplicationError) as interrupted:
                    with service._bounded_reads(session, 0):
                        session.scalar(query)
                assert interrupted.value.code == "simulation_timeout"
            elif exit_kind == "exception":
                with pytest.raises(ValueError):
                    with service._bounded_reads(session, 0):
                        raise ValueError("fictional read failure")
            else:
                with service._bounded_reads(session, float("inf")):
                    assert raw.execute("PRAGMA busy_timeout").fetchone() == (250,)
                    assert session.scalar(query) == 1000
            assert raw.execute("PRAGMA busy_timeout").fetchone() == (678,)
            assert session.scalar(query) == 1000


def test_guard_rejects_busy_and_releases_after_deadline_or_nested_transaction(
    app, db_path, scenario, monkeypatch
):
    before = database_state(db_path)
    with service._SLOT, pytest.raises(ApplicationError) as busy:
        run_simulation(app)
    assert busy.value.code == "simulation_busy"
    with monkeypatch.context() as changed:
        changed.setattr(service, "WORK_SECONDS", 0)
        with pytest.raises(ApplicationError) as timed_out:
            run_simulation(app)
        assert timed_out.value.code == "simulation_timeout"
    with app.app_context():
        session = get_session()
        with (
            transaction(session, write=False),
            pytest.raises(RuntimeError, match="free connection/session"),
        ):
            service.ClosureImpactService().simulate(1)
            pytest.fail("the simulator adopted a caller-owned transaction")
    assert run_simulation(app)["impact"]["affected"] == 3
    assert database_state(db_path) == before


def test_simulation_source_errors_are_distinct(app, db_path, scenario):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "UPDATE cooling_centres SET is_open=0,deleted_at='2026-01-01T00:00:00.000Z' WHERE id=4"
        )
    with app.app_context():
        for identifier, code in [(4, "centre_archived"), (99, "centre_not_found")]:
            with pytest.raises(ApplicationError) as error:
                service.ClosureImpactService().simulate(identifier)
            assert error.value.code == code


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("fill", "centre_full"),
        ("close", "centre_closed"),
        ("archive", "centre_closed"),
        ("cancel", "invalid_reassignment"),
        ("move", "invalid_reassignment"),
        ("resolve", "request_not_bookable"),
        ("recategorise", "request_not_cooling_space"),
        ("delete", "request_not_found"),
    ],
)
def test_manual_reassignment_after_simulation_rechecks_live_state(
    app, db_path, scenario, authorised_client, valid_payload, change, expected
):
    api = authorised_client
    assert api.post("/api/centres/1/close").status_code == 200
    recommendation = run_simulation(app)["plans"]["ssap_v1"]["outcomes"][0]
    booking_id = recommendation["booking_id"]
    destination = recommendation["destination_id"]
    move_url = f"/api/bookings/{booking_id}/reassign"
    move = {"new_centre_id": destination}
    assert (booking_id, destination) == (scenario[0]["id"], 2)
    if change == "fill":
        new_request = api.post("/api/requests", json=valid_payload).json
        assert (
            api.post(
                "/api/bookings",
                json={"request_id": new_request["id"], "centre_id": destination},
            ).status_code
            == 201
        )
    elif change in ("close", "archive"):
        assert api.post(f"/api/centres/{destination}/close").status_code == 200
        if change == "archive":
            assert (
                api.patch(
                    f"/api/bookings/{scenario[3]['id']}", json={"status": "cancelled"}
                ).status_code
                == 200
            )
            manager = staff_headers(app, "fictional-manager", ["centres:write"])
            assert (
                api.delete(f"/api/centres/{destination}", headers=manager).status_code
                == 204
            )
    elif change == "cancel":
        assert (
            api.patch(
                f"/api/bookings/{booking_id}", json={"status": "cancelled"}
            ).status_code
            == 200
        )
    elif change == "move":
        assert api.post(move_url, json=move).status_code == 200
    else:
        # Normal request mutations guard these transitions while a booking is active.
        # Exercise the booking service's defensive checks on a stale historical record.
        changes = {
            "resolve": "UPDATE support_requests SET status='resolved' WHERE id=?",
            "recategorise": "UPDATE support_requests SET category='welfare_visit' WHERE id=?",
            "delete": "UPDATE support_requests SET deleted_at='2026-01-01' WHERE id=?",
        }
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute(changes[change], (scenario[0]["request_id"],))
    before_attempt = database_state(db_path)
    failed = api.post(move_url, json=move)
    assert failed.status_code in (404, 409) and failed.json["error"]["code"] == expected
    assert database_state(db_path) == before_attempt


def test_later_closure_episode_and_changed_location_can_leave_move_valid(
    app, db_path, scenario, authorised_client
):
    api = authorised_client
    manager = staff_headers(app, "fictional-manager", ["centres:write"])
    assert api.post("/api/centres/1/close").status_code == 200
    old = run_simulation(app)["plans"]["ssap_v1"]["outcomes"][0]
    assert old["destination_id"] == 2
    assert api.post("/api/centres/1/reopen", headers=manager).status_code == 200
    reopened = run_simulation(app)
    assert reopened["mode"] == "prospective_closure"
    assert all(not booking["flagged"] for booking in reopened["bookings"])
    move = f"/api/bookings/{old['booking_id']}/reassign"
    refused = api.post(move, json={"new_centre_id": old["destination_id"]})
    assert (
        refused.status_code == 409
        and refused.json["error"]["code"] == "invalid_reassignment"
    )
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE cooling_centres SET capacity=1 WHERE id=3")
        db.execute(
            "UPDATE support_requests SET priority='medium',postcode='BL3 5AB',latitude=1,longitude=1 WHERE id=?",
            (scenario[0]["request_id"],),
        )
        db.execute("UPDATE cooling_centres SET longitude=1 WHERE id=2")
    assert api.post("/api/centres/1/close").status_code == 200
    assert api.post(move, json={"new_centre_id": 3}).status_code == 200
    assert api.post("/api/centres/3/close").status_code == 200
    # A fresh manual choice may match the old destination in a different closure episode.
    result = api.post(move, json={"new_centre_id": old["destination_id"]})
    assert result.status_code == 200
    assert result.json["centre_id"] == 2 and result.json["needs_reassignment"] is False
