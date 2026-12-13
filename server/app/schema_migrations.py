"""Alembic foundation for a caller-owned empty database."""

from collections.abc import Callable
from pathlib import Path
import sqlite3
import os

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection

from .schema_catalog import (
    ACCESS_POLICY_REVISION, CAMPAIGN_CONTEXT_REVISION, CURRENT_REVISION, HISTORICAL_REVISIONS, INITIAL_REVISION,
    REVISION_CATALOG_SHA256, TOKEN_INSTANCE_STATE_REVISION, SchemaState,
    has_active_campaign_scene, inspect_schema, schema_revision,
)
from .storage_preflight import UPGRADE_STAGING_PREFIX, _entry


def initialize_empty_database(connection: Connection, *, seed: Callable[[Connection], None] | None = None,
                              revision: str = CURRENT_REVISION) -> None:
    """Commit the initial revision atomically on a new, exclusively owned SQLite file."""
    _write_revision(connection, source=SchemaState.EMPTY, seed=seed, revision=revision)


def stamp_alpha_staging(connection: Connection) -> None:
    """Stamp a checked private Alpha copy inside the migration staging namespace."""
    _write_revision(connection, source=SchemaState.ALPHA, revision=INITIAL_REVISION)


def upgrade_beta_staging(connection: Connection, *, active_campaign_id: str | None = None) -> None:
    """The existing offline protocol owns this stopped, fenced private copy."""
    def select_active(conn: Connection, source_revision: str) -> None:
        if source_revision in (CAMPAIGN_CONTEXT_REVISION, TOKEN_INSTANCE_STATE_REVISION, ACCESS_POLICY_REVISION):
            if active_campaign_id is not None:
                raise ValueError("Переход с 0002/0003/0004 сохраняет существующую активную кампанию.")
            if not has_active_campaign_scene(conn.connection.driver_connection):
                raise ValueError("The existing campaign has no valid active scene.")
            return
        ids = conn.exec_driver_sql("SELECT id FROM campaigns ORDER BY id").scalars().all()
        selected = active_campaign_id if active_campaign_id is not None else ids[0] if len(ids) == 1 else None
        if selected is None or selected not in ids:
            raise ValueError("An ambiguous existing campaign requires explicit offline selection.")
        conn.exec_driver_sql("INSERT INTO instance_state (id,active_campaign_id,generation) VALUES (1,?,0)", (selected,))
        conn.exec_driver_sql("UPDATE sessions SET generation=0 WHERE user_id IN (SELECT id FROM users WHERE campaign_id=?)", (selected,))
        if not has_active_campaign_scene(conn.connection.driver_connection):
            raise ValueError("The selected campaign has no valid active scene.")

    _write_revision(connection, source=SchemaState.LEGACY_REVISION,
                    upgrade_hook=select_active, revision=CURRENT_REVISION)


def _write_revision(connection: Connection, *, source: SchemaState,
                    seed: Callable[[Connection], None] | None = None,
                    upgrade_hook: Callable[[Connection, str], None] | None = None,
                    revision: str = CURRENT_REVISION) -> None:
    if connection.dialect.name != "sqlite" or connection.dialect.driver != "pysqlite":
        raise ValueError("The migration foundation requires synchronous SQLite.")
    driver: sqlite3.Connection = connection.connection.driver_connection
    if driver.autocommit != sqlite3.LEGACY_TRANSACTION_CONTROL:
        raise ValueError("The migration foundation requires sqlite3 legacy transaction mode.")
    if connection.in_transaction() or driver.in_transaction:
        raise ValueError("The migration foundation must own its transaction.")

    databases = driver.execute("PRAGMA database_list").fetchall()
    if len(databases) != 1 or databases[0][1] != "main":
        raise ValueError("The migration foundation requires only the main schema.")
    if not databases[0][2]:
        raise ValueError("The migration foundation requires a file-backed SQLite database.")
    if revision not in REVISION_CATALOG_SHA256:
        raise ValueError("Unsupported migration target.")
    if source in (SchemaState.ALPHA, SchemaState.LEGACY_REVISION):
        from .pre_upgrade import FENCE

        staging = Path(databases[0][2]).parent
        if (not staging.parent.name.startswith(UPGRADE_STAGING_PREFIX)
                or not _entry(staging / FENCE, directory=False)):
            raise ValueError("Upgrade requires the fenced private migration staging directory.")
    try:
        journal = driver.execute("PRAGMA main.journal_mode").fetchone()
        synchronous = driver.execute("PRAGMA main.synchronous").fetchone()
    except sqlite3.DatabaseError as exc:
        raise ValueError("The initial revision requires a readable, empty SQLite database.") from exc
    fresh_windows = os.name == "nt" and source is SchemaState.EMPTY and journal == ("persist",) and synchronous == (3,)
    if not fresh_windows and (journal != ("delete",) or synchronous not in {(2,), (3,)}):
        raise ValueError("The migration foundation requires DELETE journal and FULL synchronous or stronger.")

    config = Config()
    config.set_main_option("script_location", str(Path(__file__).with_name("migrations")).replace("%", "%%"))
    config.attributes.update(connection=connection, source_state=source)
    with connection.begin():
        if inspect_schema(driver) is not source:
            raise ValueError(f"The initial revision requires an {source.value} SQLite database.")
        source_revision = None
        if source is SchemaState.LEGACY_REVISION:
            source_revision = schema_revision(driver)
            if source_revision not in HISTORICAL_REVISIONS or revision != CURRENT_REVISION:
                raise ValueError("Only supported historical to current transitions are allowed.")
        # Python sqlite3 legacy transaction mode doesn't BEGIN for DDL.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        if source is SchemaState.ALPHA:
            command.stamp(config, INITIAL_REVISION)
        else:
            command.upgrade(config, revision)
        if upgrade_hook is not None and source_revision is not None:
            upgrade_hook(connection, source_revision)
        if seed is not None:
            seed(connection)
        expected_state = SchemaState.CURRENT if revision == CURRENT_REVISION else SchemaState.LEGACY_REVISION
        if inspect_schema(driver) is not expected_state or schema_revision(driver) != revision:
            raise ValueError("The initial SQLite revision failed validation.")
