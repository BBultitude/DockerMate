"""
Regression tests for the shared recreate flow in ContainerManager
(update / retag / reconfigure / rollback). Mocked Docker, no daemon needed.
"""

from unittest.mock import MagicMock, call, patch

import pytest
from docker.errors import APIError

from backend.models.container import Container
from backend.models.update_history import UpdateHistory
from backend.services.container_manager import ContainerManager
from backend.utils.exceptions import ContainerOperationError

BASE_CFG = {'env_vars': [], 'labels': {}}


def test_failed_recreate_restores_old_container():
    """If create/start fails, the old container is renamed back and restarted, not lost."""
    manager = ContainerManager(db=MagicMock())
    old = MagicMock(status='running')
    client = MagicMock()
    client.containers.create.side_effect = APIError("boom")

    with pytest.raises(ContainerOperationError):
        manager._replace_container(client, old, 'web', 'nginx:latest', {**BASE_CFG, 'networks': []})

    assert old.rename.call_args_list == [call('web-old'), call('web')]
    old.start.assert_called_once()
    old.remove.assert_not_called()


def test_recreate_keeps_custom_network_and_removes_old_on_success():
    manager = ContainerManager(db=MagicMock())
    old = MagicMock(status='running')
    client = MagicMock()
    cfg = {**BASE_CFG, 'networks': ['bridge', 'app-net', 'db-net']}

    new = manager._replace_container(client, old, 'web', 'nginx:latest', cfg)

    create_kwargs = client.containers.create.call_args.kwargs
    assert create_kwargs['network'] == 'app-net'
    assert {c.args[0] for c in client.networks.get.call_args_list} == {'db-net', 'bridge'}
    new.start.assert_called_once()
    old.remove.assert_called_once()


@patch('backend.services.container_manager.get_docker_client')
def test_rollback_uses_saved_image_id_when_tag_moved(mock_get_client, test_db_session):
    """Same-tag update: rollback must go to the saved old image ID, not the moved tag."""
    db = test_db_session
    db.add(Container(container_id='c1', name='web', state='running', image_name='nginx:latest'))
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
    manager._replace_container = MagicMock(return_value=MagicMock(id='new-id'))
    manager._sync_database_state = MagicMock()

    result = manager.rollback_container('web')

    client.images.get.assert_called_once_with('sha256:old')
    old_image.tag.assert_called_once_with('nginx', 'latest')
    assert manager._replace_container.call_args.args[3] == 'nginx:latest'
    assert result['status'] == 'success'
