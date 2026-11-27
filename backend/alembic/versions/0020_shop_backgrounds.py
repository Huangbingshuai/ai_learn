"""Add independently owned and equipped homepage backgrounds."""
import sqlalchemy as sa

from alembic import op

revision = "0020_shop_backgrounds"
down_revision = "0019_coin_shop"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("equipped_background", sa.String(64), nullable=True))
    op.create_table(
        "owned_backgrounds",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("item_id", sa.String(64), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "background_redemptions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("item_id", sa.String(64), nullable=False),
        sa.Column("item_name", sa.String(80), nullable=False),
        sa.Column("price", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_background_redemption_key"),
    )
    op.create_index("ix_background_redemptions_user_id", "background_redemptions", ["user_id"])


def downgrade():
    connection = op.get_bind()
    has_data = connection.execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM background_redemptions) "
        "OR EXISTS (SELECT 1 FROM owned_backgrounds) "
        "OR EXISTS (SELECT 1 FROM users WHERE equipped_background IS NOT NULL)"
    )).scalar_one()
    if has_data:
        raise RuntimeError("背景商城兑换记录必须保留；请先制定权益及余额恢复方案")
    op.drop_index("ix_background_redemptions_user_id", table_name="background_redemptions")
    op.drop_table("background_redemptions")
    op.drop_table("owned_backgrounds")
    op.drop_column("users", "equipped_background")
