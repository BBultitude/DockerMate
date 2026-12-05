"""/api/health must tell Docker's HEALTHCHECK when the Docker socket is unreachable."""

from unittest.mock import patch

import pytest

from app import app as flask_app


@pytest.fixture
def client():
    return flask_app.test_client()


@pytest.mark.parametrize('docker_ok, status, word', [(True, 200, 'healthy'), (False, 503, 'unhealthy')])
def test_health_follows_docker_connection(client, docker_ok, status, word):
    with patch('app.check_docker_connection', return_value=docker_ok):
        response = client.get('/api/health')

    assert response.status_code == status
    assert response.get_json()['status'] == word
