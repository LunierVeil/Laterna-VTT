"""Campaign-local accounts, a singleton active context and separate owner sessions."""

from alembic import op

revision = "0002_campaign_context"
down_revision = "0001_alpha_baseline"
branch_labels = None
depends_on = None

# Frozen additive DDL. Selection of an existing campaign belongs to the checked
# offline caller, inside the same transaction, never to an arbitrary LIMIT 1.
DDL = (
    "ALTER TABLE sessions ADD COLUMN generation INTEGER",
    "CREATE TABLE instance_state (\n"
    "\tid INTEGER NOT NULL, \n"
    "\tactive_campaign_id VARCHAR(36) NOT NULL, \n"
    "\tgeneration INTEGER NOT NULL, \n"
    "\tPRIMARY KEY (id), \n"
    "\tCHECK (id = 1), \n"
    "\tCHECK (generation >= 0), \n"
    "\tFOREIGN KEY(active_campaign_id) REFERENCES campaigns (id) ON DELETE RESTRICT\n"
    ")",
    "CREATE TABLE owner_sessions (\n"
    "\ttoken_hash VARCHAR(64) NOT NULL, \n"
    "\tcreated_at DATETIME NOT NULL, \n"
    "\texpires_at DATETIME NOT NULL, \n"
    "\tcsrf_nonce VARCHAR(64) NOT NULL, \n"
    "\tPRIMARY KEY (token_hash)\n"
    ")",
)


def upgrade() -> None:
    for statement in DDL:
        op.get_bind().exec_driver_sql(statement)


def downgrade() -> None:
    raise RuntimeError("Laterna does not provide destructive schema downgrades.")
