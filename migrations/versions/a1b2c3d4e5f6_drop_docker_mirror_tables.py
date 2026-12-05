"""drop the tables that mirrored Docker state

Revision ID: a1b2c3d4e5f6
Revises: 9f0a1b2c3d4e
Create Date: 2026-12-05 14:00:00.000000

Docker is the source of truth now, so the containers, networks, volumes, images,
stacks, host_config, environments and ssl_certificates tables go away. What was
worth keeping moves first:

- containers: environment tag (dev/test/prod) and "managed" flag -> annotations
- volumes:    managed flag                                       -> annotations
- stacks:     description -> annotations; compose file and .env are rewritten
              into stacks/<name>/ when missing
- images:     only cached update status, rebuilt by the next update check
- networks:   already moved by the previous migration

A copy of the database goes to <data dir>/backups/ before anything is dropped,
and the migration stops if that copy cannot be made. Downgrading restores the
tables empty (the data is not copied back); restore the backup for the old data.
"""
import json
import os
import re
import sqlite3
from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from config import Config


# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, None] = '9f0a1b2c3d4e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MIRROR_TABLES = ('containers', 'networks', 'volumes', 'images', 'stacks',
                 'host_config', 'environments', 'ssl_certificates')
ENVIRONMENTS = ('dev', 'test', 'prod')
LEGACY_ENVIRONMENTS = {'stg': 'test', 'staging': 'test', 'uat': 'test'}  # same mapping as normalize_environment()
STACK_NAME = re.compile(r'^[a-z0-9][a-z0-9_-]*$')


def _tables(conn) -> set:
    return {r[0] for r in conn.execute(sa.text("SELECT name FROM sqlite_master WHERE type='table'"))}


def _rows(conn, tables: set, table: str, columns: str) -> list:
    if table not in tables:
        return []
    return [dict(r._mapping) for r in conn.execute(sa.text(f"SELECT {columns} FROM {table}"))]


def _backup_database(conn, tables: set) -> None:
    """Copy the database file aside (SQLite online backup) when a mirror table holds rows."""
    if not any(t in tables and conn.execute(sa.text(f"SELECT 1 FROM {t} LIMIT 1")).first() for t in MIRROR_TABLES):
        return
    source = conn.engine.url.database
    folder = os.path.join(os.path.dirname(os.path.abspath(source)), 'backups')
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, f"dockermate-before-v3-{datetime.now():%Y%m%d-%H%M%S}.db")
    src, dst = sqlite3.connect(source), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    print(f"Database backed up to {target}")


def _note(conn, kind: str, name: str, key: str, value: str) -> None:
    # OR IGNORE: a note written by the live code since the upgrade wins over the old row
    conn.execute(sa.text("INSERT OR IGNORE INTO annotations (kind, name, key, value) VALUES (:k, :n, :key, :v)"),
                 {'k': kind, 'n': name, 'key': key, 'v': value})


def _restore_stack_files(name: str, compose_yaml: str, env_json: str) -> None:
    if not STACK_NAME.match(name or ''):
        return
    folder = os.path.join(Config.STACKS_DIR, name)
    compose = os.path.join(folder, 'docker-compose.yml')
    env = os.path.join(folder, '.env')
    if compose_yaml and not os.path.exists(compose):
        os.makedirs(folder, exist_ok=True)
        with open(compose, 'w') as f:
            f.write(compose_yaml)
    if not (os.path.isdir(folder) and env_json) or os.path.exists(env):
        return
    try:
        values = json.loads(env_json)
    except ValueError:
        return
    lines = []
    for key, value in (values or {}).items():
        value = str(value)
        if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', str(key)) or '\n' in value or "'" in value:
            continue  # the stack API refuses these too
        lines.append(f"{key}='{value}'" if re.search(r'[\s#"$\\]', value) else f"{key}={value}")
    if lines:
        with open(env, 'w') as f:
            f.write('\n'.join(lines) + '\n')


def upgrade() -> None:
    conn = op.get_bind()
    tables = _tables(conn)
    _backup_database(conn, tables)

    for row in _rows(conn, tables, 'containers', 'name, environment'):
        _note(conn, 'container', row['name'], 'managed', 'true')  # a row here means DockerMate managed it
        env = str(row['environment'] or '').strip().lower()
        env = LEGACY_ENVIRONMENTS.get(env, env)
        if env in ENVIRONMENTS:
            _note(conn, 'container', row['name'], 'environment', env)

    for row in _rows(conn, tables, 'volumes', 'name, managed'):
        _note(conn, 'volume', row['name'], 'managed', 'true' if row['managed'] else 'false')

    for row in _rows(conn, tables, 'stacks', 'name, description, compose_yaml, env_vars_json'):
        if row['description']:
            _note(conn, 'stack', row['name'], 'description', row['description'])
        _restore_stack_files(row['name'], row['compose_yaml'], row['env_vars_json'])

    for table in MIRROR_TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}")


def downgrade() -> None:
    # Empty tables with the columns the services of that time needed. Data comes back from the backup.
    op.execute("CREATE TABLE containers (id INTEGER PRIMARY KEY, container_id VARCHAR(64), name VARCHAR(255) NOT NULL, "
               "state VARCHAR(20) NOT NULL, environment VARCHAR(50), image_name VARCHAR(255) NOT NULL)")
    op.execute("CREATE TABLE networks (id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL, managed BOOLEAN NOT NULL DEFAULT 1, purpose TEXT)")
    op.execute("CREATE TABLE volumes (id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL, managed BOOLEAN NOT NULL DEFAULT 1)")
    op.execute("CREATE TABLE images (id INTEGER PRIMARY KEY, image_id VARCHAR(64), repository VARCHAR(255), tag VARCHAR(255))")
    op.execute("CREATE TABLE stacks (id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL, description TEXT, "
               "compose_yaml TEXT NOT NULL DEFAULT '', env_vars_json TEXT)")
    op.execute("CREATE TABLE host_config (id INTEGER PRIMARY KEY)")
    op.execute("CREATE TABLE environments (id INTEGER PRIMARY KEY, name VARCHAR(50))")
    op.execute("CREATE TABLE ssl_certificates (id INTEGER PRIMARY KEY)")
