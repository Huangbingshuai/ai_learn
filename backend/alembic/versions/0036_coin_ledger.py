"""Create a unified, paginated coin ledger and backfill existing activity."""

import sqlalchemy as sa

from alembic import op

revision = "0036_coin_ledger"
down_revision = "0035_knowledge_image_captions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "coin_ledger_entries",
        sa.Column("id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("source_type", sa.String(24), nullable=False),
        sa.Column("source_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("category", sa.String(8), nullable=False),
        sa.Column("entry_type", sa.String(32), nullable=False),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("description", sa.String(300), nullable=True),
        sa.Column("coin_delta", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("coin_delta <> 0", name="ck_coin_ledger_nonzero_delta"),
        sa.CheckConstraint("category IN ('GAIN', 'SPEND')", name="ck_coin_ledger_category"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "source_type", "source_id", name="uq_coin_ledger_source"),
    )
    op.create_index(
        "ix_coin_ledger_user_created", "coin_ledger_entries", ["user_id", "created_at", "id"]
    )

    op.execute(
        sa.text("""
        WITH source_events AS (
            SELECT id, user_id, 'ANSWER' AS source_type, id AS source_id,
                   CASE WHEN is_correct THEN 'GAIN' ELSE 'SPEND' END AS category,
                   CASE WHEN is_correct THEN 'ANSWER_CORRECT' ELSE 'ANSWER_WRONG' END AS entry_type,
                   CASE WHEN is_correct THEN '答对新题' ELSE '答错新题' END AS title,
                   NULL::varchar(300) AS description,
                   coin_delta, created_at
            FROM coin_settlements
            WHERE coin_delta <> 0
            UNION ALL
            SELECT id, user_id, 'OUTFIT_REDEMPTION', id, 'SPEND', 'OUTFIT_REDEMPTION',
                   '兑换学习伙伴', item_name, -price, created_at
            FROM outfit_redemptions
            UNION ALL
            SELECT id, user_id, 'BACKGROUND_REDEMPTION', id, 'SPEND', 'BACKGROUND_REDEMPTION',
                   '兑换主页背景', item_name, -price, created_at
            FROM background_redemptions
        ), balanced_events AS (
            SELECT source_events.*,
                   SUM(coin_delta) OVER (
                       PARTITION BY user_id ORDER BY created_at, source_type, source_id
                       ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                   ) AS balance_after
            FROM source_events
        )
        INSERT INTO coin_ledger_entries
            (id, user_id, source_type, source_id, category, entry_type, title, description,
             coin_delta, balance_after, created_at)
        SELECT id, user_id, source_type, source_id, category, entry_type, title, description,
               coin_delta, balance_after, created_at
        FROM balanced_events
    """)
    )


def downgrade() -> None:
    op.drop_table("coin_ledger_entries")
