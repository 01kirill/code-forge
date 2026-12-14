"""Serialize notification ID allocation until transaction completion.

Sequence values alone do not reflect commit order. A statement trigger covers all
insertion paths, including bulk inserts, without changing existing cursor values.
"""

from alembic import op

revision = "0005_notification_commit_order"
down_revision = "0004_notification_delivery"


def upgrade() -> None:
    op.execute(
        "CREATE FUNCTION contest_notification_insert_lock() RETURNS trigger "
        "LANGUAGE plpgsql AS $$ BEGIN "
        "PERFORM pg_advisory_xact_lock(407722); RETURN NULL; END $$"
    )
    op.execute(
        "CREATE TRIGGER contest_notification_insert_order "
        "BEFORE INSERT ON contest_notifications FOR EACH STATEMENT "
        "EXECUTE FUNCTION contest_notification_insert_lock()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER contest_notification_insert_order ON contest_notifications"
    )
    op.execute("DROP FUNCTION contest_notification_insert_lock()")
