"""
Tests for VolumeManager: volumes are read live from Docker, 'managed' comes from the
DockerMate label or an adopt note, prune only touches managed volumes, and backup /
restore run `tar` in a helper container. A fake Docker client stands in for the daemon.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

from backend.models.annotation import Annotation
from backend.models.database import SessionLocal, init_db
from backend.services import volume_manager
from backend.services.volume_manager import VolumeManager
from backend.utils.exceptions import ValidationError, VolumeInUseError


class FakeVolume:
    def __init__(self, name, managed=False):
        self.name = name
        self.attrs = {'Name': name, 'Driver': 'local', 'Mountpoint': f'/var/lib/docker/volumes/{name}/_data',
                      'Labels': {'com.dockermate.managed': 'true'} if managed else {},
                      'CreatedAt': '2026-01-01T00:00:00Z'}
        self.remove = MagicMock()


def fake_container(name, volume=None):
    c = MagicMock()
    c.id, c.name = f'id-{name}', f'/{name}'
    c.attrs = {'Mounts': [{'Type': 'volume', 'Name': volume, 'Destination': '/data', 'RW': True}] if volume else []}
    return c


@pytest.fixture
def db():
    init_db()
    session = SessionLocal()
    yield session
    session.query(Annotation).delete()
    session.commit()
    session.close()


@pytest.fixture
def docker(db, tmp_path, monkeypatch):
    volume_manager._df_cache['at'] = 0.0
    monkeypatch.setattr(volume_manager.Config, 'EXPORTS_DIR', str(tmp_path))
    client = MagicMock()
    client.volumes.list.return_value = []
    client.containers.list.return_value = []
    client.df.return_value = {'Volumes': []}
    with patch.object(volume_manager, 'get_docker_client', return_value=client):
        yield client


def test_list_reports_managed_from_label_or_adopt_note_and_sizes_from_df(docker):
    ours, theirs = FakeVolume('ours', managed=True), FakeVolume('theirs')
    docker.volumes.list.return_value = [ours, theirs]
    docker.volumes.get.side_effect = lambda n: {'ours': ours, 'theirs': theirs}[n]
    docker.df.return_value = {'Volumes': [{'Name': 'ours', 'UsageData': {'Size': 2048, 'RefCount': 1}},
                                          {'Name': 'theirs', 'UsageData': {'Size': -1}}]}
    with VolumeManager() as m:
        by_name = {v['name']: v for v in m.list_volumes()['volumes']}
        assert (by_name['ours']['managed'], by_name['theirs']['managed']) == (True, False)
        assert (by_name['ours']['size_bytes'], by_name['theirs']['size_bytes']) == (2048, None)

        m.adopt_volume('theirs')
        assert m.get_volume('theirs')['volume']['managed'] is True
        m.release_volume('ours')  # a note overrides the label
        assert m.get_volume('ours')['volume']['managed'] is False


def test_prune_removes_only_unused_managed_volumes(docker):
    unused_ours, unused_theirs, used_ours = FakeVolume('old', True), FakeVolume('external'), FakeVolume('live', True)
    docker.volumes.list.return_value = [unused_ours, unused_theirs, used_ours]
    docker.containers.list.return_value = [fake_container('web', volume='live')]

    with VolumeManager() as m:
        result = m.prune_unused_volumes()

    assert result['volumes_deleted'] == ['old']
    assert result['skipped_external'] == ['external']
    unused_ours.remove.assert_called_once()
    unused_theirs.remove.assert_not_called()
    used_ours.remove.assert_not_called()


def test_backup_runs_tar_in_a_helper_container_and_names_the_archive(docker, tmp_path):
    vol = FakeVolume('data')
    docker.volumes.get.return_value = vol

    def run_helper(image, command, **kwargs):
        open(tmp_path / command[2].split('/')[-1], 'wb').write(b'archive')  # the tar the helper would write
    docker.containers.run.side_effect = run_helper

    with VolumeManager() as m:
        result = m.backup_volume('data')

    image, command = docker.containers.run.call_args.args
    kwargs = docker.containers.run.call_args.kwargs
    assert image == 'alpine' and command[:2] == ['tar', 'czf'] and command[-3:] == ['-C', '/data', '.']
    assert kwargs['volumes']['data'] == {'bind': '/data', 'mode': 'ro'}  # source is read-only
    assert result['file'].startswith('data-') and result['file'].endswith('.tar.gz')
    assert result['size_bytes'] == 7 and command[2] == f"/backup/{result['file']}"


def test_restore_validates_the_file_and_refuses_a_volume_in_use(docker, tmp_path):
    docker.volumes.get.return_value = FakeVolume('data')
    (tmp_path / 'data-1.tar.gz').write_bytes(b'x')

    with VolumeManager() as m:
        for bad in ('../etc/passwd', 'sub/dir.tar.gz', 'notes.txt', '', 'missing.tar.gz'):
            with pytest.raises(ValidationError):
                m.restore_volume('data', bad)
        docker.containers.run.assert_not_called()

        docker.containers.list.return_value = [fake_container('db', volume='data')]
        with pytest.raises(VolumeInUseError):
            m.restore_volume('data', 'data-1.tar.gz')
        docker.containers.run.assert_not_called()

        docker.containers.list.return_value = []
        m.restore_volume('data', 'data-1.tar.gz')
        command = docker.containers.run.call_args.args[1]
        assert command == ['tar', 'xzf', '/backup/data-1.tar.gz', '-C', '/data']
        assert docker.containers.run.call_args.kwargs['volumes']['data']['mode'] == 'rw'


def test_list_backups_returns_archives_newest_first_and_ignores_other_files(docker, tmp_path):
    for name, mtime in (('a-1.tar.gz', 100), ('b-2.tar.gz', 200)):
        path = tmp_path / name
        path.write_bytes(b'x')
        os.utime(path, (mtime, mtime))
    (tmp_path / 'notes.txt').write_text('ignore me')

    with VolumeManager() as m:
        result = m.list_backups()

    assert [b['file'] for b in result['backups']] == ['b-2.tar.gz', 'a-1.tar.gz']


def test_delete_refuses_a_volume_in_use_without_force(docker):
    docker.volumes.get.return_value = FakeVolume('data')
    docker.containers.list.return_value = [fake_container('db', volume='data')]

    with VolumeManager() as m:
        with pytest.raises(VolumeInUseError):
            m.delete_volume('data')


# ---- look inside (read-only) -------------------------------------------------------------

def _helper(output, code=0):
    helper = MagicMock()
    helper.wait.return_value = {'StatusCode': code}
    helper.logs.return_value = output.encode()
    return helper


def _entry(kind, size, path):
    return f"ENTRY|{kind}|{size}|1767225600|./{path}\n"


def test_looking_inside_a_volume_reports_size_entries_and_what_it_looks_like(docker):
    vol = FakeVolume('pgdata')
    docker.volumes.list.return_value = [vol]
    docker.volumes.get.side_effect = lambda n: vol
    docker.containers.run.return_value = _helper(
        "FILES 3\nSIZEKB 12\nENTRIES 2\n" + _entry('directory', 4096, 'base') + _entry('regular file', 3, 'PG_VERSION')
        + "stat: noise on stderr that must be ignored\n")
    near = MagicMock()
    near.name, near.status = '/db-1', 'exited'
    near.attrs = {'Created': '2026-01-01T00:00:20.123456789Z'}   # 20 s after the volume
    far = MagicMock()
    far.name, far.status = '/other', 'running'
    far.attrs = {'Created': '2026-03-01T00:00:00Z'}
    docker.containers.list.return_value = [near, far]

    with VolumeManager() as m:
        result = m.inspect_contents('pgdata')

    assert result['looks_like'] == 'PostgreSQL data' and result['file_count'] == 3 and result['size_bytes'] == 12 * 1024
    assert [(e['path'], e['type']) for e in result['entries']] == [('base', 'folder'), ('PG_VERSION', 'file')]
    assert result['created_near'] == ['db-1 (exited)'] and result['truncated'] is False
    assert result['host_command'] == 'sudo ls -la /var/lib/docker/volumes/pgdata/_data'
    kwargs = docker.containers.run.call_args.kwargs
    assert kwargs['volumes'] == {'pgdata': {'bind': '/data', 'mode': 'ro'}} and kwargs['network_mode'] == 'none'
    docker.containers.run.return_value.remove.assert_called_once_with(force=True)


def test_a_long_listing_is_marked_truncated_and_unknown_data_has_no_guess(docker):
    vol = FakeVolume('misc')
    docker.volumes.list.return_value = [vol]
    docker.volumes.get.side_effect = lambda n: vol
    docker.containers.run.return_value = _helper("FILES 900\nSIZEKB 1\nENTRIES 500\n" + _entry('regular file', 1, 'a.txt'))
    with VolumeManager() as m:
        result = m.inspect_contents('misc')
    assert result['truncated'] is True and result['looks_like'] is None


def test_a_failing_or_slow_helper_gives_a_clear_error_and_is_removed(docker):
    from backend.utils.exceptions import DockerConnectionError
    vol = FakeVolume('bad')
    docker.volumes.list.return_value = [vol]
    docker.volumes.get.side_effect = lambda n: vol
    with VolumeManager() as m:
        docker.containers.run.return_value = _helper("cd: can't cd to /data", code=1)
        with pytest.raises(DockerConnectionError, match="Could not read the volume"):
            m.inspect_contents('bad')
        slow = _helper('')
        slow.wait.side_effect = Exception('Read timed out')
        docker.containers.run.return_value = slow
        with pytest.raises(DockerConnectionError, match='took longer'):
            m.inspect_contents('bad')
    slow.kill.assert_called_once()
    slow.remove.assert_called_once_with(force=True)
