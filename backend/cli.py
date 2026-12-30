"""
The CLI spine: one place that turns an operation into the real `docker ...` commands.

DockerMate does its work through the Docker API, but every action has an
equivalent command line. This module produces those commands so the UI can show
them before (preview) and after (command log) each action, which is how the app
teaches the CLI. It is pure: no Docker calls, no I/O.

    commands('container.stop', {'name': 'web'})              -> ['docker stop web']
    commands('container.create', {...}, mode='short')        -> essential flags only
    commands('container.create', {...}, mode='script')       -> a runnable bash script

Modes:
    short   essential flags only (name, image, ports, volumes, env, network)
    full    everything DockerMate actually sets, one flag per line (default)
    script  the full commands wrapped in a bash script with a verify step

Every value goes through shlex.quote, so env values with spaces, quotes or `$`
are safe to copy into a shell.
"""

import re
import shlex
from typing import Any, Callable, Dict, List, Optional

MODES = ('short', 'full', 'script')
_SECRET_KEY = re.compile(r'(PASS|SECRET|TOKEN|KEY|CRED)', re.IGNORECASE)
_MIB, _GIB = 1024 * 1024, 1024 ** 3


class CliError(ValueError):
    """Unknown operation or missing/invalid parameter (API answers 400)."""


class _Extra(str):
    """A flag shown in full/script mode but dropped in short mode."""


def _q(value: Any) -> str:
    return shlex.quote(str(value))


def _need(p: Dict[str, Any], *keys: str) -> None:
    missing = [k for k in keys if not p.get(k)]
    if missing:
        raise CliError(f"Missing parameter(s): {', '.join(missing)}")


def _simple(*argv: Any) -> List[str]:
    """A one-line command (a command is a list of parts; parts become lines in full mode)."""
    return [' '.join(_q(a) for a in argv)]


# ----------------------------------------------------------------------------
# docker run / create
# ----------------------------------------------------------------------------

def _mem(value: int) -> str:
    value = int(value)
    if value % _GIB == 0:
        return f"{value // _GIB}g"
    if value % _MIB == 0:
        return f"{value // _MIB}m"
    return str(value)


def _port(container_port: str, host: Any) -> str:
    port, _, proto = str(container_port).partition('/')
    suffix = f"/{proto}" if proto and proto != 'tcp' else ''
    return f"{host}:{port}{suffix}"


def _volume(host_path: str, cfg: Dict[str, str]) -> str:
    mode = cfg.get('mode', 'rw')
    return f"{host_path}:{cfg['bind']}" + ('' if mode == 'rw' else f":{mode}")


def _run_command(p: Dict[str, Any], placeholder_config: bool = False) -> List[str]:
    """`docker run -d` (or `docker create`) for the create-request shape the API accepts."""
    _need(p, 'name', 'image')
    verb = 'docker run -d' if p.get('auto_start', True) else 'docker create'
    parts: List[str] = [verb, f"--name {_q(p['name'])}"]

    if placeholder_config:
        parts.append('[same options as the existing container]')
    else:
        for cport, host in (p.get('ports') or {}).items():
            parts.append(f"-p {_q(_port(cport, host))}")
        volumes = p.get('volumes') or {}
        if isinstance(volumes, dict):
            volumes = [_volume(h, c) for h, c in volumes.items()]
        for spec in volumes:
            parts.append(f"-v {_q(spec)}")
        env = p.get('env_vars') or {}
        env = [f"{k}={v}" for k, v in env.items()] if isinstance(env, dict) else env
        for item in env:
            parts.append(f"-e {_q(item)}")
        if p.get('network'):
            parts.append(f"--network {_q(p['network'])}")
        if p.get('ip'):
            parts.append(f"--ip {_q(p['ip'])}")
        if p.get('restart_policy') and p['restart_policy'] != 'no':
            parts.append(_Extra(f"--restart {_q(p['restart_policy'])}"))
        if p.get('cpu_limit'):
            parts.append(_Extra(f"--cpus {_q(p['cpu_limit'])}"))
        if p.get('memory_limit'):
            parts.append(_Extra(f"--memory {_mem(p['memory_limit'])}"))
        for k, v in (p.get('labels') or {}).items():
            parts.append(_Extra(f"--label {_q(f'{k}={v}')}"))
        # Labels DockerMate itself adds so it can recognise containers it created
        if p.get('managed', True):
            parts.append(_Extra("--label com.dockermate.managed=true"))
        if p.get('environment'):
            parts.append(_Extra(f"--label {_q('com.dockermate.environment=' + str(p['environment']))}"))

    image = _q(p['image'])
    if p.get('command'):
        try:
            image += ' ' + ' '.join(_q(t) for t in shlex.split(p['command']))
        except ValueError:
            image += ' ' + p['command']
    parts.append(image)
    return parts


def params_from_inspect(attrs: Dict[str, Any], image_attrs: Optional[Dict[str, Any]] = None,
                        mask_secrets: bool = True) -> Dict[str, Any]:
    """Turn `docker inspect` data into the create-request shape used above.

    Values that came from the image itself (default env/labels) are dropped when
    image_attrs is given, and secret-looking env values are hidden so the
    command shown in the UI never leaks passwords.
    """
    cfg, host = attrs.get('Config', {}), attrs.get('HostConfig', {})
    image_cfg = (image_attrs or {}).get('Config', {})
    image_env = set(image_cfg.get('Env') or [])
    image_labels = image_cfg.get('Labels') or {}

    env = []
    for item in cfg.get('Env') or []:
        if item in image_env:
            continue
        key, _, value = item.partition('=')
        env.append(f"{key}=<hidden>" if mask_secrets and _SECRET_KEY.search(key) else item)

    ports = {}
    for cport, bindings in (host.get('PortBindings') or {}).items():
        if bindings:
            b = bindings[0]
            hostport = b.get('HostPort', '')
            ports[cport] = f"{b['HostIp']}:{hostport}" if b.get('HostIp') else hostport

    labels = {k: v for k, v in (cfg.get('Labels') or {}).items()
              if image_labels.get(k) != v and not k.startswith('com.dockermate.')}
    net_settings = attrs.get('NetworkSettings', {}).get('Networks') or {}
    networks = list(net_settings)
    network = next((n for n in networks if n != 'bridge'), None)
    fixed_ip = ((net_settings.get(network) or {}).get('IPAMConfig') or {}).get('IPv4Address') if network else None
    policy = (host.get('RestartPolicy') or {}).get('Name') or ''

    return {
        'name': (attrs.get('Name') or '').lstrip('/'),
        'image': cfg.get('Image', ''),
        'ports': ports,
        'volumes': list(host.get('Binds') or []),
        'env_vars': env,
        'labels': labels,
        'network': network,
        'ip': fixed_ip,
        'restart_policy': policy,
        'cpu_limit': (host.get('NanoCpus') or 0) / 1e9 or None,
        'memory_limit': host.get('Memory') or None,
        'managed': (cfg.get('Labels') or {}).get('com.dockermate.managed') == 'true',
        'environment': (cfg.get('Labels') or {}).get('com.dockermate.environment'),
    }


# ----------------------------------------------------------------------------
# Operations: each returns a list of commands; a command is a list of parts
# ----------------------------------------------------------------------------

def _replace_sequence(p: Dict[str, Any], image: str, pull: Optional[str] = None,
                      pre: Optional[List[List[str]]] = None) -> List[List[str]]:
    """What DockerMate's safe replace does: stop, rename old, run new, remove old."""
    _need(p, 'name')
    name = p['name']
    cfg = p.get('config')
    run = _run_command({**(cfg or {}), 'name': name, 'image': image, 'auto_start': True},
                       placeholder_config=cfg is None)
    cmds: List[List[str]] = []
    if pull:
        cmds.append(_simple('docker', 'pull', pull))
    cmds += pre or []
    cmds += [_simple('docker', 'stop', name),
             _simple('docker', 'rename', name, f"{name}-old"),
             run,
             _simple('docker', 'rm', f"{name}-old")]
    return cmds


def _split_image(ref: str) -> tuple:
    repo, sep, tag = ref.rpartition(':')
    return (repo, tag) if sep and '/' not in tag else (ref, 'latest')


def _container_update(p):
    _need(p, 'name', 'image')
    return _replace_sequence(p, p['image'], pull=p['image'])


def _container_retag(p):
    _need(p, 'name', 'image', 'tag')
    new_ref = f"{_split_image(p['image'])[0]}:{p['tag']}"
    return _replace_sequence(p, new_ref, pull=new_ref)


def _container_rollback(p):
    _need(p, 'name', 'image')
    pre = [_simple('docker', 'tag', p['image_id'], p['image'])] if p.get('image_id') else []
    return _replace_sequence(p, p['image'], pre=pre)


def _container_recreate(p):
    _need(p, 'name', 'image')
    return _replace_sequence(p, p['image'])


def _container_stop(p):
    _need(p, 'name')
    argv = ['docker', 'stop'] + (['-t', p['timeout']] if p.get('timeout') else []) + [p['name']]
    return [_simple(*argv)]


def _container_restart(p):
    _need(p, 'name')
    argv = ['docker', 'restart'] + (['-t', p['timeout']] if p.get('timeout') else []) + [p['name']]
    return [_simple(*argv)]


def _container_delete(p):
    _need(p, 'name')
    flags = (['-f'] if p.get('force') else []) + (['-v'] if p.get('remove_volumes') else [])
    return [_simple('docker', 'rm', *flags, p['name'])]


def _container_logs(p):
    _need(p, 'name')
    argv = ['docker', 'logs']
    if p.get('timestamps'):
        argv.append('--timestamps')
    for key in ('tail', 'since', 'until'):
        if p.get(key):
            argv += [f'--{key}', p[key]]
    return [_simple(*argv, p['name'])]


def _show_run(p):
    return [_run_command(p)]


def stack_argv(action: str, name: str, file: str, *, volumes: bool = False,
               tail: Optional[int] = None) -> List[str]:
    """The exact `docker compose` argv for a stack action.

    Shared on purpose: the UI shows this and the stack manager runs it, so what
    you read is what was executed. compose reads the `.env` next to the file by itself.
    """
    base = ['docker', 'compose', '-p', name, '-f', file]
    if action == 'config':
        return base + ['config', '-q']
    if action == 'deploy':
        return base + ['up', '-d']
    if action in ('start', 'stop'):
        return base + [action]
    if action == 'down':
        return base + ['down'] + (['-v'] if volumes else [])
    if action == 'logs':
        return base + ['logs'] + (['--tail', str(tail)] if tail else [])
    raise CliError(f"Unknown stack action: {action}")


def _stack(action: str):
    def build(p):
        _need(p, 'name', 'file')
        return [_simple(*stack_argv(action, p['name'], p['file'],
                                    volumes=bool(p.get('remove_volumes')), tail=p.get('tail')))]
    return build


def _volume_create(p):
    _need(p, 'name')
    driver = ['--driver', p['driver']] if p.get('driver') and p['driver'] != 'local' else []
    return [_simple('docker', 'volume', 'create', *driver, p['name'])]


# Read-only look at a volume's contents: totals, then two folder levels (capped). Shared with VolumeManager so
# the command shown in the UI is the one that runs.
VOLUME_CONTENTS_SCRIPT = (
    'cd /data || exit 1; '
    'echo "FILES $(find . -type f | wc -l)"; '
    'echo "SIZEKB $(du -sk . | cut -f1)"; '
    'echo "ENTRIES $(find . -mindepth 1 -maxdepth 2 | wc -l)"; '
    "find . -mindepth 1 -maxdepth 2 -exec stat -c 'ENTRY|%F|%s|%Y|%n' {} + | head -n 200"
)


def _volume_contents(p):
    _need(p, 'name')
    return [['docker run --rm --network none', f"-v {_q(p['name'] + ':/data:ro')}", 'alpine',
             f"sh -c {_q(VOLUME_CONTENTS_SCRIPT)}"]]


def _volume_backup(p):
    _need(p, 'name', 'dir', 'file')
    return [['docker run --rm', f"-v {_q(p['name'] + ':/data:ro')}", f"-v {_q(p['dir'] + ':/backup')}",
             'alpine', f"tar czf {_q('/backup/' + p['file'])} -C /data ."]]


def _volume_restore(p):
    _need(p, 'name', 'dir', 'file')
    return [['docker run --rm', f"-v {_q(p['name'] + ':/data')}", f"-v {_q(p['dir'] + ':/backup:ro')}",
             'alpine', f"tar xzf {_q('/backup/' + p['file'])} -C /data"]]


def _volume_prune(p):
    names = p.get('names')
    return [_simple('docker', 'volume', 'rm', *names)] if names else [_simple('docker', 'volume', 'prune')]


def _network_create(p):
    _need(p, 'name')
    parts = ["docker network create"]
    if p.get('driver') and p['driver'] != 'bridge':
        parts.append(f"--driver {_q(p['driver'])}")
    if p.get('subnet'):
        parts.append(f"--subnet {_q(p['subnet'])}")
    if p.get('gateway'):
        parts.append(f"--gateway {_q(p['gateway'])}")
    parts.append(_q(p['name']))
    return [parts]


def _network_connect(p):
    _need(p, 'name', 'container')
    parts = ['docker network connect']
    if p.get('ip'):
        parts.append(f"--ip {_q(p['ip'])}")
    parts += [_q(p['name']), _q(p['container'])]
    return [parts]


def _image_tag(p):
    _need(p, 'image', 'repository', 'tag')
    return [_simple('docker', 'tag', p['image'], f"{p['repository']}:{p['tag']}")]


def _network_disconnect(p):
    _need(p, 'name', 'container')
    return [_simple('docker', 'network', 'disconnect', p['name'], p['container'])]


def _one(*words: str, key: str = 'name', flags: Callable[[Dict[str, Any]], List[str]] = lambda p: []):
    def build(p):
        _need(p, key)
        return [_simple(*words, *flags(p), p[key])]
    return build


OPS: Dict[str, Callable[[Dict[str, Any]], List[List[str]]]] = {
    'container.create': lambda p: [_run_command(p)],
    'container.start': _one('docker', 'start'),
    'container.stop': _container_stop,
    'container.restart': _container_restart,
    'container.delete': _container_delete,
    'container.logs': _container_logs,
    'container.update': _container_update,
    'container.retag': _container_retag,
    'container.rollback': _container_rollback,
    'container.recreate': _container_recreate,
    'container.show_run': _show_run,
    'image.pull': _one('docker', 'pull', key='image'),
    'image.tag': _image_tag,
    'image.remove': _one('docker', 'rmi', key='image', flags=lambda p: ['-f'] if p.get('force') else []),
    'image.prune': lambda p: [_simple('docker', 'image', 'prune', *(['-a'] if p.get('all') else []))],
    'network.create': _network_create,
    'network.remove': _one('docker', 'network', 'rm'),
    'network.connect': _network_connect,
    'network.disconnect': _network_disconnect,
    'volume.create': _volume_create,
    'volume.remove': _one('docker', 'volume', 'rm', flags=lambda p: ['-f'] if p.get('force') else []),
    'volume.prune': _volume_prune,
    'volume.contents': _volume_contents,
    'volume.backup': _volume_backup,
    'volume.restore': _volume_restore,
    'stack.deploy': _stack('deploy'),
    'stack.start': _stack('start'),
    'stack.stop': _stack('stop'),
    'stack.down': _stack('down'),
    'stack.logs': _stack('logs'),
}

# Actions the UI should confirm (showing the command first) before running
DESTRUCTIVE = {
    'container.delete', 'container.update', 'container.retag', 'container.rollback',
    'container.recreate', 'image.remove', 'image.prune', 'network.remove',
    'volume.remove', 'volume.prune', 'volume.restore', 'stack.down',
}

# One-line check appended to scripts so the reader sees how to confirm the result
_VERIFY: Dict[str, Callable[[Dict[str, Any]], List[str]]] = {
    'container.create': lambda p: _simple('docker', 'ps', '--filter', f"name={p['name']}"),
    'container.update': lambda p: _simple('docker', 'ps', '--filter', f"name={p['name']}"),
    'container.retag': lambda p: _simple('docker', 'ps', '--filter', f"name={p['name']}"),
    'container.rollback': lambda p: _simple('docker', 'ps', '--filter', f"name={p['name']}"),
    'container.recreate': lambda p: _simple('docker', 'ps', '--filter', f"name={p['name']}"),
    'network.create': lambda p: _simple('docker', 'network', 'inspect', p['name']),
    'volume.create': lambda p: _simple('docker', 'volume', 'inspect', p['name']),
    'stack.deploy': lambda p: _simple('docker', 'compose', '-p', p['name'], 'ps'),
}


def render(cmds: List[List[str]], mode: str = 'full', verify: Optional[List[str]] = None) -> List[str]:
    """Format commands for display. `script` mode returns a single bash script string."""
    if mode not in MODES:
        raise CliError(f"Unknown mode '{mode}'. Use one of: {', '.join(MODES)}")
    short = mode == 'short'
    lines = []
    for parts in cmds:
        keep = [x for x in parts if not (short and isinstance(x, _Extra))]
        flat = ' '.join(keep)
        # Full mode: one flag per line, but only when that helps (several flags or a long line)
        multiline = not short and (len(keep) > 3 or len(flat) > 72)
        lines.append(' \\\n  '.join(keep) if multiline else flat)
    if mode != 'script':
        return lines
    script = ['#!/bin/bash', 'set -euo pipefail', ''] + [c + '\n' for c in lines]
    if verify:
        script += ['# Verify', verify[0]]
    return ['\n'.join(script).rstrip() + '\n']


def commands(op: str, params: Optional[Dict[str, Any]] = None, mode: str = 'full') -> List[str]:
    """The docker command(s) equivalent to `op`, formatted for `mode`."""
    if op not in OPS:
        raise CliError(f"Unknown operation: {op}")
    if mode not in MODES:
        raise CliError(f"Unknown mode '{mode}'. Use one of: {', '.join(MODES)}")
    p = params or {}
    if not isinstance(p, dict):
        raise CliError("params must be an object")
    cmds = OPS[op](p)
    verify = _VERIFY[op](p) if op in _VERIFY else None
    return render(cmds, mode, verify)
