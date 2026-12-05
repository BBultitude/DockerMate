"""
API tests for protected (prod) containers: destructive actions need ?confirm=<name>
(or "confirm" in the JSON body), and update-all leaves them alone.
"""

from unittest.mock import MagicMock, patch

import pytest

from app import app as flask_app
from backend.auth.session_manager import SessionManager
from backend.extensions import limiter
from backend.services import container_manager
from backend.services.container_manager import ContainerManager
from tests.unit.test_container_manager import db, docker, fake_container, serve  # noqa: F401 (fixtures)


@pytest.fixture
def client(docker):  # noqa: F811
    flask_app.config['WTF_CSRF_ENABLED'] = False
    limiter.enabled = False  # the shared 30/minute mutation limit would trip across the whole test session
    c = flask_app.test_client()
    c.set_cookie('auth_session', SessionManager.create_session())
    yield c
    limiter.enabled = True


@pytest.mark.parametrize('method, path', [
    ('post', '/api/containers/db/stop'),
    ('post', '/api/containers/db/restart'),
    ('post', '/api/containers/db/start'),
    ('delete', '/api/containers/db?force=true'),
])
def test_prod_container_needs_its_name_repeated(client, docker, method, path):  # noqa: F811
    db_container = fake_container('db', env_label='prod')
    serve(docker, db_container)

    refused = getattr(client, method)(path)
    assert refused.status_code == 400
    assert 'protected' in refused.get_json()['error']
    db_container.stop.assert_not_called()
    db_container.restart.assert_not_called()
    db_container.remove.assert_not_called()

    sep = '&' if '?' in path else '?'
    allowed = getattr(client, method)(f'{path}{sep}confirm=db')
    assert allowed.status_code == 200


def test_confirm_can_also_come_in_the_json_body(client, docker):  # noqa: F811
    db_container = fake_container('db', env_label='prod')
    serve(docker, db_container)

    assert client.post('/api/containers/db/stop', json={'confirm': 'nope'}).status_code == 400
    assert client.post('/api/containers/db/stop', json={'confirm': 'db'}).status_code == 200


def test_other_environments_need_no_confirmation(client, docker):  # noqa: F811
    serve(docker, fake_container('toy', env_label='dev'), fake_container('untagged'))

    assert client.post('/api/containers/toy/stop').status_code == 200
    assert client.post('/api/containers/untagged/restart').status_code == 200


def test_leaving_prod_needs_the_name_too(client, docker):  # noqa: F811
    serve(docker, fake_container('db', env_label='prod'))

    assert client.patch('/api/containers/db', json={'environment': 'dev'}).status_code == 400
    assert client.patch('/api/containers/db', json={'environment': 'dev', 'confirm': 'db'}).status_code == 200


def test_update_all_skips_protected_containers_and_ones_without_updates(client, docker):  # noqa: F811
    serve(docker, fake_container('db', env_label='prod'), fake_container('toy', env_label='dev'),
          fake_container('uptodate', env_label='dev'))
    docker.containers.list.return_value[2].attrs['Config']['Image'] = 'redis:7'  # not flagged below

    updates = [{'full_name': 'nginx:latest'}]
    with patch('backend.api.containers.ImageManager') as image_manager_class, \
            patch.object(ContainerManager, 'update_container_image',
                         return_value={'old_image': 'nginx:latest', 'new_image': 'nginx:latest'}) as update:
        image_manager_class.return_value.__enter__.return_value.images_with_updates.return_value = updates
        response = client.post('/api/containers/update-all')

    data = response.get_json()['data']
    assert [u['name'] for u in data['updated']] == ['toy']
    assert {s['name']: s['reason'] for s in data['skipped']} == {
        'db': 'protected (prod): update it on its own', 'uptodate': 'no update available'}
    update.assert_called_once_with('toy')


def test_importing_a_prod_tagged_container_needs_its_name_repeated(client, docker):  # noqa: F811
    serve(docker, fake_container('legacy', env_label='prod'))

    refused = client.post('/api/containers/legacy/import')

    assert refused.status_code == 400
    assert 'protected' in refused.get_json()['error']
