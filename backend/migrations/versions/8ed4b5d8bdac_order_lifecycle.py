"""order_lifecycle

Revision ID: 8ed4b5d8bdac
Revises: 19a2de0c0e63
Create Date: 2026-12-24 15:19:32.636881

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8ed4b5d8bdac"
down_revision: str | Sequence[str] | None = "19a2de0c0e63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("cancelled_at", sa.DateTime(timezone=True)))
    op.drop_constraint("order_status", "orders", type_="check")
    op.create_check_constraint(
        "order_status",
        "orders",
        "status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')",
    )
    op.create_check_constraint(
        "order_cancellation_time",
        "orders",
        "(status = 'CANCELLED') = (cancelled_at IS NOT NULL)",
    )
    op.create_index("ix_orders_history", "orders", ["user_id", "placed_at", "id"])


def downgrade() -> None:
    # Validate the old constraint first so downgrade cannot rewind a real order.
    op.create_check_constraint("placed_only", "orders", "status = 'PLACED'")
    op.drop_constraint("order_status", "orders", type_="check")
    op.execute("ALTER TABLE orders RENAME CONSTRAINT placed_only TO order_status")
    op.drop_index("ix_orders_history", table_name="orders")
    op.drop_constraint("order_cancellation_time", "orders", type_="check")
    op.drop_column("orders", "cancelled_at")
