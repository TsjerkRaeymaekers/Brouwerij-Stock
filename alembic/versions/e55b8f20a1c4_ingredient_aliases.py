"""ingredient aliases

Revision ID: e55b8f20a1c4
Revises: d42a7c91e6b0
Create Date: 2026-12-24 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e55b8f20a1c4"
down_revision: Union[str, None] = "d42a7c91e6b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ingredient_aliases",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("ingredient_id", sa.Integer(), nullable=False),
        sa.Column("alias_name", sa.String(length=200), nullable=False),
        sa.Column("normalized_name", sa.String(length=200), nullable=False),
        sa.Column("supplier_id", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["ingredient_id"], ["ingredients.id"]),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ingredient_aliases_normalized_name",
        "ingredient_aliases",
        ["normalized_name"],
    )


def downgrade() -> None:
    op.drop_index("ix_ingredient_aliases_normalized_name", table_name="ingredient_aliases")
    op.drop_table("ingredient_aliases")
