from alembic import op

revision = "0004_notification_delivery"
down_revision = "0003_contest_notifications"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE contest_notifications ADD COLUMN published_at timestamptz, "
        "ADD COLUMN lease uuid, ADD COLUMN lease_until timestamptz"
    )
    op.execute(
        "CREATE INDEX contest_notifications_pending ON contest_notifications(id) "
        "WHERE published_at IS NULL"
    )


def downgrade() -> None:
    op.drop_index("contest_notifications_pending", table_name="contest_notifications")
    op.execute(
        "ALTER TABLE contest_notifications DROP COLUMN published_at, "
        "DROP COLUMN lease, DROP COLUMN lease_until"
    )
