from backend.heatshield_api.db import get_db
from backend.heatshield_api.seed import seed_cooling_centres


def test_seeding_does_not_create_duplicates(app):
    with app.app_context():
        connection = get_db()

        seed_cooling_centres(connection)
        seed_cooling_centres(connection)

        count = connection.execute(
            "SELECT COUNT(*) FROM cooling_centres"
        ).fetchone()[0]

        assert count == 3

def test_seed_command_creates_centres(app):
    """Check that the Flask command adds sample centres."""

    # Run the command against the temporary test database.
    result = app.test_cli_runner().invoke(args=["seed-centres"])

    assert result.exit_code == 0, result.output

    # Check that the command added three centres.
    with app.app_context():
        count = get_db().execute(
            "SELECT COUNT(*) FROM cooling_centres"
        ).fetchone()[0]

    assert count == 3