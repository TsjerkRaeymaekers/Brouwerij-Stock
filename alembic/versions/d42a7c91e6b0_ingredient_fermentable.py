"""ingredient fermentable

Revision ID: d42a7c91e6b0
Revises: c91f4a2e7d10
Create Date: 2026-12-23 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d42a7c91e6b0"
down_revision: Union[str, None] = "c91f4a2e7d10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("ingredients") as batch_op:
        batch_op.add_column(
            sa.Column(
                "fermentable",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
    op.execute(
        """
        UPDATE ingredients SET fermentable = TRUE
        WHERE LOWER(category) LIKE '%mout%'
           OR LOWER(category) LIKE '%malt%'
           OR LOWER(category) LIKE '%suiker%'
           OR LOWER(category) LIKE '%sugar%'
           OR LOWER(category) LIKE '%fruit%'
           OR LOWER(category) LIKE '%graan%'
           OR LOWER(category) LIKE '%grain%'
           OR LOWER(category) LIKE '%glucose%'
           OR LOWER(category) LIKE '%honing%'
           OR LOWER(category) LIKE '%honey%'
           OR LOWER(category) LIKE '%candi%'
           OR LOWER(category) LIKE '%zetmeel%'
           OR LOWER(category) LIKE '%starch%'
        """
    )


def downgrade() -> None:
    with op.batch_alter_table("ingredients") as batch_op:
        batch_op.drop_column("fermentable")
