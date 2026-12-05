"""manage.py export-notes / import-notes round trip, and the health models creating their tables."""
import json
import sys

import sqlalchemy as sa

from backend.models.annotation import Annotation
from backend.models.database import Base, SessionLocal, init_db


def test_notes_survive_export_and_import(tmp_path, monkeypatch):
    import manage
    init_db()
    db = SessionLocal()
    db.query(Annotation).delete()
    db.add_all([Annotation(kind='container', name='pihole', key='environment', value='prod'),
                Annotation(kind='network', name='apps', key='managed', value='true')])
    db.commit()

    saved = tmp_path / 'notes.json'
    monkeypatch.setattr(sys, 'argv', ['manage.py', 'export-notes', str(saved)])
    manage.export_notes()
    assert {(r['kind'], r['name'], r['key'], r['value']) for r in json.loads(saved.read_text())} == {
        ('container', 'pihole', 'environment', 'prod'), ('network', 'apps', 'managed', 'true')}

    db.query(Annotation).delete()  # a database reset
    db.commit()
    monkeypatch.setattr(sys, 'argv', ['manage.py', 'import-notes', str(saved)])
    manage.import_notes()

    db.expire_all()
    assert db.query(Annotation).filter_by(name='pihole', key='environment').one().value == 'prod'
    assert db.query(Annotation).count() == 2
    db.query(Annotation).delete()
    db.commit()
    db.close()


def test_health_models_create_their_tables():
    import backend.models.container_health  # noqa: F401
    import backend.models.health_metric  # noqa: F401
    engine = sa.create_engine('sqlite://')
    Base.metadata.create_all(engine)  # used to fail: the same index was declared twice
    assert {'health_metrics', 'container_health'} <= set(sa.inspect(engine).get_table_names())
