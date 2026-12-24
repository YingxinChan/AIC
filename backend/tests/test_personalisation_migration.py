from pathlib import Path
import runpy

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa


def test_preference_migration_preserves_existing_rows_and_cascades():
    path = Path(__file__).resolve().parents[1] / "alembic/versions/6b92ec473dfa_add_personalisation.py"
    migration = runpy.run_path(str(path))
    with sa.create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        for table in ("users", "trips", "activities"):
            conn.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql(f"INSERT INTO {table} VALUES (1)")

        with Operations.context(MigrationContext.configure(conn)):
            migration["upgrade"]()
            assert conn.exec_driver_sql("SELECT preferences FROM trips").one() == (None,)
            assert conn.exec_driver_sql(
                "SELECT original_categories, alternate_categories FROM activities"
            ).one() == (None, None)
            conn.exec_driver_sql(
                "INSERT INTO user_preferences (user_id, interests, environment_preference) "
                "VALUES (1, '[]', 'balanced')"
            )
            conn.exec_driver_sql("DELETE FROM users WHERE id=1")
            assert conn.exec_driver_sql("SELECT count(*) FROM user_preferences").scalar_one() == 0
            migration["downgrade"]()

        assert not sa.inspect(conn).has_table("user_preferences")
        for table in ("trips", "activities"):
            assert conn.exec_driver_sql(f"SELECT * FROM {table}").one() == (1,)
