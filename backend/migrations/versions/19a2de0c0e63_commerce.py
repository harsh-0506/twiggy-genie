"""commerce

Revision ID: 19a2de0c0e63
Revises: 911e9f260bb9
Create Date: 2026-12-24 14:56:40.653767

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "19a2de0c0e63"
down_revision: str | Sequence[str] | None = "911e9f260bb9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "carts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.String(), nullable=True),
        sa.Column(
            "quantities", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("diet", sa.String(), nullable=True),
        sa.Column("exclusions", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("max_total", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "jsonb_typeof(quantities) = 'object'", name="cart_quantities"
        ),
        sa.CheckConstraint("max_total IS NULL OR max_total > 0", name="cart_limit"),
        sa.CheckConstraint("revision >= 0", name="cart_revision"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "placed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("status = 'PLACED'", name="order_status"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "revision", name="one_order_per_cart_revision"),
    )
    op.create_table(
        "confirmations",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("digest", sa.LargeBinary(), nullable=False),
        sa.Column("fingerprint", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("challenge_digest", sa.LargeBinary(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["carts.user_id"],
        ),
        sa.PrimaryKeyConstraint("user_id"),
        sa.UniqueConstraint("digest"),
    )

    op.execute("""
        CREATE FUNCTION protect_order_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Order snapshots are immutable';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER immutable_order BEFORE UPDATE OF snapshot, user_id, revision ON orders
        FOR EACH ROW EXECUTE FUNCTION protect_order_snapshot()
    """)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("confirmations")
    op.drop_table("orders")
    op.execute("DROP FUNCTION protect_order_snapshot()")
    op.drop_table("carts")
