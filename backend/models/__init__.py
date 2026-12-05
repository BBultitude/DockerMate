"""
Database Models Package

DockerMate keeps only its own data in SQLite; what exists in Docker is read live
from Docker (see DESIGN-v3.md).

Models:
    User, Session: login
    Annotation: our notes about Docker things (environment tag, managed flag, ...)
    IPReservation: reserved IP ranges, keyed by network name
    UpdateHistory: container update/rollback log
    HealthMetric, ContainerHealth: health history (import them from their modules)

Usage:
    from backend.models import init_db, SessionLocal, User

    init_db()
    db = SessionLocal()
    try:
        user = db.query(User).first()
    finally:
        db.close()
"""

from backend.models.database import (
    engine,
    SessionLocal,
    Base,
    get_db,
    init_db,
    get_db_info,
    reset_database
)

from backend.models.user import User
from backend.models.session import Session
from backend.models.annotation import Annotation
from backend.models.ip_reservation import IPReservation
from backend.models.update_history import UpdateHistory

__all__ = [
    'engine',
    'SessionLocal',
    'Base',
    'get_db',
    'init_db',
    'get_db_info',
    'reset_database',
    'User',
    'Session',
    'Annotation',
    'IPReservation',
    'UpdateHistory',
]
