"""
Helpers for the annotations table (see backend/models/annotation.py).

    notes = annotations.all_for(db, 'network')        # {name: {key: value}}
    annotations.set_value(db, 'network', 'apps', 'purpose', 'web services')
    annotations.set_value(db, 'network', 'apps', 'purpose', None)   # remove one key
    annotations.forget(db, 'network', 'apps')          # remove everything for a name

    annotations.is_managed(labels, notes)  # DockerMate created it, or you adopted it
"""

from typing import Dict, Optional

from backend.models.annotation import Annotation

MANAGED_LABEL = 'com.dockermate.managed'


def all_for(db, kind: str) -> Dict[str, Dict[str, str]]:
    """Every note of one kind, grouped by name."""
    result: Dict[str, Dict[str, str]] = {}
    for row in db.query(Annotation).filter_by(kind=kind).all():
        result.setdefault(row.name, {})[row.key] = row.value
    return result


def set_value(db, kind: str, name: str, key: str, value: Optional[str]) -> None:
    """Set one note, or remove it when value is None."""
    row = db.query(Annotation).filter_by(kind=kind, name=name, key=key).first()
    if value is None:
        if row:
            db.delete(row)
    elif row:
        row.value = str(value)
    else:
        db.add(Annotation(kind=kind, name=name, key=key, value=str(value)))
    db.commit()


def forget(db, kind: str, name: str) -> None:
    """Remove all notes for a name (call when the Docker object is deleted)."""
    db.query(Annotation).filter_by(kind=kind, name=name).delete()
    db.commit()


def is_managed(labels: Optional[Dict[str, str]], notes: Optional[Dict[str, str]]) -> bool:
    """Managed = an explicit note wins; otherwise DockerMate's own label on a resource it created."""
    notes = notes or {}
    if 'managed' in notes:
        return notes['managed'] == 'true'
    return (labels or {}).get(MANAGED_LABEL) == 'true'
