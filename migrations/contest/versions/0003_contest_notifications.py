from alembic import op

revision = "0003_contest_notifications"
down_revision = "0002_contest_retention"


def upgrade() -> None:
    op.execute(
        "CREATE TABLE contest_notifications ("
        "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
        "contest_id uuid NOT NULL, user_id uuid NOT NULL, "
        "kind text NOT NULL, payload jsonb NOT NULL, "
        "created_at timestamptz NOT NULL DEFAULT now(), read_at timestamptz)"
    )
    op.create_index(
        "contest_notifications_user", "contest_notifications", ["user_id", "id"]
    )


def downgrade() -> None:
    op.drop_table("contest_notifications")
