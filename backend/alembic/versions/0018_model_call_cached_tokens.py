"""Track provider-reported cached input tokens for cost calculations."""

import sqlalchemy as sa

from alembic import op

revision = "0018_model_call_cached_tokens"
down_revision = "0017_generation_model_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("generation_model_calls", sa.Column("cached_input_tokens", sa.Integer()))


def downgrade() -> None:
    op.drop_column("generation_model_calls", "cached_input_tokens")
