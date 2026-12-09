"""Per-token combat instance state for mob/NPC templates."""

from alembic import op

revision = "0003_token_instance_state"
down_revision = "0002_campaign_context"
branch_labels = None
depends_on = None

# Frozen additive DDL. Existing tokens keep state_json = NULL without rewriting rows.
DDL = (
    "ALTER TABLE tokens ADD COLUMN state_json TEXT",
)


def upgrade() -> None:
    for statement in DDL:
        op.get_bind().exec_driver_sql(statement)


def downgrade() -> None:
    raise RuntimeError("Laterna does not provide destructive schema downgrades.")
