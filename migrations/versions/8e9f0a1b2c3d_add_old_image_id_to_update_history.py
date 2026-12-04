"""add old_image_id to update_history

Revision ID: 8e9f0a1b2c3d
Revises: 6d7e8f9a0b1c
Create Date: 2026-12-05 08:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8e9f0a1b2c3d'
down_revision: Union[str, None] = '6d7e8f9a0b1c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Store the previous image ID so rollback works after a tag moves."""
    op.add_column('update_history',
        sa.Column('old_image_id', sa.String(length=128), nullable=True)
    )


def downgrade() -> None:
    op.drop_column('update_history', 'old_image_id')
