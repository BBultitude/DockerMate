"""clear the "managed" notes that the v3 migration copied for volumes

Revision ID: b3c4d5e6f7a8
Revises: a1b2c3d4e5f6
Create Date: 2026-12-30 17:30:00.000000

The old volumes table defaulted `managed` to true and its sync stored every volume it
found, so the previous migration marked volumes DockerMate never created (compose
data, Portainer's volume, anonymous volumes) as managed. "Prune unused" would then
have deleted them. A volume DockerMate creates carries its own label, which does not
depend on a note, so these notes are only ever wrong or redundant. Volumes you
adopted afterwards are not affected: this runs once, right after that migration.
Notes only; no volume is touched.
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'b3c4d5e6f7a8'
down_revision: Union[str, None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM annotations WHERE kind = 'volume' AND key = 'managed' AND value = 'true'")


def downgrade() -> None:
    pass  # the deleted notes were wrong; nothing to restore
