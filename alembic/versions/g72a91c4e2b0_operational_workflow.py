"""operational brewery workflow

Revision ID: g72a91c4e2b0
Revises: c84f2a6d1b90
Create Date: 2026-12-30 16:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "g72a91c4e2b0"
down_revision: Union[str, None] = "c84f2a6d1b90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("ingredient_lots", sa.Column("received_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("batches", sa.Column("actual_volume_l", sa.Numeric(14, 3), nullable=True))
    op.add_column("batches", sa.Column("production_started_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("batches") as batch_op:
        batch_op.alter_column(
            "fermenter_id",
            existing_type=sa.Integer(),
            nullable=True,
        )
    op.add_column("fermenters", sa.Column("cip_required", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("fermenters", sa.Column("cip_completed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("fermenters", sa.Column("disinfected_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("fermenters", sa.Column("last_emptied_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "fermenter_transfers",
        sa.Column("tank_outcome", sa.String(length=20), nullable=False, server_default="REMAIN"),
    )
    with op.batch_alter_table("finished_good_lots") as batch_op:
        batch_op.add_column(sa.Column("storage_location_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_finished_good_lots_storage_location_id",
            "storage_locations",
            ["storage_location_id"],
            ["id"],
        )
    op.add_column(
        "finished_good_lots",
        sa.Column("tank_outcome", sa.String(length=20), nullable=False, server_default="REMAIN"),
    )
    op.add_column("finished_good_lots", sa.Column("hergisting", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("finished_good_lots", sa.Column("bulk", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("release_for_consumptions") as batch_op:
        batch_op.add_column(sa.Column("storage_location_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_release_for_consumptions_storage_location_id",
            "storage_locations",
            ["storage_location_id"],
            ["id"],
        )
    op.add_column("release_for_consumptions", sa.Column("quantity_l", sa.Numeric(14, 3), nullable=True))
    op.add_column("release_for_consumptions", sa.Column("bulk", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("stock_movements") as batch_op:
        batch_op.drop_constraint("ck_stock_movement_subject", type_="check")
        batch_op.create_check_constraint(
            "ck_stock_movement_subject",
            "(ingredient_lot_id IS NOT NULL AND finished_good_lot_id IS NULL) OR "
            "(ingredient_lot_id IS NULL AND finished_good_lot_id IS NOT NULL) OR "
            "(type = 'WIP_LOSS' AND batch_id IS NOT NULL AND ingredient_lot_id IS NULL "
            "AND finished_good_lot_id IS NULL)",
        )


def downgrade() -> None:
    with op.batch_alter_table("stock_movements") as batch_op:
        batch_op.drop_constraint("ck_stock_movement_subject", type_="check")
        batch_op.create_check_constraint(
            "ck_stock_movement_subject",
            "(ingredient_lot_id IS NOT NULL AND finished_good_lot_id IS NULL) OR "
            "(ingredient_lot_id IS NULL AND finished_good_lot_id IS NOT NULL)",
        )
    op.drop_column("release_for_consumptions", "bulk")
    op.drop_column("release_for_consumptions", "quantity_l")
    with op.batch_alter_table("release_for_consumptions") as batch_op:
        batch_op.drop_constraint("fk_release_for_consumptions_storage_location_id", type_="foreignkey")
        batch_op.drop_column("storage_location_id")
    op.drop_column("finished_good_lots", "bulk")
    op.drop_column("finished_good_lots", "hergisting")
    op.drop_column("finished_good_lots", "tank_outcome")
    with op.batch_alter_table("finished_good_lots") as batch_op:
        batch_op.drop_constraint("fk_finished_good_lots_storage_location_id", type_="foreignkey")
        batch_op.drop_column("storage_location_id")
    op.drop_column("fermenter_transfers", "tank_outcome")
    op.drop_column("fermenters", "last_emptied_at")
    op.drop_column("fermenters", "disinfected_at")
    op.drop_column("fermenters", "cip_completed_at")
    op.drop_column("fermenters", "cip_required")
    with op.batch_alter_table("batches") as batch_op:
        batch_op.alter_column(
            "fermenter_id",
            existing_type=sa.Integer(),
            nullable=False,
        )
    op.drop_column("batches", "production_started_at")
    op.drop_column("batches", "actual_volume_l")
    op.drop_column("ingredient_lots", "received_at")
