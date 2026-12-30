"""incoming documents

Revision ID: c91f4a2e7d10
Revises: b8535bfd079c
Create Date: 2026-12-22 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c91f4a2e7d10"
down_revision: Union[str, None] = "b8535bfd079c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "incoming_documents",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("document_type", sa.String(length=50), nullable=False),
        sa.Column("supplier_id", sa.Integer(), nullable=True),
        sa.Column("delivery_note_number", sa.String(length=100), nullable=True),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("file_data", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("extracted_data", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("ingredient_lots") as batch_op:
        batch_op.add_column(sa.Column("incoming_document_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_ingredient_lots_incoming_document",
            "incoming_documents",
            ["incoming_document_id"],
            ["id"],
        )
    with op.batch_alter_table("receipts") as batch_op:
        batch_op.add_column(sa.Column("incoming_document_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_receipts_incoming_document",
            "incoming_documents",
            ["incoming_document_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("receipts") as batch_op:
        batch_op.drop_constraint("fk_receipts_incoming_document", type_="foreignkey")
        batch_op.drop_column("incoming_document_id")
    with op.batch_alter_table("ingredient_lots") as batch_op:
        batch_op.drop_constraint("fk_ingredient_lots_incoming_document", type_="foreignkey")
        batch_op.drop_column("incoming_document_id")
    op.drop_table("incoming_documents")
