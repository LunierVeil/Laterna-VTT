"""SQLite schema identity shared by the PB-07 gate and the migration foundation."""

from enum import StrEnum
import hashlib
import json
import sqlite3

INITIAL_REVISION = "0001_alpha_baseline"
CAMPAIGN_CONTEXT_REVISION = "0002_campaign_context"
TOKEN_INSTANCE_STATE_REVISION = "0003_token_instance_state"
ACCESS_POLICY_REVISION = "0004_access_policy"
CURRENT_REVISION = "0005_persisted_lighting"
ALPHA_CATALOG_SHA256 = "9ad6459f345338d3cb76f5720090000b2f56bf2d1f439cfb53513d5979700c4b"
CAMPAIGN_CONTEXT_CATALOG_SHA256 = "347606fe288e231b5e14a6ce212b3db75b9c7fd2bd47ee4575a4b6dd337be7a2"
TOKEN_INSTANCE_STATE_CATALOG_SHA256 = "6cb28c2b13132efbf420622fa4a51ffab482694e4cb3aac395fa291c4bc8e439"
ACCESS_POLICY_CATALOG_SHA256 = "e6f33c04464cd3792e978ace0f39b60bbb49d9b9ab822e61571cf04896ba6aa1"
CURRENT_CATALOG_SHA256 = "3580a6a3d5b51d2406958f16e8c65b93cf98c887c2641592d32351776dd4cfb1"
REVISION_CATALOG_SHA256 = {
    INITIAL_REVISION: ALPHA_CATALOG_SHA256,
    CAMPAIGN_CONTEXT_REVISION: CAMPAIGN_CONTEXT_CATALOG_SHA256,
    TOKEN_INSTANCE_STATE_REVISION: TOKEN_INSTANCE_STATE_CATALOG_SHA256,
    ACCESS_POLICY_REVISION: ACCESS_POLICY_CATALOG_SHA256,
    CURRENT_REVISION: CURRENT_CATALOG_SHA256,
}
HISTORICAL_REVISIONS = frozenset({
    INITIAL_REVISION,
    CAMPAIGN_CONTEXT_REVISION,
    TOKEN_INSTANCE_STATE_REVISION,
    ACCESS_POLICY_REVISION,
})


class SchemaState(StrEnum):
    EMPTY = "empty"
    ALPHA = "alpha"
    LEGACY_REVISION = "legacy_revision"
    CURRENT = "current"
    UNKNOWN = "unknown"
    DRIFT = "drift"
    INVALID = "invalid"


def sqlite_catalog(connection: sqlite3.Connection) -> list[tuple]:
    return connection.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_schema "
        "WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name"
    ).fetchall()


def catalog_digest(catalog: list[tuple]) -> str:
    return hashlib.sha256(json.dumps(catalog, ensure_ascii=False).encode()).hexdigest()


_VERSION_TABLE = (
    "CREATE TABLE alembic_version ( version_num VARCHAR(32) NOT NULL, "
    "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num) )"
)


def identify_schema(connection: sqlite3.Connection) -> SchemaState:
    """Identify the exact catalog and revision; the caller checks integrity and foreign keys."""
    if (connection.execute("PRAGMA main.application_id").fetchone() != (0,)
            or connection.execute("PRAGMA main.user_version").fetchone() != (0,)):
        return SchemaState.UNKNOWN
    catalog = sqlite_catalog(connection)
    if not catalog:
        if connection.execute("SELECT 1 FROM main.sqlite_schema LIMIT 1").fetchone() is None:
            return SchemaState.EMPTY
        return SchemaState.UNKNOWN

    version = next((row for row in catalog if row[1] == "alembic_version"), None)
    if version is None:
        if catalog_digest(catalog) != ALPHA_CATALOG_SHA256:
            return SchemaState.UNKNOWN
        return SchemaState.ALPHA
    if version[:3] != ("table", "alembic_version", "alembic_version"):
        return SchemaState.DRIFT
    if " ".join((version[3] or "").split()) != _VERSION_TABLE:
        return SchemaState.DRIFT
    revisions = connection.execute("SELECT version_num FROM main.alembic_version LIMIT 2").fetchall()
    if len(revisions) != 1 or revisions[0][0] not in REVISION_CATALOG_SHA256:
        return SchemaState.UNKNOWN
    revision = revisions[0][0]
    if catalog_digest([row for row in catalog if row != version]) != REVISION_CATALOG_SHA256[revision]:
        return SchemaState.DRIFT
    return SchemaState.CURRENT if revision == CURRENT_REVISION else SchemaState.LEGACY_REVISION


def schema_revision(connection: sqlite3.Connection) -> str | None:
    """Return the verified Alembic revision when catalog matches a known revision."""
    if identify_schema(connection) not in (SchemaState.LEGACY_REVISION, SchemaState.CURRENT):
        return None
    return connection.execute("SELECT version_num FROM main.alembic_version").fetchone()[0]


def has_active_campaign_scene(connection: sqlite3.Connection) -> bool:
    if connection.execute("SELECT 1 FROM main.sqlite_schema WHERE name='instance_state'").fetchone():
        states = connection.execute("SELECT id,active_campaign_id,generation FROM instance_state LIMIT 2").fetchall()
        if len(states) != 1 or states[0][0] != 1 or not isinstance(states[0][2], int) or states[0][2] < 0:
            return False
        return connection.execute(
            "SELECT 1 FROM instance_state JOIN campaigns ON campaigns.id=active_campaign_id "
            "JOIN scenes ON scenes.id=campaigns.active_scene_id AND scenes.campaign_id=campaigns.id "
            "WHERE instance_state.id=1"
        ).fetchone() is not None
    return connection.execute(
        "SELECT 1 FROM campaigns JOIN scenes ON scenes.id = campaigns.active_scene_id "
        "AND scenes.campaign_id = campaigns.id LIMIT 1"
    ).fetchone() is not None


def access_policy_integrity_valid(connection: sqlite3.Connection) -> bool:
    """Logical cross-campaign integrity checks for 0004_access_policy tables.

    SQLite foreign keys alone cannot prove that two referenced rows belong to
    the same campaign or that polymorphic target_id points to an existing row.
    """
    checks = (
        # object_acls for characters must point to an existing character in the same campaign.
        "SELECT 1 FROM object_acls a LEFT JOIN characters c ON c.id = a.object_id "
        "WHERE a.object_kind = 'character' AND (c.id IS NULL OR c.campaign_id != a.campaign_id) LIMIT 1",
        # object_acl_targets must match both their parent ACL and target user's campaign.
        "SELECT 1 FROM object_acl_targets t "
        "JOIN object_acls a ON a.id = t.acl_id "
        "JOIN users u ON u.id = t.user_id "
        "WHERE t.campaign_id != a.campaign_id OR u.campaign_id != t.campaign_id LIMIT 1",
        # user_permission_overrides must reference a user in the same campaign.
        "SELECT 1 FROM user_permission_overrides o JOIN users u ON u.id = o.user_id "
        "WHERE u.campaign_id != o.campaign_id LIMIT 1",
        # access_grants user_id must belong to the grant's campaign.
        "SELECT 1 FROM access_grants g JOIN users u ON u.id = g.user_id "
        "WHERE u.campaign_id != g.campaign_id LIMIT 1",
        # access_grants non-null created_by must belong to the grant's campaign.
        "SELECT 1 FROM access_grants g JOIN users u ON u.id = g.created_by "
        "WHERE g.created_by IS NOT NULL AND u.campaign_id != g.campaign_id LIMIT 1",
        # object_temp grants targeting characters must reference an existing character in the same campaign.
        "SELECT 1 FROM access_grants g LEFT JOIN characters c ON c.id = g.target_id "
        "WHERE g.grant_kind = 'object_temp' AND g.target_kind = 'character' "
        "AND (c.id IS NULL OR c.campaign_id != g.campaign_id) LIMIT 1",
    )
    for sql in checks:
        if connection.execute(sql).fetchone() is not None:
            return False
    return True


def inspect_schema(connection: sqlite3.Connection) -> SchemaState:
    """Classify schema and integrity without issuing write statements.

    SQLite may recover a hot journal while reading a read-write connection.
    The caller owns storage locks, sidecar checks and the policy for opening
    the file. This function does not establish those guarantees.
    """
    try:
        if connection.execute("PRAGMA main.integrity_check(1)").fetchall() != [("ok",)]:
            return SchemaState.INVALID
        state = identify_schema(connection)
        if state not in (SchemaState.ALPHA, SchemaState.LEGACY_REVISION, SchemaState.CURRENT):
            return state
        if connection.execute("PRAGMA main.foreign_key_check").fetchone() is not None:
            return SchemaState.INVALID
        if (state is SchemaState.CURRENT or state is SchemaState.LEGACY_REVISION and schema_revision(connection) == ACCESS_POLICY_REVISION) and not access_policy_integrity_valid(connection):
            return SchemaState.INVALID
        return state
    except sqlite3.DatabaseError:
        return SchemaState.INVALID


def supported_columns(connection: sqlite3.Connection) -> dict[str, set[str]]:
    """Source-version schema for offline backup/restore, never an unknown catalog."""
    if inspect_schema(connection) not in (SchemaState.ALPHA, SchemaState.LEGACY_REVISION, SchemaState.CURRENT):
        raise ValueError("Unsupported SQLite source catalog")
    return {name: {row[0] for row in connection.execute(
        "SELECT name FROM pragma_table_xinfo(?) WHERE hidden=0", (name,))}
        for kind, name, _, _ in sqlite_catalog(connection) if kind == "table"}
