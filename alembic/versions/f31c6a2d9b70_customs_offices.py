"""customs offices

Revision ID: f31c6a2d9b70
Revises: e55b8f20a1c4
Create Date: 2026-12-22 06:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f31c6a2d9b70"
down_revision: Union[str, None] = "e55b8f20a1c4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "customs_offices",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tax_warehouse_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("address", sa.String(length=500), nullable=False),
        sa.Column("phone", sa.String(length=100), nullable=True),
        sa.Column("email", sa.String(length=200), nullable=True),
        sa.Column("reference", sa.String(length=100), nullable=True),
        sa.ForeignKeyConstraint(["tax_warehouse_id"], ["tax_warehouses.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tax_warehouse_id"),
    )


def downgrade() -> None:
    op.drop_table("customs_offices")
