"""
Tests for ContainerManager: containers are read live from Docker. What is "managed"
comes from the DockerMate label or an adopt note, the environment tag (dev/test/prod)
is a note with the creation label as fallback, and 'prod' means protected.
A fake Docker client stands in for the daemon.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from docker.errors import APIError, NotFound

from backend.models.annotation import Annotation
from backend.models.database import SessionLocal, init_db
from backend.models.update_history import UpdateHistory
from backend.services import container_manager
from backend.services.container_manager import ContainerManager, normalize_environment
from backend.utils.exceptions import ContainerNotFoundError, ContainerOperationError, ValidationError


def fake_container(name, managed=True, status='running', env_label=None, ports=None, binds=None, cid=None):
    labels = {}
    if managed:
        labels['com.dockermate.managed'] = 'true'
    if env_label:
        labels['com.dockermate.environment'] = env_label
    c = MagicMock()
    c.id = cid or f'id-{name}'
    c.name = name
    c.status = status
    c.labels = labels
    c.attrs = {
        'Config': {'Image': 'nginx:latest', 'Env': ['A=1'], 'Cmd': None, 'Labels': labels},
        'State': {'Running': status == 'running', 'StartedAt': '2026-01-01T00:00:00Z', 'FinishedAt': '0001-01-01T00:00:00Z'},
        'HostConfig': {'RestartPolicy': {'Name': 'unless-stopped'}, 'NanoCpus': 0, 'Memory': 0,
                       'PortBindings': {f'{c_port}/tcp': [{'HostIp': '', 'HostPort': str(h)}] for c_port, h in (ports or {}).items()}},
        'NetworkSettings': {'Ports': {f'{c_port}/tcp': [{'HostIp': '0.0.0.0', 'HostPort': str(h)}]
                                      for c_port, h in (ports or {}).items()}, 'Networks': {}},
        'Mounts': [{'Source': s, 'Destination': d, 'Mode': 'rw', 'Type': 'bind', 'RW': True} for s, d in (binds or [])],
        'Created': '2026-01-01T00:00:00Z',
    }
    return c


@pytest.fixture
def db():
    init_db()
    session = SessionLocal()
    yield session
    session.query(Annotation).delete()
    session.query(UpdateHistory).delete()
    session.commit()
    session.close()


@pytest.fixture
def docker(db):
    client = MagicMock()
    client.containers.list.return_value = []
    client.containers.get.side_effect = NotFound('no such container')
    client.images.get.return_value = MagicMock()
    hardware = SimpleNamespace(max_containers=3, profile_name='TEST_BOX', cpu_cores=4, ram_gb=8.0)
    with patch.object(container_manager, 'get_docker_client', return_value=client), \
            patch.object(container_manager, 'get_hardware', return_value=hardware):
        yield client


def serve(docker, *containers):
    """Make these the containers the fake daemon knows about."""
    docker.containers.list.return_value = list(containers)
    by_ref = {}
    for c in containers:
        by_ref[c.name] = by_ref[c.id] = c
    docker.containers.get.side_effect = lambda ref: by_ref[ref] if ref in by_ref else (_ for _ in ()).throw(NotFound('x'))


# ---- environment tag -------------------------------------------------------------------

@pytest.mark.parametrize('raw, expected', [
    ('dev', 'dev'), ('DEV', 'dev'), ('Prod', 'prod'), ('PROD', 'prod'),
    ('STG', 'test'), ('staging', 'test'), ('uat', 'test'), ('', None), (None, None),
])
def test_normalize_environment(raw, expected):
    assert normalize_environment(raw) == expected


def test_normalize_environment_rejects_unknown_values_unless_lenient():
    with pytest.raises(ValidationError):
        normalize_environment('qa')
    assert normalize_environment('qa', strict=False) is None


# ---- listing and describing --------------------------------------------------------------

def test_listing_flags_managed_by_label_or_adopt_note_and_reads_everything_live(docker):
    ours = fake_container('web', managed=True, ports={80: 8080}, binds=[('/srv/web', '/usr/share/nginx/html')])
    external = fake_container('plex', managed=False, status='exited')
    serve(docker, ours, external)

    with ContainerManager() as m:
        by_name = {c['name']: c for c in m.list_all_docker_containers()}

        assert (by_name['web']['managed'], by_name['plex']['managed']) == (True, False)
        assert by_name['web']['ports'] == [{'container': '80', 'host': '8080', 'protocol': 'tcp', 'host_ip': '0.0.0.0'}]
        assert by_name['web']['volumes'][0]['source'] == '/srv/web'
        assert by_name['plex']['state'] == 'exited' and by_name['plex']['stopped_at'] is None  # never finished: no 0001 date
        assert [c['name'] for c in m.list_containers()] == ['web']  # managed only

        m.import_container('id-plex')
        assert {c['name'] for c in m.list_containers()} == {'web', 'plex'}


def _image(image_id, *tags):
    return SimpleNamespace(id=image_id, tags=list(tags))


def test_a_container_on_an_older_image_than_its_tag_is_flagged(docker):
    stale = fake_container('stale')
    stale.attrs['Image'] = 'sha256:old'            # created when :latest pointed here
    current = fake_container('current')
    current.attrs['Image'] = 'sha256:new'
    elsewhere = fake_container('elsewhere')
    elsewhere.attrs['Config']['Image'] = 'private/app:1'   # tag not on this host: nothing to compare
    elsewhere.attrs['Image'] = 'sha256:app'
    serve(docker, stale, current, elsewhere)
    docker.images.list.return_value = [_image('sha256:new', 'nginx:latest'), _image('sha256:old')]

    with ContainerManager() as m:
        by_name = {c['name']: c for c in m.list_containers()}

    assert by_name['stale']['image_outdated'] is True
    assert by_name['current']['image_outdated'] is False
    assert by_name['elsewhere']['image_outdated'] is False


def test_a_container_whose_image_the_registry_has_a_newer_version_of_is_flagged(docker, db):
    web = fake_container('web')
    web.attrs['Image'] = 'sha256:abc'
    serve(docker, web)
    docker.images.list.return_value = [_image('sha256:abc', 'nginx:latest')]
    db.add(Annotation(kind='image', name='abc', key='update_available', value='true'))
    db.commit()

    with ContainerManager() as m:
        (listed,) = m.list_containers()

    assert listed['update_available'] is True and listed['image_outdated'] is False


def test_environment_comes_from_the_note_with_the_creation_label_as_fallback(docker):
    serve(docker, fake_container('legacy', env_label='DEV'), fake_container('tagged', env_label='dev'),
          fake_container('plex', managed=False))

    with ContainerManager() as m:
        assert {c['name']: c['environment'] for c in m.list_containers()} == {'legacy': 'dev', 'tagged': 'dev'}

        m.update_container('tagged', environment='PROD')   # a note overrides the label
        m.update_container('legacy', environment='')       # cleared on purpose: no fallback to the label
        by_name = {c['name']: c for c in m.list_all_docker_containers()}
        assert by_name['tagged']['environment'] == 'prod' and by_name['legacy']['environment'] is None
        assert by_name['plex']['environment'] is None

        assert [c['name'] for c in m.list_containers(environment='PROD')] == ['tagged']  # filter is case-insensitive
        with pytest.raises(ValidationError):
            m.update_container('tagged', environment='qa')


# ---- protected (prod) ---------------------------------------------------------------------

def test_protected_containers_need_their_name_repeated(docker):
    serve(docker, fake_container('db', env_label='prod'), fake_container('toy', env_label='dev'))

    with ContainerManager() as m:
        for wrong in (None, '', 'DB', 'toy'):
            with pytest.raises(ValidationError, match='protected'):
                m.require_confirm('db', wrong)
        m.require_confirm('db', 'db')
        m.require_confirm('toy', None)  # not prod: nothing to confirm
        with pytest.raises(ContainerNotFoundError):
            m.require_confirm('ghost', 'ghost')


# ---- actions are for managed containers only ------------------------------------------------

def test_actions_refuse_containers_dockermate_does_not_manage(docker):
    external = fake_container('plex', managed=False)
    serve(docker, external)

    with ContainerManager() as m:
        for action in (lambda: m.start_container('plex'), lambda: m.stop_container('plex'),
                       lambda: m.restart_container('plex'), lambda: m.delete_container('plex', force=True)):
            with pytest.raises(ContainerNotFoundError, match='not managed'):
                action()
    external.stop.assert_not_called()
    external.remove.assert_not_called()


def test_lifecycle_calls_docker_and_returns_fresh_state(docker):
    running, stopped = fake_container('web'), fake_container('old', status='exited')
    serve(docker, running, stopped)

    with ContainerManager() as m:
        m.stop_container('web', timeout=5)
        running.stop.assert_called_once_with(timeout=5)
        running.reload.assert_called()

        m.start_container('old')
        stopped.start.assert_called_once()
        m.start_container('web')       # already running: left alone
        running.start.assert_not_called()

        m.restart_container('web', timeout=3)
        running.restart.assert_called_once_with(timeout=3)

        running.stop.side_effect = APIError('boom')
        with pytest.raises(ContainerOperationError):
            m.stop_container('web')


def test_delete_refuses_running_without_force_and_forgets_the_notes(docker, db):
    web = fake_container('web')
    serve(docker, web)

    with ContainerManager() as m:
        m.update_container('web', environment='test')
        with pytest.raises(ValidationError, match='running'):
            m.delete_container('web')
        web.remove.assert_not_called()

        m.delete_container('web', force=True, remove_volumes=True)
        web.remove.assert_called_once_with(force=True, v=True)
    assert db.query(Annotation).filter_by(kind='container', name='web').count() == 0


# ---- adopting ---------------------------------------------------------------------------------

def test_import_adopts_an_external_container_but_never_dockermate_itself(docker):
    serve(docker, fake_container('plex', managed=False), fake_container('dockermate', managed=False),
          fake_container('web', managed=True))

    with ContainerManager() as m:
        assert m.import_container('plex')['status'] == 'imported'
        with pytest.raises(ContainerOperationError, match='already managed'):
            m.import_container('plex')
        with pytest.raises(ContainerOperationError, match='DockerMate container itself'):
            m.import_container('dockermate')
        with pytest.raises(ContainerOperationError, match='already managed'):
            m.import_container('web')


# ---- creating ------------------------------------------------------------------------------

def created(docker, name='new'):
    new = fake_container(name)
    docker.containers.create.return_value = new
    return new


def test_create_normalises_the_environment_labels_it_and_remembers_it(docker, db):
    created(docker)

    with ContainerManager() as m:
        result = m.create_container('new', 'nginx:latest', environment='STG', auto_start=False)

    kwargs = docker.containers.create.call_args.kwargs
    assert kwargs['labels']['com.dockermate.environment'] == 'test'
    assert kwargs['labels']['com.dockermate.managed'] == 'true'
    assert result['environment'] == 'test' and result['managed'] is True
    assert db.query(Annotation).filter_by(kind='container', name='new', key='environment').one().value == 'test'


def test_create_rejects_bad_input_before_touching_docker(docker):
    with ContainerManager() as m:
        with pytest.raises(ValidationError):
            m.create_container('', 'nginx:latest')
        with pytest.raises(ValidationError, match='Invalid environment'):
            m.create_container('new', 'nginx:latest', environment='qa')
        with pytest.raises(ValidationError, match='needs a network'):
            m.create_container('new', 'nginx:latest', ip='10.0.0.5')
    docker.containers.create.assert_not_called()


def test_create_enforces_the_container_limit_counting_managed_containers_only(docker):
    created(docker)
    serve(docker, fake_container('a'), fake_container('b'), fake_container('plex', managed=False))  # 2 managed, limit 3

    with ContainerManager() as m:
        m.create_container('new', 'nginx:latest', auto_start=False)  # third managed one is fine

        serve(docker, fake_container('a'), fake_container('b'), fake_container('c'))  # now at the limit
        with pytest.raises(ValidationError, match='Container limit reached'):
            m.create_container('another', 'nginx:latest', auto_start=False)


def test_create_reports_a_docker_failure(docker):
    docker.containers.create.side_effect = APIError('no space left')

    with ContainerManager() as m:
        with pytest.raises(ContainerOperationError, match='Failed to create'):
            m.create_container('new', 'nginx:latest', auto_start=False)


# ---- ports -----------------------------------------------------------------------------------

def test_used_host_ports_come_from_live_containers_that_are_running_or_about_to_run(docker):
    serve(docker,
          fake_container('web', ports={80: 8080}),
          fake_container('created', status='created', ports={80: 8081}),
          fake_container('stopped', status='exited', ports={80: 8082}),
          fake_container('other', ports={80: 8083}))

    with ContainerManager() as m:
        assert m.used_host_ports() == {8080: 'web', 8081: 'created', 8083: 'other'}
        assert 8080 not in m.used_host_ports(exclude_container='web')  # updating web must not conflict with itself
