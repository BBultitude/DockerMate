"""add annotations; key ip_reservations by network name

Revision ID: 9f0a1b2c3d4e
Revises: 8e9f0a1b2c3d
Create Date: 2026-12-05 10:00:00.000000

Docker becomes the source of truth for networks, so IP reservations are keyed
by network name instead of a row in the (soon removed) networks table, and a
generic annotations table holds our own notes about Docker things.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9f0a1b2c3d4e'
down_revision: Union[str, None] = '8e9f0a1b2c3d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'annotations',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('key', sa.String(length=50), nullable=False),
        sa.Column('value', sa.Text(), nullable=True),
        sa.UniqueConstraint('kind', 'name', 'key', name='uq_annotation'),
    )

    # Carry the managed flag and purpose of existing networks over as annotations
    op.execute("""
        INSERT INTO annotations (kind, name, key, value)
        SELECT 'network', name, 'managed', CASE WHEN managed THEN 'true' ELSE 'false' END FROM networks
    """)
    op.execute("""
        INSERT INTO annotations (kind, name, key, value)
        SELECT 'network', name, 'purpose', purpose FROM networks WHERE purpose IS NOT NULL AND purpose != ''
    """)

    # Rebuild ip_reservations keyed by network name. Plain SQL on purpose: on a fresh
    # database this runs before the containers table exists, so a batch rebuild that
    # keeps the old foreign keys would fail. The new table has no foreign keys.
    op.execute("""
        CREATE TABLE ip_reservations_new (
            id INTEGER PRIMARY KEY,
            network_name VARCHAR(255) NOT NULL,
            ip_address VARCHAR(45) NOT NULL,
            range_name VARCHAR(255),
            description VARCHAR(500),
            created_at DATETIME DEFAULT (CURRENT_TIMESTAMP),
            CONSTRAINT uq_reservation_network_ip UNIQUE (network_name, ip_address)
        )
    """)
    # A reservation whose network row is gone cannot be matched to a Docker network, so it is dropped
    op.execute("""
        INSERT INTO ip_reservations_new (id, network_name, ip_address, range_name, description, created_at)
        SELECT r.id, n.name, r.ip_address, r.range_name, r.description, r.created_at
        FROM ip_reservations r JOIN networks n ON n.id = r.network_id
    """)
    op.execute("DROP TABLE ip_reservations")
    op.execute("ALTER TABLE ip_reservations_new RENAME TO ip_reservations")
    op.execute("CREATE INDEX ix_ip_reservations_network_name ON ip_reservations (network_name)")


def downgrade() -> None:
    op.execute("""
        CREATE TABLE ip_reservations_old (
            id INTEGER PRIMARY KEY,
            network_id INTEGER NOT NULL REFERENCES networks (id) ON DELETE CASCADE,
            ip_address VARCHAR(45) NOT NULL,
            container_id INTEGER,
            range_name VARCHAR(255),
            description VARCHAR(500),
            created_at DATETIME DEFAULT (CURRENT_TIMESTAMP),
            CONSTRAINT uq_reservation_network_ip UNIQUE (network_id, ip_address)
        )
    """)
    op.execute("""
        INSERT INTO ip_reservations_old (id, network_id, ip_address, range_name, description, created_at)
        SELECT r.id, n.id, r.ip_address, r.range_name, r.description, r.created_at
        FROM ip_reservations r JOIN networks n ON n.name = r.network_name
    """)
    op.execute("DROP TABLE ip_reservations")
    op.execute("ALTER TABLE ip_reservations_old RENAME TO ip_reservations")
    op.execute("CREATE INDEX ix_ip_reservations_network_id ON ip_reservations (network_id)")
    op.drop_table('annotations')
