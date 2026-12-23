"""brewfather recipe tracking

Revision ID: b71e4a2c9d30
Revises: a72d4c91e8b6
Create Date: 2026-12-22 08:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b71e4a2c9d30"
down_revision: Union[str, None] = "a72d4c91e8b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("basislijst_versions", sa.Column("brewfather_recipe_id", sa.String(length=100), nullable=True))
    op.add_column("basislijst_versions", sa.Column("brewfather_version_id", sa.String(length=100), nullable=True))
    op.add_column("basislijst_versions", sa.Column("brewfather_version_number", sa.String(length=100), nullable=True))
    op.add_column("basislijst_versions", sa.Column("brewfather_revision", sa.String(length=100), nullable=True))
    op.add_column("basislijst_versions", sa.Column("brewfather_content_hash", sa.String(length=64), nullable=True))
    op.add_column("basislijst_versions", sa.Column("brewfather_warning", sa.JSON(), nullable=True))
    op.add_column("basislijst_versions", sa.Column("brewfather_checked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("basislijst_versions", "brewfather_checked_at")
    op.drop_column("basislijst_versions", "brewfather_warning")
    op.drop_column("basislijst_versions", "brewfather_content_hash")
    op.drop_column("basislijst_versions", "brewfather_revision")
    op.drop_column("basislijst_versions", "brewfather_version_number")
    op.drop_column("basislijst_versions", "brewfather_version_id")
    op.drop_column("basislijst_versions", "brewfather_recipe_id")
