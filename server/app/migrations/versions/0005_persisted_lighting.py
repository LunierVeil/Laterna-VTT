"""PB-14: opt-in settings, no legacy reinterpretation."""
from alembic import op
revision = "0005_persisted_lighting"
down_revision = "0004_access_policy"
branch_labels = None
depends_on = None
DDL = (
    "ALTER TABLE scenes ADD COLUMN lighting_json TEXT",
    "ALTER TABLE tokens ADD COLUMN vision_json TEXT",
    """CREATE TABLE light_sources (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    scene_id VARCHAR(36) NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
    anchor_kind VARCHAR(10) NOT NULL CHECK(anchor_kind IN ('scene','token')),
    token_id VARCHAR(36) REFERENCES tokens(id) ON DELETE CASCADE,
    x FLOAT, y FLOAT,
    bright_radius FLOAT NOT NULL CHECK(typeof(bright_radius) IN ('integer','real') AND bright_radius >= 0),
    dim_radius FLOAT NOT NULL CHECK(typeof(dim_radius) IN ('integer','real') AND dim_radius > 0 AND dim_radius <= 11586 AND bright_radius <= dim_radius),
    enabled BOOLEAN NOT NULL CHECK(typeof(enabled) = 'integer' AND enabled IN (0,1)),
    visibility VARCHAR(10) NOT NULL CHECK(visibility IN ('public','gm')),
    CHECK((anchor_kind='scene' AND token_id IS NULL AND typeof(x) IN ('integer','real') AND typeof(y) IN ('integer','real') AND x BETWEEN 0 AND 8192 AND y BETWEEN 0 AND 8192)
       OR (anchor_kind='token' AND token_id IS NOT NULL AND x IS NULL AND y IS NULL))
)""",
    "CREATE INDEX ix_light_sources_scene ON light_sources(scene_id)",
)
def upgrade():
    for statement in DDL: op.get_bind().exec_driver_sql(statement)
def downgrade():
    raise RuntimeError("Laterna does not provide destructive schema downgrades.")
