from db_helpers import get_db
from backend.heatshield_api.db import get_session
from backend.heatshield_api.seed import seed_cooling_centres


def test_seeding_does_not_create_duplicates(app):
    with app.app_context():
        connection = get_db()

        seed_cooling_centres(get_session())
        seed_cooling_centres(get_session())

        count = connection.execute("SELECT COUNT(*) FROM cooling_centres").fetchone()[0]

        assert count == 3
        metadata = [
            tuple(row)
            for row in connection.execute(
                "SELECT area, opens_at_minutes, closes_at_minutes FROM cooling_centres ORDER BY id"
            )
        ]
        assert metadata == [
            ("Bolton", 540, 1080),
            ("Farnworth", 480, 1200),
            ("Horwich", 600, 1020),
        ]


def test_seed_preserves_existing_centre_metadata(app):
    """Repeated seeds must preserve an existing centre's saved metadata and state."""
    with app.app_context():
        connection = get_db()
        connection.execute(
            "INSERT INTO cooling_centres "
            "(name, capacity, is_open, area, opens_at_minutes, closes_at_minutes) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("Cooling Centre A", 4, 0, "Existing District", None, None),
        )
        connection.execute(
            "UPDATE cooling_centres SET address=?,postcode=?,latitude=?,longitude=?,location_source=? "
            "WHERE name=?",
            ("Fictional Hall", "BL3 5AB", 53.5, -2.4, "manual", "Cooling Centre A"),
        )
        connection.commit()
        before = dict(
            connection.execute(
                "SELECT * FROM cooling_centres WHERE name = ?", ("Cooling Centre A",)
            ).fetchone()
        )

        seed_cooling_centres(get_session())
        seed_cooling_centres(get_session())

        after = dict(
            connection.execute(
                "SELECT * FROM cooling_centres WHERE name = ?", ("Cooling Centre A",)
            ).fetchone()
        )
        assert after == before
        assert (
            connection.execute("SELECT COUNT(*) FROM cooling_centres").fetchone()[0]
            == 3
        )


def test_seed_command_creates_centres(app):
    """Check that the Flask command adds sample centres."""

    # Run the command against the temporary test database.
    result = app.test_cli_runner().invoke(args=["seed-centres"])

    assert result.exit_code == 0, result.output

    # Check that the command added three centres.
    with app.app_context():
        count = get_db().execute("SELECT COUNT(*) FROM cooling_centres").fetchone()[0]

    assert count == 3


def test_reseeding_never_restores_or_duplicates_archived_centres(app, client, db_path):
    """A seed name remains reserved by its retained historical centre record."""
    from auth_helpers import staff_headers
    from db_helpers import database_state

    with app.app_context():
        seed_cooling_centres(get_session())
    response = client.delete(
        "/api/centres/3",
        headers=staff_headers(app, "fictional-centre-manager", ["centres:write"]),
    )
    assert response.status_code == 204
    before = database_state(db_path)
    assert before["cooling_centres"][2]["deleted_at"] is not None
    with app.app_context():
        seed_cooling_centres(get_session())
        seed_cooling_centres(get_session())
    assert database_state(db_path) == before
