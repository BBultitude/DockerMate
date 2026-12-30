"""
Tests for the CLI spine (backend/cli.py) and its preview endpoint.

Every operation must have a sample here, so adding an op without a test fails.
"""

import shlex

import pytest

from app import app as flask_app
from backend import cli
from backend.auth.session_manager import SessionManager

SAMPLES = {
    'container.create': {'name': 'web', 'image': 'nginx:latest', 'ports': {'80/tcp': 8080}},
    'container.start': {'name': 'web'},
    'container.stop': {'name': 'web', 'timeout': 30},
    'container.restart': {'name': 'web'},
    'container.delete': {'name': 'web', 'force': True, 'remove_volumes': True},
    'container.logs': {'name': 'web', 'tail': '100', 'timestamps': True},
    'container.update': {'name': 'web', 'image': 'nginx:latest'},
    'container.retag': {'name': 'web', 'image': 'nginx:latest', 'tag': '1.27'},
    'container.rollback': {'name': 'web', 'image': 'nginx:latest', 'image_id': 'sha256:abc'},
    'container.recreate': {'name': 'web', 'image': 'nginx:latest'},
    'container.show_run': {'name': 'web', 'image': 'nginx:latest'},
    'image.pull': {'image': 'nginx:latest'},
    'image.tag': {'image': 'nginx:latest', 'repository': 'me/nginx', 'tag': 'v1'},
    'image.remove': {'image': 'nginx:latest', 'force': True},
    'image.prune': {'all': True},
    'network.create': {'name': 'apps', 'subnet': '172.20.0.0/24', 'gateway': '172.20.0.1'},
    'network.remove': {'name': 'apps'},
    'network.connect': {'name': 'apps', 'container': 'web', 'ip': '172.20.0.10'},
    'network.disconnect': {'name': 'apps', 'container': 'web'},
    'volume.create': {'name': 'data', 'driver': 'local'},
    'volume.remove': {'name': 'data', 'force': True},
    'volume.prune': {},
    'volume.contents': {'name': 'data'},
    'volume.backup': {'name': 'data', 'dir': '/srv/exports', 'file': 'data.tar.gz'},
    'volume.restore': {'name': 'data', 'dir': '/srv/exports', 'file': 'data.tar.gz'},
    'stack.deploy': {'name': 'media', 'file': 'stacks/media/docker-compose.yml'},
    'stack.start': {'name': 'media', 'file': 'stacks/media/docker-compose.yml'},
    'stack.stop': {'name': 'media', 'file': 'stacks/media/docker-compose.yml'},
    'stack.down': {'name': 'media', 'file': 'stacks/media/docker-compose.yml', 'remove_volumes': True},
    'stack.logs': {'name': 'media', 'file': 'stacks/media/docker-compose.yml', 'tail': 50},
}


def test_every_operation_has_a_sample():
    assert set(SAMPLES) == set(cli.OPS)
    assert cli.DESTRUCTIVE <= set(cli.OPS)


@pytest.mark.parametrize('mode', cli.MODES)
@pytest.mark.parametrize('op', sorted(cli.OPS))
def test_every_operation_renders_in_every_mode(op, mode):
    out = cli.commands(op, SAMPLES[op], mode)
    assert out and all(isinstance(c, str) and 'docker' in c for c in out)
    if mode == 'script':
        assert len(out) == 1 and out[0].startswith('#!/bin/bash\nset -euo pipefail')


def test_simple_commands_are_exact():
    assert cli.commands('container.stop', {'name': 'web', 'timeout': 30}) == ['docker stop -t 30 web']
    assert cli.commands('container.delete', SAMPLES['container.delete']) == ['docker rm -f -v web']
    assert cli.commands('network.connect', SAMPLES['network.connect']) == [
        'docker network connect \\\n  --ip 172.20.0.10 \\\n  apps \\\n  web']
    assert cli.commands('network.create', {'name': 'apps'}) == ['docker network create apps']  # short commands stay on one line
    assert cli.commands('volume.remove', SAMPLES['volume.remove']) == ['docker volume rm -f data']
    assert cli.commands('volume.create', {'name': 'data', 'driver': 'nfs'}) == ['docker volume create --driver nfs data']
    assert cli.commands('stack.down', SAMPLES['stack.down']) == [
        'docker compose -p media -f stacks/media/docker-compose.yml down -v']


def test_full_mode_puts_one_flag_per_line_and_short_mode_drops_extras():
    p = {**SAMPLES['container.create'], 'restart_policy': 'unless-stopped', 'cpu_limit': 1.5,
         'memory_limit': 536870912, 'environment': 'prod'}
    full = cli.commands('container.create', p, 'full')[0]
    assert full.startswith('docker run -d \\\n  --name web \\\n  -p 8080:80 \\\n')
    for flag in ('--restart unless-stopped', '--cpus 1.5', '--memory 512m',
                 '--label com.dockermate.managed=true', '--label com.dockermate.environment=prod'):
        assert flag in full

    short = cli.commands('container.create', p, 'short')[0]
    assert short == 'docker run -d --name web -p 8080:80 nginx:latest'


@pytest.mark.parametrize('value', ['my "site" $HOME', "it's here", 'a b; rm -rf /', '$(whoami)', 'x`id`'])
def test_values_are_quoted_so_the_shell_reads_them_back_unchanged(value):
    p = {**SAMPLES['container.create'], 'env_vars': {'TITLE': value}, 'labels': {'note': value}}
    argv = shlex.split(cli.commands('container.create', p, 'short')[0])
    assert argv[argv.index('-e') + 1] == f'TITLE={value}'
    full_argv = shlex.split(cli.commands('container.create', p, 'full')[0].replace('\\\n', ' '))
    assert f'note={value}' in full_argv


def test_update_shows_the_real_replace_sequence():
    lines = [c.split()[1] for c in cli.commands('container.update', SAMPLES['container.update'], 'short')]
    assert lines == ['pull', 'stop', 'rename', 'run', 'rm']


def test_rollback_retags_the_old_image_id_first():
    out = cli.commands('container.rollback', SAMPLES['container.rollback'], 'short')
    assert out[0] == 'docker tag sha256:abc nginx:latest'


def test_retag_pulls_the_new_tag():
    out = cli.commands('container.retag', SAMPLES['container.retag'], 'short')
    assert out[0] == 'docker pull nginx:1.27'


def test_stack_argv_is_what_gets_displayed():
    argv = cli.stack_argv('deploy', 'media', 'stacks/media/docker-compose.yml')
    assert shlex.split(cli.commands('stack.deploy', SAMPLES['stack.deploy'])[0]) == argv


def test_errors():
    with pytest.raises(cli.CliError):
        cli.commands('nope.nothing', {})
    with pytest.raises(cli.CliError):
        cli.commands('container.stop', {})
    with pytest.raises(cli.CliError):
        cli.commands('container.stop', {'name': 'web'}, 'loud')
    with pytest.raises(cli.CliError):
        cli.stack_argv('explode', 'a', 'b')


def test_params_from_inspect_hides_secrets_and_image_defaults():
    attrs = {
        'Name': '/web',
        'Config': {
            'Image': 'nginx:latest',
            'Env': ['PATH=/usr/bin', 'MODE=prod', 'DB_PASSWORD=hunter2'],
            'Labels': {'maintainer': 'nginx', 'team': 'ops', 'com.dockermate.managed': 'true'},
        },
        'HostConfig': {
            'PortBindings': {'80/tcp': [{'HostIp': '', 'HostPort': '8080'}]},
            'Binds': ['/srv/web:/usr/share/nginx/html:ro'],
            'RestartPolicy': {'Name': 'unless-stopped'},
            'NanoCpus': 1_500_000_000,
            'Memory': 536870912,
        },
        'NetworkSettings': {'Networks': {'bridge': {}, 'apps': {}}},
    }
    image_attrs = {'Config': {'Env': ['PATH=/usr/bin'], 'Labels': {'maintainer': 'nginx'}}}

    p = cli.params_from_inspect(attrs, image_attrs)

    assert p['env_vars'] == ['MODE=prod', 'DB_PASSWORD=<hidden>']
    assert p['labels'] == {'team': 'ops'}
    assert p['ports'] == {'80/tcp': '8080'}
    assert p['network'] == 'apps' and p['managed'] is True
    assert (p['cpu_limit'], p['memory_limit']) == (1.5, 536870912)
    out = cli.commands('container.show_run', p, 'short')[0]
    assert 'hunter2' not in out
    assert "-e 'DB_PASSWORD=<hidden>'" in out


# ---- endpoint ---------------------------------------------------------------

@pytest.fixture
def client():
    flask_app.config['WTF_CSRF_ENABLED'] = False
    return flask_app.test_client()


@pytest.fixture
def logged_in(client):
    client.set_cookie('auth_session', SessionManager.create_session())
    return client


def test_preview_requires_login(client):
    r = client.post('/api/cli/preview', json={'op': 'container.start', 'params': {'name': 'web'}})
    assert r.status_code == 401


def test_preview_returns_commands_and_destructive_flag(logged_in):
    r = logged_in.post('/api/cli/preview', json={'op': 'container.delete', 'params': {'name': 'web'}})
    assert r.status_code == 200
    assert r.json == {'success': True, 'op': 'container.delete', 'mode': 'full',
                      'destructive': True, 'commands': ['docker rm web']}

    r = logged_in.post('/api/cli/preview', json={'op': 'container.start', 'params': {'name': 'web'},
                                                  'mode': 'script'})
    assert r.json['destructive'] is False and r.json['commands'][0].startswith('#!/bin/bash')


@pytest.mark.parametrize('body', [
    {'op': 'nope', 'params': {}},
    {'op': 'container.stop', 'params': {}},
    {'op': 'container.start', 'params': {'name': 'web'}, 'mode': 'loud'},
    {'op': 'container.start', 'params': 'web'},
    ['not', 'an', 'object'],
])
def test_preview_rejects_bad_requests_with_400(logged_in, body):
    r = logged_in.post('/api/cli/preview', json=body)
    assert r.status_code == 400 and r.json['success'] is False
