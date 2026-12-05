"""
Regression tests for the Phase 1 fixes: reset-password revokes sessions,
login limiter counts only failed logins, recreate memory limit is bytes.
"""

import sys
from unittest.mock import MagicMock

import pytest

from app import app as flask_app
from backend.auth.password_manager import PasswordManager
from backend.auth.session_manager import SessionManager
from backend.extensions import limiter
from backend.models.database import SessionLocal, init_db
from backend.models.session import Session as SessionModel
from backend.models.user import User
from backend.services.container_manager import ContainerManager


@pytest.fixture
def user_in_app_db():
    """Admin user in the app's (temporary) database; cleaned up afterwards."""
    init_db()
    db = SessionLocal()
    db.query(SessionModel).delete()  # sessions other tests left in the shared temporary database
    db.add(User(username='admin', password_hash=PasswordManager.hash_password('TestPassword123')))
    db.commit()
    yield db
    db.query(SessionModel).delete()
    db.query(User).delete()
    db.commit()
    db.close()


def test_reset_password_signs_out_every_session(user_in_app_db, monkeypatch):
    import manage
    SessionManager.create_session()
    SessionManager.create_session()
    assert user_in_app_db.query(SessionModel).count() == 2

    monkeypatch.setattr(sys, 'argv', ['manage.py', 'reset-password', '--temp'])
    manage.reset_password()

    user_in_app_db.expire_all()
    assert user_in_app_db.query(SessionModel).count() == 0


def test_login_limit_counts_only_failed_logins(user_in_app_db):
    flask_app.config['WTF_CSRF_ENABLED'] = False
    client = flask_app.test_client()
    limiter.enabled = True
    limiter.reset()
    try:
        for _ in range(6):  # more than the 5 allowed failures: correct logins are free
            assert client.post('/api/auth/login', json={'password': 'TestPassword123'}).status_code == 200

        limiter.reset()
        codes = [client.post('/api/auth/login', json={'password': 'wrong-password'}).status_code
                 for _ in range(6)]
        assert codes == [401] * 5 + [429]
    finally:
        limiter.reset()
        limiter.enabled = False


def test_recreate_memory_limit_is_bytes_and_checked_against_host():
    manager = ContainerManager(db=MagicMock())
    manager._check_hardware_limits = MagicMock()
    cfg = {'labels': {}}

    manager._apply_recreate_overrides(cfg, None, None, None, None, None, None, 512 * 1024 * 1024, None)

    assert cfg['memory'] == 512 * 1024 * 1024
    manager._check_hardware_limits.assert_called_once_with(None, 512 * 1024 * 1024)


def test_health_endpoint_answers_200_and_reports_a_failed_check_instead_of_hiding_it():
    from unittest.mock import patch
    from backend.api import system

    flask_app.config['WTF_CSRF_ENABLED'] = False
    client = flask_app.test_client()
    client.set_cookie('auth_session', SessionManager.create_session())
    system._health_cache['payload'] = None  # don't reuse a cached result from another test

    with patch('backend.utils.docker_client.get_docker_client', side_effect=Exception('docker is down')):
        response = client.get('/api/system/health')

    assert response.status_code == 200
    body = response.get_json()
    assert body['checks']['docker'] == 'error'
    assert body['status'] == 'unhealthy'
    system._health_cache['payload'] = None
