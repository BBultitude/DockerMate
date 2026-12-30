"""API error responses: bad stack names are a plain 404, and unexpected errors never leak their text."""

from unittest.mock import patch

from backend.api.errors import UNEXPECTED_ERROR
from tests.unit.test_api_protected import client  # noqa: F401 (fixture)
from tests.unit.test_container_manager import db, docker  # noqa: F401 (fixtures)


def test_a_stack_name_with_dots_and_slashes_is_not_found(client):  # noqa: F811
    for path in ('/api/stacks/..%2f..%2fetc', '/api/stacks/%2e%2e'):
        assert client.get(path).status_code == 404


def test_an_unexpected_error_returns_the_generic_message(client):  # noqa: F811
    with patch('backend.api.containers.ContainerManager', side_effect=RuntimeError('secret path /srv/x')):
        response = client.get('/api/containers')
    body = response.get_json()
    assert response.status_code == 500
    assert body['error'] == UNEXPECTED_ERROR
    assert 'secret' not in response.get_data(as_text=True)
