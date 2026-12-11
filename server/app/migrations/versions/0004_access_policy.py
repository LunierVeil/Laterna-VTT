"""AccessPolicy core tables: Object ACL, gameplay permissions and grants."""

from alembic import op

revision = "0004_access_policy"
down_revision = "0003_token_instance_state"
branch_labels = None
depends_on = None

# Frozen additive DDL. Existing campaigns keep all rows untouched; legacy
# Character access stays compatible while new protected objects default to deny.
DDL = (
    """CREATE TABLE object_acls (
    id VARCHAR(36) NOT NULL,
    campaign_id VARCHAR(36) NOT NULL,
    object_kind VARCHAR(32) NOT NULL,
    object_id VARCHAR(36) NOT NULL,
    mode VARCHAR(16) NOT NULL DEFAULT 'gm_only',
    revision INTEGER NOT NULL DEFAULT 1,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE,
    UNIQUE (campaign_id, object_kind, object_id),
    CHECK (object_kind IN ('character', 'material', 'handout', 'media_asset')),
    CHECK (mode IN ('gm_only', 'all', 'selected')),
    CHECK (revision >= 1)
)""",
    "CREATE INDEX ix_object_acls_campaign_kind_mode ON object_acls (campaign_id, object_kind, mode)",
    """CREATE TABLE object_acl_targets (
    acl_id VARCHAR(36) NOT NULL,
    campaign_id VARCHAR(36) NOT NULL,
    user_id VARCHAR(36) NOT NULL,
    PRIMARY KEY (acl_id, user_id),
    FOREIGN KEY(acl_id) REFERENCES object_acls (id) ON DELETE CASCADE,
    FOREIGN KEY(campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)""",
    "CREATE INDEX ix_object_acl_targets_campaign_user ON object_acl_targets (campaign_id, user_id)",
    """CREATE TABLE campaign_permissions (
    campaign_id VARCHAR(36) NOT NULL,
    permission_key VARCHAR(40) NOT NULL,
    enabled BOOLEAN NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (campaign_id, permission_key),
    FOREIGN KEY(campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE,
    CHECK (permission_key IN ('companion.create', 'map.draw', 'map.ping')),
    CHECK (enabled IN (0, 1))
)""",
    """CREATE TABLE user_permission_overrides (
    campaign_id VARCHAR(36) NOT NULL,
    user_id VARCHAR(36) NOT NULL,
    permission_key VARCHAR(40) NOT NULL,
    effect VARCHAR(16) NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (campaign_id, user_id, permission_key),
    FOREIGN KEY(campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    CHECK (permission_key IN ('companion.create', 'map.draw', 'map.ping')),
    CHECK (effect IN ('allow', 'deny'))
)""",
    "CREATE INDEX ix_user_perm_overrides_user ON user_permission_overrides (user_id)",
    """CREATE TABLE access_grants (
    id VARCHAR(36) NOT NULL,
    campaign_id VARCHAR(36) NOT NULL,
    user_id VARCHAR(36) NOT NULL,
    grant_kind VARCHAR(32) NOT NULL,
    target_kind VARCHAR(32),
    target_id VARCHAR(36),
    source_type VARCHAR(32) NOT NULL DEFAULT 'gm_assigned',
    source_ref VARCHAR(120),
    can_transfer BOOLEAN NOT NULL DEFAULT 0,
    created_by VARCHAR(36),
    created_at DATETIME NOT NULL,
    expires_at DATETIME,
    consumed_at DATETIME,
    consumed_by_object_id VARCHAR(36),
    consumed_request_key VARCHAR(64),
    revoked_at DATETIME,
    PRIMARY KEY (id),
    FOREIGN KEY(campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(created_by) REFERENCES users (id) ON DELETE SET NULL,
    UNIQUE (campaign_id, user_id, consumed_request_key),
    CHECK (grant_kind IN ('companion_once', 'object_temp', 'class_entitlement')),
    CHECK (source_type IN ('gm_assigned', 'server_ruleset')),
    CHECK (can_transfer IN (0, 1)),
    CHECK (expires_at IS NULL OR expires_at > created_at),
    CHECK (
        (consumed_at IS NULL AND consumed_by_object_id IS NULL AND consumed_request_key IS NULL)
        OR (
            grant_kind = 'companion_once'
            AND consumed_at IS NOT NULL
            AND consumed_by_object_id IS NOT NULL
            AND length(trim(consumed_by_object_id)) > 0
            AND consumed_request_key IS NOT NULL
            AND length(trim(consumed_request_key)) > 0
        )
    ),
    CHECK (
        (grant_kind = 'object_temp'
            AND target_kind IS NOT NULL
            AND target_kind IN ('character', 'material', 'handout', 'media_asset')
            AND target_id IS NOT NULL
            AND length(trim(target_id)) > 0
            AND expires_at IS NOT NULL
            AND can_transfer = 0)
        OR (grant_kind = 'companion_once'
            AND target_kind IS NULL
            AND target_id IS NULL
            AND can_transfer = 0)
        OR (grant_kind = 'class_entitlement'
            AND target_kind IS NULL
            AND target_id IS NULL
            AND can_transfer = 0
            AND source_ref IS NOT NULL
            AND length(trim(source_ref)) > 0)
    )
)""",
    "CREATE INDEX ix_access_grants_campaign_user_kind ON access_grants (campaign_id, user_id, grant_kind)",
    "CREATE INDEX ix_access_grants_campaign_target ON access_grants (campaign_id, target_kind, target_id)",
)


def upgrade() -> None:
    for statement in DDL:
        op.get_bind().exec_driver_sql(statement)


def downgrade() -> None:
    raise RuntimeError("Laterna does not provide destructive schema downgrades.")
