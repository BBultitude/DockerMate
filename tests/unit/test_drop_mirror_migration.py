"""The migration that drops the Docker mirror tables: keeps what matters, backs up first."""
import glob
import importlib.util
import os

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

MIGRATION = os.path.join(os.path.dirname(__file__), '..', '..', 'migrations', 'versions',
                         'a1b2c3d4e5f6_drop_docker_mirror_tables.py')


@pytest.fixture
def migration(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('drop_mirror', MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.Config, 'STACKS_DIR', str(tmp_path / 'stacks'))
    return module


@pytest.fixture
def engine(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'dockermate.db'}")
    with engine.begin() as c:
        c.execute(sa.text("CREATE TABLE annotations (id INTEGER PRIMARY KEY, kind VARCHAR(20) NOT NULL, "
                          "name VARCHAR(255) NOT NULL, key VARCHAR(50) NOT NULL, value TEXT, "
                          "UNIQUE (kind, name, key))"))
        for table in ('networks', 'images', 'host_config', 'environments', 'ssl_certificates'):
            c.execute(sa.text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        c.execute(sa.text("CREATE TABLE containers (id INTEGER PRIMARY KEY, name TEXT, environment TEXT)"))
        c.execute(sa.text("CREATE TABLE volumes (id INTEGER PRIMARY KEY, name TEXT, managed BOOLEAN)"))
        c.execute(sa.text("CREATE TABLE stacks (id INTEGER PRIMARY KEY, name TEXT, description TEXT, "
                          "compose_yaml TEXT, env_vars_json TEXT)"))
    return engine


def run_upgrade(engine, migration):
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()


def notes(engine):
    with engine.connect() as c:
        return {(r.kind, r.name, r.key): r.value for r in c.execute(sa.text("SELECT * FROM annotations"))}


def test_data_is_kept_backed_up_and_tables_dropped(engine, migration, tmp_path):
    with engine.begin() as c:
        c.execute(sa.text("INSERT INTO containers (name, environment) VALUES ('web', 'PROD'), ('old', 'STG'), "
                          "('odd', 'sandbox'), ('plain', NULL)"))
        c.execute(sa.text("INSERT INTO volumes (name, managed) VALUES ('mine', 1), ('theirs', 0)"))
        c.execute(sa.text("INSERT INTO stacks (name, description, compose_yaml, env_vars_json) VALUES "
                          "('blog', 'my blog', 'services: {}', '{\"TOKEN\": \"a b\", \"BAD KEY\": \"x\"}')"))
        # a note the live code already wrote must win over the old row
        c.execute(sa.text("INSERT INTO annotations (kind, name, key, value) VALUES ('container', 'web', 'environment', 'dev')"))

    run_upgrade(engine, migration)

    found = notes(engine)
    assert found[('container', 'web', 'environment')] == 'dev'
    assert found[('container', 'old', 'environment')] == 'test'
    assert ('container', 'odd', 'environment') not in found and ('container', 'plain', 'environment') not in found
    assert found[('container', 'plain', 'managed')] == 'true'
    assert found[('volume', 'mine', 'managed')] == 'true' and found[('volume', 'theirs', 'managed')] == 'false'
    assert found[('stack', 'blog', 'description')] == 'my blog'

    stack_dir = tmp_path / 'stacks' / 'blog'
    assert (stack_dir / 'docker-compose.yml').read_text() == 'services: {}'
    assert (stack_dir / '.env').read_text() == "TOKEN='a b'\n"  # the key with a space is refused

    remaining = {r[0] for r in engine.connect().execute(sa.text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert remaining == {'annotations'}

    backups = glob.glob(str(tmp_path / 'backups' / 'dockermate-before-v3-*.db'))
    assert len(backups) == 1
    with sa.create_engine(f"sqlite:///{backups[0]}").connect() as c:
        assert c.execute(sa.text("SELECT count(*) FROM containers")).scalar() == 4  # the copy still has the old data


def test_existing_stack_files_are_not_overwritten(engine, migration, tmp_path):
    folder = tmp_path / 'stacks' / 'blog'
    folder.mkdir(parents=True)
    (folder / 'docker-compose.yml').write_text('services: {web: {image: x}}')
    (folder / '.env').write_text('KEEP=1\n')
    with engine.begin() as c:
        c.execute(sa.text("INSERT INTO stacks (name, compose_yaml, env_vars_json) VALUES ('blog', 'old', '{\"A\": \"b\"}')"))

    run_upgrade(engine, migration)

    assert (folder / 'docker-compose.yml').read_text() == 'services: {web: {image: x}}'
    assert (folder / '.env').read_text() == 'KEEP=1\n'


def test_empty_database_needs_no_backup(engine, migration, tmp_path):
    run_upgrade(engine, migration)
    assert not (tmp_path / 'backups').exists()
