"""
Tests for StackManager: a stack is a folder with a docker-compose.yml and the real
`docker compose` does the work. subprocess and Docker are faked; the commands that
would run are checked against the shared generator (backend/cli.stack_argv).
"""

import os
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend import cli
from backend.models.annotation import Annotation
from backend.models.database import SessionLocal, init_db
from backend.services import stack_manager
from backend.services.stack_manager import StackManager
from backend.utils.exceptions import StackDeploymentError, StackNotFoundError, ValidationError

YAML = "services:\n  web:\n    image: nginx\n  db:\n    image: redis\n"


@pytest.fixture
def db():
    init_db()
    session = SessionLocal()
    yield session
    session.query(Annotation).delete()
    session.commit()
    session.close()


@pytest.fixture
def env(db, tmp_path, monkeypatch):
    """A temporary stacks folder, a fake Docker, and a fake `docker compose` that records its commands."""
    monkeypatch.setattr(stack_manager.Config, 'STACKS_DIR', str(tmp_path))
    client = MagicMock()
    client.containers.list.return_value = []
    client.networks.list.return_value = []
    commands = []
    fail = {'on': None, 'message': 'boom'}

    def fake_run(command, **kwargs):
        commands.append(command)
        failing = fail['on'] and fail['on'] in command
        return SimpleNamespace(returncode=1 if failing else 0, stdout='', stderr=fail['message'] if failing else '')

    with patch.object(stack_manager, 'get_docker_client', return_value=client), \
            patch.object(stack_manager.subprocess, 'run', side_effect=fake_run), \
            patch.object(stack_manager.shutil, 'which', return_value=None), \
            patch.object(stack_manager, 'host_path', side_effect=lambda p: p):
        yield SimpleNamespace(dir=tmp_path, client=client, commands=commands, fail=fail)


def compose_container(name, status='running', cid=None):
    c = MagicMock()
    c.id, c.name, c.status = cid or f'id-{name}', name, status
    c.labels = {'com.docker.compose.project': 'media'}
    c.image.tags = ['nginx:latest', 'nginx:1.27']
    c.attrs = {'Config': {'Image': 'nginx:1.27'}}
    c.ports = {}
    return c


def test_names_are_made_safe_and_the_folder_is_the_stack(env):
    with StackManager() as m:
        result = m.create_stack('My Media Stack!', YAML, description='films and shows', env_vars={'TZ': 'UTC', 'MSG': 'a b'})
        assert result['stack']['name'] == 'my-media-stack'
        assert result['stack']['service_count'] == 2 and result['stack']['status'] == 'stopped'
        assert result['stack']['description'] == 'films and shows'
        assert result['stack']['env_vars'] == {'TZ': 'UTC', 'MSG': 'a b'}
        assert (env.dir / 'my-media-stack' / 'docker-compose.yml').read_text() == YAML
        assert (env.dir / 'my-media-stack' / '.env').read_text() == "TZ=UTC\nMSG='a b'\n"

        with pytest.raises(ValidationError, match='already exists'):
            m.create_stack('my-media-stack', YAML)


@pytest.mark.parametrize('name', ['', '---', '..', '.', '-_-'])
def test_names_with_nothing_usable_are_refused(env, name):
    with StackManager() as m:
        with pytest.raises(ValidationError):
            m.create_stack(name, YAML)
    assert list(env.dir.iterdir()) == []


@pytest.mark.parametrize('name, safe', [('../../etc', 'etc'), ('.hidden', 'hidden'), ('/tmp/x', 'tmp-x')])
def test_path_tricks_are_neutralised_and_never_leave_the_stacks_folder(env, name, safe):
    with StackManager() as m:
        assert m.create_stack(name, YAML)['stack']['name'] == safe
        with pytest.raises(StackNotFoundError):
            m.get_stack(name)  # lookups never build a path from unchecked input
    assert [p.name for p in env.dir.iterdir()] == [safe]


@pytest.mark.parametrize('text, message', [
    ('not: [valid', 'Invalid YAML'),
    ('- just\n- a list\n', 'YAML object'),
    ('version: "3"\n', "'services' section"),
    ('services: {}\n', "'services' section"),
])
def test_the_compose_file_must_have_services(env, text, message):
    with StackManager() as m:
        with pytest.raises(ValidationError, match=message):
            m.create_stack('s', text)


def test_a_file_compose_rejects_is_not_kept(env):
    env.fail['on'], env.fail['message'] = 'config', 'service "web" refers to undefined network'

    with StackManager() as m:
        with pytest.raises(ValidationError, match='undefined network'):
            m.create_stack('s', YAML)
    assert list(env.dir.iterdir()) == []  # no half-made stack left behind


def test_an_invalid_update_keeps_the_old_file(env):
    with StackManager() as m:
        m.create_stack('s', YAML)
        env.fail['on'], env.fail['message'] = 'config', 'bad file'

        with pytest.raises(ValidationError):
            m.update_stack('s', "services:\n  other:\n    image: x\n")

    assert (env.dir / 's' / 'docker-compose.yml').read_text() == YAML
    assert [p.name for p in (env.dir / 's').iterdir()] == ['docker-compose.yml']  # candidate file cleaned up


def test_update_with_redeploy_runs_up(env):
    with StackManager() as m:
        m.create_stack('s', YAML)
        env.commands.clear()
        result = m.update_stack('s', "services:\n  web:\n    image: nginx:1.27\n", redeploy=True)

    assert 'nginx:1.27' in (env.dir / 's' / 'docker-compose.yml').read_text()
    assert ['up', '-d'] == env.commands[-1][-2:]
    assert result['message'].endswith('redeployed')


def test_commands_match_what_the_ui_shows(env):
    with StackManager() as m:
        m.create_stack('media', YAML)
        env.commands.clear()
        m.deploy_stack('media')
        m.stop_stack('media')
        m.delete_stack('media', remove_volumes=True)

    compose_file = str(env.dir / 'media' / 'docker-compose.yml')
    shown = {a: cli.stack_argv(a, 'media', compose_file)[2:] for a in ('deploy', 'stop')}
    shown['down'] = cli.stack_argv('down', 'media', compose_file, volumes=True)[2:]
    assert [c[2:] for c in env.commands] == [shown['deploy'], shown['stop'], shown['down']]
    assert env.commands[0][:2] == ['docker', 'compose'] and shown['down'][-2:] == ['down', '-v']


def test_env_file_and_host_project_directory_are_added_only_when_needed(env):
    with StackManager() as m:
        m.create_stack('media', YAML, env_vars={'TZ': 'UTC'})
        env.commands.clear()
        with patch.object(stack_manager, 'host_path', side_effect=lambda p: '/srv/dockermate' + p[len(str(env.dir)):]):
            m.deploy_stack('media')

    command = env.commands[0]
    assert command[command.index('--project-directory') + 1] == '/srv/dockermate/media'
    assert command[command.index('--env-file') + 1] == str(env.dir / 'media' / '.env')


def test_status_and_details_come_from_the_live_containers(env):
    web, db = compose_container('media-web-1'), compose_container('media-db-1', status='exited')
    env.client.containers.list.return_value = [web, db]

    with StackManager() as m:
        m.create_stack('media', YAML)
        stack = m.get_stack('media')['stack']
        listed = m.list_stacks()['stacks'][0]

    assert stack['status'] == 'running' and stack['running_services'] == 1 and stack['stopped_services'] == 1
    assert {s['name']: s['status'] for s in stack['service_details']} == {'media-web-1': 'running', 'media-db-1': 'exited'}
    assert listed['container_ids'] == ['id-media-web-1', 'id-media-db-1']


def test_deploy_marks_stack_containers_as_managed_and_records_the_time(env, db):
    env.client.containers.list.return_value = [compose_container('media-web-1')]

    with StackManager() as m:
        m.create_stack('media', YAML)
        result = m.deploy_stack('media')

    assert result['deployed'] == {'containers': 1, 'networks': 0}
    notes = {(a.kind, a.name, a.key): a.value for a in db.query(Annotation)}
    assert notes[('container', 'media-web-1', 'managed')] == 'true'
    assert ('stack', 'media', 'deployed_at') in notes


def test_start_needs_existing_containers(env):
    with StackManager() as m:
        m.create_stack('media', YAML)
        with pytest.raises(StackDeploymentError, match='Deploy it first'):
            m.start_stack('media')


def test_a_failed_compose_command_reports_its_last_lines(env):
    with StackManager() as m:
        m.create_stack('media', YAML)
        env.fail['on'], env.fail['message'] = 'up', 'pulling\nError response from daemon: pull access denied for nope'
        with pytest.raises(StackDeploymentError, match='pull access denied'):
            m.deploy_stack('media')


def test_delete_keeps_the_folder_if_compose_cannot_take_the_stack_down(env):
    with StackManager() as m:
        m.create_stack('media', YAML)
        env.fail['on'], env.fail['message'] = 'down', 'network has active endpoints'

        with pytest.raises(StackDeploymentError):
            m.delete_stack('media')
        assert (env.dir / 'media' / 'docker-compose.yml').exists()  # retry is possible

        env.fail['on'] = None
        assert m.delete_stack('media')['success'] is True
    assert not (env.dir / 'media').exists()


def test_delete_never_removes_data_a_compose_file_keeps_in_the_stack_folder(env):
    with StackManager() as m:
        m.create_stack('media', YAML)
        (env.dir / 'media' / 'data').mkdir()
        (env.dir / 'media' / 'data' / 'library.db').write_text('precious')

        result = m.delete_stack('media')

    assert sorted(p.name for p in (env.dir / 'media').iterdir()) == ['data']  # only our own files went
    assert (env.dir / 'media' / 'data' / 'library.db').read_text() == 'precious'
    assert 'still holds your data' in result['message']
    with StackManager() as m:
        with pytest.raises(StackNotFoundError):
            m.get_stack('media')  # no compose file any more: it is no longer a stack


def test_compose_not_installed_gives_a_clear_error(env):
    with StackManager() as m:
        m.create_stack('media', YAML)
        with patch.object(stack_manager.subprocess, 'run', side_effect=FileNotFoundError):
            with pytest.raises(StackDeploymentError, match='not installed'):
                m.deploy_stack('media')


def test_a_slow_compose_command_times_out_with_a_message(env):
    with StackManager() as m:
        m.create_stack('media', YAML)
        with patch.object(stack_manager.subprocess, 'run',
                          side_effect=subprocess.TimeoutExpired(cmd='docker-compose', timeout=1)):
            with pytest.raises(StackDeploymentError, match='took longer'):
                m.stop_stack('media')


def test_external_compose_projects_are_listed_only_when_asked(env):
    other = compose_container('legacy-app-1')
    other.labels = {'com.docker.compose.project': 'legacy'}
    env.client.containers.list.return_value = [other]

    with StackManager() as m:
        assert m.list_stacks()['count'] == 0
        external = m.list_stacks(include_external=True)['stacks']
    assert [(s['name'], s['managed']) for s in external] == [('legacy', False)]


# ----------------------------------------------------------------------
# Moving stacks in (Portainer / an older host) and surviving rebuilds
# ----------------------------------------------------------------------

def test_import_keeps_the_name_and_an_existing_env_file(env):
    with StackManager() as m:
        result = m.create_stack('media', YAML, env_text="# from portainer\nTZ=Australia/Sydney\nexport A=1\n")
    assert (env.dir / 'media' / '.env').read_text() == "# from portainer\nTZ=Australia/Sydney\nexport A=1\n"
    assert result['stack']['name'] == 'media' and result['warnings'] == []


def test_a_multiline_env_value_is_kept_and_a_file_compose_rejects_is_not(env):
    with StackManager() as m:
        m.create_stack('media', YAML, env_text='KEY="line1\nline2"\n')
    assert (env.dir / 'media' / '.env').read_text() == 'KEY="line1\nline2"\n'

    env.fail.update(on='config', message='invalid .env')
    with StackManager() as m, pytest.raises(ValidationError, match='invalid .env'):
        m.create_stack('other', YAML, env_text='not a variable\n')
    assert not (env.dir / 'other').exists()


def test_changed_name_is_reported_because_adoption_needs_the_same_name(env):
    with StackManager() as m:
        result = m.create_stack('My Media', YAML)
    assert result['stack']['name'] == 'my-media'
    assert "saved as 'my-media'" in result['warnings'][0]


def test_preflight_flags_what_would_make_the_moved_stack_differ(env):
    import docker
    env.client.networks.get.side_effect = docker.errors.NotFound('gone')
    env.client.volumes.get.side_effect = docker.errors.NotFound('gone')
    text = ("services:\n  web:\n    image: nginx\n    build: .\n    volumes:\n      - ./data:/data\n"
            "      - /srv/abs:/abs\n      - {type: bind, source: ../cfg, target: /cfg}\n      - named:/n\n"
            "networks:\n  lan:\n    external: true\n    name: proxy\nvolumes:\n  named:\n    external: true\n")
    existing = compose_container('media-web-1')
    env.client.containers.list.return_value = [existing]
    with StackManager() as m:
        warnings = m.create_stack('media', text)['warnings']
    joined = '\n'.join(warnings)
    assert "'./data' is relative" in joined and "'../cfg' is relative" in joined and '/srv/abs' not in joined
    assert "'build:'" in joined
    assert "external network 'proxy' does not exist" in joined and "external volume 'named' does not exist" in joined
    assert "1 existing container(s)" in joined


def test_unset_variables_reported_by_compose_become_warnings(env):
    with patch.object(stack_manager.subprocess, 'run',
                      return_value=SimpleNamespace(returncode=0, stdout='', stderr='level=warning msg="The \\"DB_PASS\\" variable is not set."')):
        with StackManager() as m:
            warnings = m.create_stack('media', YAML)['warnings']
    assert any('DB_PASS' in w for w in warnings)


def test_stacks_are_found_from_their_files_even_with_an_empty_database(env, db):
    with StackManager() as m:
        m.create_stack('media', YAML, description='keep me')
    db.query(Annotation).delete()
    db.commit()  # the database was wiped or rebuilt: the stack folder is the source of truth
    env.client.containers.list.return_value = [compose_container('media-web-1')]
    with StackManager() as m:
        listed = m.list_stacks()['stacks']
        m.deploy_stack('media')
    assert [(s['name'], s['status']) for s in listed] == [('media', 'running')]
    assert db.query(Annotation).filter_by(kind='container', name='media-web-1', key='managed', value='true').count() == 1


def _legacy_container():
    c = MagicMock()
    c.name = 'legacy-web-1'
    c.labels = {'com.docker.compose.project': 'legacy', 'com.docker.compose.service': 'web',
                'com.docker.compose.project.config_files': '/data/compose/3/docker-compose.yml',
                'com.docker.compose.project.working_dir': '/data/compose/3', 'tier': 'front'}
    c.image.attrs = {'Config': {'Env': ['PATH=/bin'], 'Cmd': ['nginx'], 'Labels': {}}}
    c.attrs = {
        'Name': '/legacy-web-1',
        'Config': {'Image': 'nginx:1.27', 'Env': ['PATH=/bin', 'DB_PASS=secret'], 'Cmd': ['nginx', '-g', 'daemon off;'],
                   'Labels': dict(c.labels), 'User': ''},
        'HostConfig': {'PortBindings': {'80/tcp': [{'HostIp': '', 'HostPort': '8080'}]}, 'RestartPolicy': {'Name': 'unless-stopped'},
                       'NetworkMode': 'legacy_default', 'CapAdd': ['NET_ADMIN']},
        'Mounts': [{'Type': 'volume', 'Name': 'legacy_data', 'Destination': '/data', 'RW': True},
                   {'Type': 'bind', 'Source': '/srv/www', 'Destination': '/www', 'RW': False}],
        'NetworkSettings': {'Networks': {'legacy_default': {}, 'proxy': {}}},
    }
    return c


def test_an_external_project_can_be_drafted_from_its_containers(env):
    import yaml
    env.client.containers.list.return_value = [_legacy_container()]
    with StackManager() as m:
        draft = m.draft_from_project('legacy')
    data = yaml.safe_load(draft['compose_yaml'])
    web = data['services']['web']
    assert web['image'] == 'nginx:1.27' and web['ports'] == ['8080:80'] and web['restart'] == 'unless-stopped'
    assert web['volumes'] == ['legacy_data:/data', '/srv/www:/www:ro']
    assert web['environment'] == ['DB_PASS=secret'] and web['labels'] == {'tier': 'front'}
    assert web['command'] == ['nginx', '-g', 'daemon off;'] and web['cap_add'] == ['NET_ADMIN']
    assert web['networks'] == ['proxy'] and 'container_name' not in web
    assert data['volumes'] == {'legacy_data': {'external': True, 'name': 'legacy_data'}}
    assert data['networks'] == {'proxy': {'external': True, 'name': 'proxy'}}
    assert draft['original_file'] == '/data/compose/3/docker-compose.yml' and draft['warnings']


def test_the_draft_is_a_valid_stack_that_adopts_by_name(env):
    env.client.containers.list.return_value = [_legacy_container()]
    with StackManager() as m:
        draft = m.draft_from_project('legacy')
        created = m.create_stack('legacy', draft['compose_yaml'])
    assert created['stack']['name'] == 'legacy' and any('existing container' in w for w in created['warnings'])


def test_drafting_refuses_unknown_projects_and_existing_stacks(env):
    with StackManager() as m:
        with pytest.raises(StackNotFoundError):
            m.draft_from_project('nothing')
        m.create_stack('media', YAML)
        with pytest.raises(ValidationError, match='already'):
            m.draft_from_project('media')


def test_details_show_the_image_the_container_was_created_from_and_adoption_marks_it_managed(env, db):
    env.client.containers.list.return_value = [compose_container('media-web-1')]
    with StackManager() as m:
        created = m.create_stack('media', YAML)
        details = m.get_stack('media')['stack']['service_details']
    assert details[0]['image'] == 'nginx:1.27'  # not tags[0], which can be any of the image's tags
    notes = {(a.kind, a.name, a.key): a.value for a in db.query(Annotation)}
    assert notes[('container', 'media-web-1', 'managed')] == 'true' and created['success']
