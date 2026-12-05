"""
Regression tests for the shared recreate flow in ContainerManager
(update / retag / reconfigure / rollback). Mocked Docker, no daemon needed.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest
from docker.errors import APIError

from backend.models.update_history import UpdateHistory
from backend.services.container_manager import ContainerManager
from backend.utils.exceptions import ContainerOperationError

BASE_CFG = {'env_vars': [], 'labels': {}}


def _old_container(**attrs):
    """A running container whose inspect data is ``attrs`` (Config/HostConfig/Mounts/Image)."""
    old = MagicMock(status='running', id='abcdef123456' + '0' * 52)
    old.attrs = {'Config': {}, 'HostConfig': {}, 'Image': 'sha256:old', **attrs}
    return old


def _recreate_body(old, cfg, client=None, first_net=None):
    return ContainerManager(db=MagicMock())._build_recreate_body(client or MagicMock(), old, 'app:2', cfg, first_net)


def test_failed_recreate_restores_old_container():
    """If create/start fails, the old container is renamed back and restarted, not lost."""
    manager = ContainerManager(db=MagicMock())
    old = _old_container()
    client = MagicMock()
    client.api.create_container_from_config.side_effect = APIError("boom")

    with pytest.raises(ContainerOperationError):
        manager._replace_container(client, old, 'web', 'nginx:latest', {**BASE_CFG, 'networks': []})

    assert old.rename.call_args_list == [call('web-old'), call('web')]
    old.start.assert_called_once()
    old.remove.assert_not_called()


def test_recreate_keeps_custom_network_and_removes_old_on_success():
    manager = ContainerManager(db=MagicMock())
    old = _old_container()
    client = MagicMock()
    cfg = {**BASE_CFG, 'networks': ['bridge', 'app-net', 'db-net']}

    new = manager._replace_container(client, old, 'web', 'nginx:latest', cfg)

    body = client.api.create_container_from_config.call_args.args[0]
    assert body['HostConfig']['NetworkMode'] == 'app-net'
    assert {c.args[0] for c in client.networks.get.call_args_list} == {'db-net', 'bridge'}
    new.start.assert_called_once()
    old.remove.assert_called_once()


@patch('backend.services.container_manager.get_docker_client')
def test_rollback_uses_saved_image_id_when_tag_moved(mock_get_client, test_db_session):
    """Same-tag update: rollback must go to the saved old image ID, not the moved tag."""
    db = test_db_session
    db.add(UpdateHistory(
        container_id='c1', container_name='web', old_image='nginx:latest',
        new_image='nginx:latest', old_image_id='sha256:old', status='success',
    ))
    db.commit()

    client = MagicMock()
    old_image = MagicMock()
    client.images.get.return_value = old_image
    current = MagicMock()
    current.attrs = {'Config': {'Image': 'nginx:latest'}, 'Image': 'sha256:new', 'HostConfig': {}}
    client.containers.get.return_value = current
    mock_get_client.return_value = client

    manager = ContainerManager(db=db)
    manager._resolve_managed = MagicMock(
        return_value=SimpleNamespace(container_id='c1', name='web', image_name='nginx:latest'))
    manager._replace_container = MagicMock(return_value=MagicMock(id='new-id'))

    result = manager.rollback_container('web')

    client.images.get.assert_called_once_with('sha256:old')
    old_image.tag.assert_called_once_with('nginx', 'latest')
    assert manager._replace_container.call_args.args[3] == 'nginx:latest'
    assert result['status'] == 'success'


def test_recreate_keeps_settings_dockermate_does_not_manage():
    """Command, entrypoint, capabilities, devices and tmpfs of the old container survive."""
    old = _old_container(
        Config={'Cmd': ['sleep', '3600'], 'Entrypoint': ['/init'], 'User': '1000', 'WorkingDir': '/srv'},
        HostConfig={'CapAdd': ['NET_ADMIN'], 'Devices': [{'PathOnHost': '/dev/net/tun'}], 'Tmpfs': {'/run': ''},
                    'RestartPolicy': {'Name': 'always', 'MaximumRetryCount': 0}},
    )
    body = _recreate_body(old, {**BASE_CFG, 'restart_name': 'always'})

    assert (body['Cmd'], body['Entrypoint'], body['User'], body['WorkingDir']) == (['sleep', '3600'], ['/init'], '1000', '/srv')
    assert body['Image'] == 'app:2'
    host = body['HostConfig']
    assert host['CapAdd'] == ['NET_ADMIN'] and host['Tmpfs'] == {'/run': ''} and host['Devices']
    assert host['RestartPolicy'] == {'Name': 'always', 'MaximumRetryCount': 0}


def test_recreate_does_not_pin_old_image_defaults():
    """Env, command and entrypoint that only came from the old image must not override the new one."""
    client = MagicMock()
    client.images.get.return_value.attrs = {'Config': {
        'Env': ['PATH=/old', 'NGINX_VERSION=1.0'], 'Cmd': ['nginx'], 'Entrypoint': ['/entry.sh']}}
    old = _old_container(Config={'Cmd': ['nginx'], 'Entrypoint': ['/mine.sh']})
    cfg = {**BASE_CFG, 'env_vars': ['PATH=/old', 'NGINX_VERSION=1.0', 'MY=1']}

    body = _recreate_body(old, cfg, client)

    assert body['Env'] == ['MY=1']
    assert 'Cmd' not in body
    assert body['Entrypoint'] == ['/mine.sh']


def test_recreate_keeps_anonymous_volumes_but_not_named_ones_the_user_dropped():
    anon = 'a' * 64
    old = _old_container(Mounts=[
        {'Type': 'volume', 'Name': anon, 'Destination': '/data'},
        {'Type': 'volume', 'Name': 'dropped', 'Destination': '/gone'},
    ])
    body = _recreate_body(old, {**BASE_CFG, 'binds': ['/host:/conf:ro']})

    assert body['HostConfig']['Binds'] == ['/host:/conf:ro', f'{anon}:/data']


def test_recreate_port_override_replaces_old_bindings_and_exposes_them():
    old = _old_container(
        Config={'ExposedPorts': {'80/tcp': {}}},
        HostConfig={'PortBindings': {'80/tcp': [{'HostIp': '', 'HostPort': '8080'}]}},
    )
    body = _recreate_body(old, {**BASE_CFG, 'port_bindings': {'80/tcp': 9090}})

    assert body['HostConfig']['PortBindings'] == {'80/tcp': [{'HostIp': '', 'HostPort': '9090'}]}
    assert body['ExposedPorts'] == {'80/tcp': {}}


def test_recreate_raised_memory_limit_clears_old_swap_limit():
    old = _old_container(HostConfig={'Memory': 100, 'MemorySwap': 200})
    body = _recreate_body(old, {**BASE_CFG, 'memory': 500})

    assert body['HostConfig']['Memory'] == 500 and body['HostConfig']['MemorySwap'] == 0


@patch('backend.services.container_manager.get_docker_client')
def test_update_of_digest_pinned_container_is_refused_with_a_clear_message(mock_get_client):
    from backend.utils.exceptions import ValidationError
    client = MagicMock()
    client.containers.get.return_value = _old_container(Config={'Image': 'app@sha256:abc'})
    mock_get_client.return_value = client
    manager = ContainerManager(db=MagicMock())
    manager._resolve_managed = MagicMock(
        return_value=SimpleNamespace(container_id='c1', name='web', image_name='app@sha256:abc'))

    with pytest.raises(ValidationError, match='pinned to an image digest'):
        manager._swap_image('web', None)
    client.images.pull.assert_not_called()
