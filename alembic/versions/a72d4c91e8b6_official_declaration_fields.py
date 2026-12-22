"""official declaration fields

Revision ID: a72d4c91e8b6
Revises: f31c6a2d9b70
Create Date: 2026-12-22 07:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a72d4c91e8b6"
down_revision: Union[str, None] = "f31c6a2d9b70"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("breweries", sa.Column("contact_person", sa.String(length=200), nullable=True))
    op.add_column("breweries", sa.Column("production_location", sa.String(length=200), nullable=True))
    op.add_column("batches", sa.Column("mash_start_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("batches", sa.Column("wort_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("batches", sa.Column("production_end_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("batches", sa.Column("remarks", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("batches", "remarks")
    op.drop_column("batches", "production_end_at")
    op.drop_column("batches", "wort_at")
    op.drop_column("batches", "mash_start_at")
    op.drop_column("breweries", "production_location")
    op.drop_column("breweries", "contact_person")
