"""
DockerMate - Stack Manager Service
==================================

A stack is a folder in the stacks directory holding a ``docker-compose.yml`` (and an
optional ``.env`` for variable overrides). The files are the source of truth and
``docker compose`` does all the work, so every compose feature works (networks with
service-name DNS, depends_on, healthchecks, profiles, build, ...).

The commands run here are the ones the UI shows: both use ``backend.cli.stack_argv``.
The manager adds two flags only because compose runs inside DockerMate's container,
where relative paths in a compose file (``./data:/data``) must resolve on the host.

Usage:
    with StackManager() as manager:
        manager.create_stack('media', compose_yaml)
        manager.deploy_stack('media')
        manager.stop_stack('media')
        manager.delete_stack('media', remove_volumes=True)
"""

import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import yaml
from docker.errors import NotFound
from sqlalchemy.orm import Session

from backend import cli
from backend.models.database import SessionLocal
from backend.services import annotations
from backend.utils.docker_client import get_docker_client
from backend.utils.exceptions import StackDeploymentError, StackNotFoundError, ValidationError
from backend.utils.host_path import host_path
from config import Config

logger = logging.getLogger(__name__)

PROJECT_LABEL = 'com.docker.compose.project'
SERVICE_LABEL = 'com.docker.compose.service'
COMPOSE_FILE = 'docker-compose.yml'
_NAME = re.compile(r'^[a-z0-9][a-z0-9_-]*$')  # what compose accepts as a project name
_ENV_KEY = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')

_TIMEOUTS = {'config': 30, 'deploy': 900, 'start': 180, 'stop': 180, 'down': 300}  # seconds


def _compose_command() -> List[str]:
    """The compose executable: the standalone binary in DockerMate's image, else the docker plugin."""
    standalone = shutil.which('docker-compose')
    return [standalone] if standalone else ['docker', 'compose']


def _escape_dollars(value: Any) -> Any:
    """Compose reads $VAR in a file as interpolation; a literal $ must be written $$."""
    if isinstance(value, str):
        return value.replace('$', '$$')
    if isinstance(value, list):
        return [_escape_dollars(v) for v in value]
    if isinstance(value, dict):
        return {k: _escape_dollars(v) for k, v in value.items()}
    return value


def _tail(text: str, lines: int = 8) -> str:
    """The last few lines of compose output: that is where its error is."""
    kept = [line for line in (text or '').strip().splitlines() if line.strip()]
    return '\n'.join(kept[-lines:]) or 'docker compose failed without any output'


class StackManager:
    """Compose stacks stored as folders, run with the real docker compose."""

    def __init__(self, db: Optional[Session] = None):
        self.db = db or SessionLocal()
        self._owns_session = db is None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._owns_session and self.db:
            self.db.close()

    # ------------------------------------------------------------------
    # Names, paths and files
    # ------------------------------------------------------------------

    @staticmethod
    def _sanitize_name(name: str) -> str:
        """Lowercase, invalid characters become '-' (compose project names are lowercase)."""
        cleaned = re.sub(r'[^a-z0-9_-]', '-', (name or '').strip().lower())
        return re.sub(r'-+', '-', cleaned).strip('-_')

    @staticmethod
    def _dir(name: str) -> str:
        """The stack's folder. The one place a stack name becomes a path, so it is checked here, every time."""
        root = os.path.realpath(Config.STACKS_DIR)
        path = os.path.realpath(os.path.join(root, name)) if _NAME.match(name or '') else root
        if not path.startswith(root + os.sep):
            raise ValidationError("Stack name must start with a letter or digit and use only letters, digits, '_' or '-'")
        return path

    def _inside(self, name: str, rel: str) -> str:
        """A path the stack's compose file names (e.g. env_file), kept inside the stack's own folder."""
        folder = self._dir(name)
        path = os.path.realpath(os.path.join(folder, rel))
        if not path.startswith(folder + os.sep):
            raise ValidationError(f"'{rel}' points outside the stack's folder")
        return path

    def _file(self, name: str) -> str:
        return os.path.join(self._dir(name), COMPOSE_FILE)

    def _find(self, name_or_id: str) -> str:
        """The stack's name if it exists (the name is also its id). Never builds a path from unchecked input."""
        name = (name_or_id or '').strip()
        try:
            found = os.path.isfile(self._file(name))
        except ValidationError:
            found = False
        if not found:
            raise StackNotFoundError(f"Stack '{name_or_id}' not found")
        return name

    @staticmethod
    def _parse_yaml(compose_yaml: str) -> dict:
        try:
            data = yaml.safe_load(compose_yaml)
        except yaml.YAMLError as e:
            raise ValidationError(f"Invalid YAML: {e}")
        if not isinstance(data, dict):
            raise ValidationError("Compose file must be a YAML object")
        if not isinstance(data.get('services'), dict) or not data['services']:
            raise ValidationError("Compose file must have a 'services' section with at least one service")
        return data

    @staticmethod
    def _read(path: str) -> str:
        with open(path) as f:
            return f.read()

    @staticmethod
    def _write(path: str, text: str) -> None:
        tmp = f"{path}.tmp"
        with open(tmp, 'w') as f:
            f.write(text)
        os.replace(tmp, path)

    def _write_env(self, name: str, env_vars: Optional[Dict[str, str]]) -> None:
        """Variable overrides go in the stack's .env, which compose reads by itself."""
        path = os.path.join(self._dir(name), '.env')
        if not env_vars:
            return
        lines = []
        for key, value in env_vars.items():
            value = str(value)
            if not _ENV_KEY.match(str(key)) or '\n' in value or "'" in value:
                raise ValidationError(f"Invalid variable {key!r}: use letters, digits and _, and no newline or single quote")
            lines.append(f"{key}='{value}'" if re.search(r'[\s#"$\\]', value) else f"{key}={value}")
        self._write(path, '\n'.join(lines) + '\n')

    def _write_env_text(self, name: str, env_text: str) -> None:
        """An existing .env (e.g. from Portainer or an old server) is kept as it is; compose validates it."""
        self._write_env_text_to(os.path.join(self._dir(name), '.env'), env_text)

    def _write_env_text_to(self, path: str, env_text: str) -> None:
        self._write(path, env_text.rstrip('\n') + '\n')

    def _read_env(self, name: str) -> Dict[str, str]:
        path = os.path.join(self._dir(name), '.env')
        result: Dict[str, str] = {}
        if os.path.isfile(path):
            for line in self._read(path).splitlines():
                if '=' in line and not line.lstrip().startswith('#'):
                    key, _, value = line.partition('=')
                    result[key.strip()] = value.strip().strip("'\"")
        return result

    # ------------------------------------------------------------------
    # Running docker compose
    # ------------------------------------------------------------------

    def _run(self, name: str, action: str, file: Optional[str] = None, **options) -> str:
        """Run one compose action for a stack and return its output; raise StackDeploymentError on failure."""
        directory = self._dir(name)
        file = file or self._file(name)
        if host_path(directory) != directory:
            # Inside DockerMate's own container the stacks folder is not where the host (and so the Docker
            # daemon) sees it: run compose where the paths are the host's, so env_file, secrets, configs and
            # relative binds all resolve.
            argv = cli.stack_argv(action, name, host_path(file), **options)
            return self._run_in_helper(action, argv[2:], host_path(directory))
        argv = cli.stack_argv(action, name, file, **options)
        command = _compose_command() + argv[2:]  # argv starts with ['docker', 'compose']
        logger.info(f"Running: {' '.join(command)}")
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=_TIMEOUTS[action])
        except FileNotFoundError:
            raise StackDeploymentError("docker compose is not installed on this host")
        except subprocess.TimeoutExpired:
            raise StackDeploymentError(f"docker compose {action} took longer than {_TIMEOUTS[action]} seconds")
        if result.returncode != 0:
            raise StackDeploymentError(_tail(result.stderr or result.stdout))
        return (result.stdout or '') + (result.stderr or '')

    @staticmethod
    def _run_in_helper(action: str, compose_args: List[str], host_dir: str) -> str:
        """Run compose in a short-lived copy of DockerMate's own image, with the stacks folder mounted at its
        real host path. Returns compose's output; raises StackDeploymentError on failure."""
        binary = shutil.which('docker-compose')
        if not binary:
            raise StackDeploymentError("docker compose is not installed in DockerMate's image")
        client = get_docker_client()
        try:
            own = client.containers.get(os.environ.get('HOSTNAME', ''))
        except Exception as e:
            raise StackDeploymentError(f"Could not find DockerMate's own container to run compose with: {e}")
        stacks_root = host_path(Config.STACKS_DIR)
        socket = next((m.get('Source') for m in own.attrs.get('Mounts', [])
                       if m.get('Destination') == '/var/run/docker.sock'), None) or '/var/run/docker.sock'
        logger.info(f"Running in a helper container: docker-compose {' '.join(compose_args)}")
        helper = None
        try:
            helper = client.containers.run(
                own.attrs['Image'], command=compose_args, entrypoint=[binary], detach=True,
                user=own.attrs.get('Config', {}).get('User') or None,
                group_add=own.attrs.get('HostConfig', {}).get('GroupAdd') or None,
                working_dir=host_dir, network_mode='none',
                volumes={socket: {'bind': '/var/run/docker.sock', 'mode': 'rw'},
                         stacks_root: {'bind': stacks_root, 'mode': 'ro'}},
                labels={'com.dockermate.helper': 'compose'},
            )
            try:
                code = helper.wait(timeout=_TIMEOUTS[action]).get('StatusCode', 1)
            except Exception:  # the SDK raises its read timeout here
                helper.kill()
                raise StackDeploymentError(f"docker compose {action} took longer than {_TIMEOUTS[action]} seconds")
            output = helper.logs(stdout=True, stderr=True).decode('utf-8', errors='replace')
        except StackDeploymentError:
            raise
        except Exception as e:
            raise StackDeploymentError(f"Could not start the compose helper container: {e}")
        finally:
            if helper is not None:
                try:
                    helper.remove(force=True)
                except Exception as e:
                    logger.warning(f"Could not remove the compose helper container: {e}")
        if code != 0:
            raise StackDeploymentError(_tail(output))
        return output

    def _validate_with_compose(self, name: str, candidate_file: str) -> str:
        """Let compose itself judge the file (variables, networks, depends_on...). Returns its warnings."""
        try:
            return self._run(name, 'config', file=candidate_file)
        except StackDeploymentError as e:
            raise ValidationError(f"docker compose rejected the file: {e}")

    def _missing_files(self, name: str, data: dict) -> Dict[str, List[str]]:
        """Relative files the compose file reads from its own folder that are not there yet.

        env_file: entries (Portainer writes `stack.env`), and `file:` of secrets and configs.
        Absolute paths and paths outside the stack folder are compose's business.
        """
        def absent(path) -> Optional[str]:
            if not isinstance(path, str) or os.path.isabs(path) or path.startswith('~'):
                return None
            try:
                full = self._inside(name, path)
            except ValidationError:
                return None  # outside the folder: compose's business, not ours to create
            return None if os.path.exists(full) else path

        env_files: List[str] = []
        for cfg in (data.get('services') or {}).values():
            entries = cfg.get('env_file') if isinstance(cfg, dict) else None
            for entry in [entries] if isinstance(entries, (str, dict)) else entries or []:
                if isinstance(entry, dict):
                    entry = entry.get('path') if entry.get('required') is not False else None
                if absent(entry) and entry not in env_files:
                    env_files.append(entry)
        others: List[str] = []
        for kind in ('secrets', 'configs'):
            for key, cfg in (data.get(kind) or {}).items():
                path = absent(cfg.get('file')) if isinstance(cfg, dict) else None
                if path and path not in others:
                    others.append(path)
        return {'env_files': env_files, 'other_files': others}

    def _preflight(self, name: str, data: dict, compose_output: str) -> List[str]:
        """Things that would make a deploy differ from what the user expects, e.g. after moving a stack in."""
        warnings: List[str] = []
        folder = host_path(self._dir(name))
        for service, cfg in (data.get('services') or {}).items():
            cfg = cfg if isinstance(cfg, dict) else {}
            for volume in cfg.get('volumes') or []:
                source = (volume.get('source') if volume.get('type') == 'bind' else None) if isinstance(volume, dict) \
                    else str(volume).split(':')[0]
                if source and str(source).startswith(('.', '~')):
                    warnings.append(f"{service}: the bind mount '{source}' is relative, so it now points inside {folder}. "
                                    f"Copy the existing data there or change it to an absolute path, or the service starts empty.")
            if 'build' in cfg:
                warnings.append(f"{service}: has a 'build:' section, so the build files must exist in {folder}.")
        client = get_docker_client()
        for kind, lookup in (('networks', client.networks.get), ('volumes', client.volumes.get)):
            for key, cfg in (data.get(kind) or {}).items():
                if not (isinstance(cfg, dict) and cfg.get('external')):
                    continue
                actual = cfg.get('name') or (cfg['external'].get('name') if isinstance(cfg['external'], dict) else None) or key
                try:
                    lookup(actual)
                except NotFound:
                    warnings.append(f"The external {kind[:-1]} '{actual}' does not exist yet; deploy will fail until you create it.")
                except Exception as e:  # Docker unreachable: not this check's problem
                    logger.warning(f"Could not check external {kind[:-1]} {actual}: {e}")
        warnings += [f"docker compose: {line.strip()}" for line in compose_output.splitlines() if 'is not set' in line]
        existing = self._containers_by_project().get(name, [])
        if existing:
            warnings.append(f"{len(existing)} existing container(s) already belong to a project called '{name}'. Deploy adopts "
                            f"them and only recreates those whose settings differ; named volumes are kept.")
        return warnings

    # ------------------------------------------------------------------
    # Describing stacks (files + live containers)
    # ------------------------------------------------------------------

    @staticmethod
    def _containers_by_project() -> Dict[str, list]:
        grouped: Dict[str, list] = {}
        for c in get_docker_client().containers.list(all=True, filters={'label': PROJECT_LABEL}):
            grouped.setdefault((c.labels or {}).get(PROJECT_LABEL, ''), []).append(c)
        return grouped

    @staticmethod
    def _iso(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()

    def _describe(self, name: str, containers: list, notes: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
        compose_path = self._file(name)
        compose_yaml = self._read(compose_path)
        try:
            data = yaml.safe_load(compose_yaml) or {}
        except yaml.YAMLError:
            data = {}
        services = list((data.get('services') or {}).keys()) if isinstance(data, dict) else []
        running = sum(1 for c in containers if c.status == 'running')
        note = notes.get(name, {})
        stat = os.stat(compose_path)
        return {
            'id': name,  # the name is the id
            'name': name,
            'description': note.get('description'),
            'compose_yaml': compose_yaml,
            'compose_version': data.get('version') if isinstance(data, dict) else None,
            'status': 'running' if running else 'stopped',
            'file_path': host_path(compose_path),  # shown in the UI's commands, so it must be a host path
            'services': services,
            'service_count': len(services),
            'container_ids': [c.id for c in containers],
            'running_services': running,
            'stopped_services': len(containers) - running,
            'total_services': len(containers),
            'env_vars': self._read_env(name),
            'managed': True,
            'auto_start': False,
            'created_at': self._iso(os.stat(self._dir(name)).st_ctime),
            'updated_at': self._iso(stat.st_mtime),
            'deployed_at': note.get('deployed_at'),
        }

    def _stack_names(self) -> List[str]:
        if not os.path.isdir(Config.STACKS_DIR):
            return []
        return sorted(e.name for e in os.scandir(Config.STACKS_DIR)
                      if e.is_dir() and _NAME.match(e.name) and os.path.isfile(os.path.join(e.path, COMPOSE_FILE)))

    def list_stacks(self, include_external: bool = False) -> dict:
        """Stacks in the stacks folder; with include_external also compose projects started elsewhere."""
        try:
            grouped = self._containers_by_project()
            notes = annotations.all_for(self.db, 'stack')
            stacks = [self._describe(name, grouped.get(name, []), notes) for name in self._stack_names()]
            if include_external:
                known = set(self._stack_names())
                for project, containers in sorted(grouped.items()):
                    if project and project not in known:
                        running = sum(1 for c in containers if c.status == 'running')
                        stacks.append({
                            'id': project, 'name': project, 'status': 'running' if running else 'stopped',
                            'managed': False, 'service_count': len(containers), 'running_services': running,
                            'container_ids': [c.id for c in containers], 'services': [], 'compose_yaml': None,
                        })
            return {'success': True, 'stacks': stacks, 'count': len(stacks)}
        except Exception as e:
            logger.error(f"Error listing stacks: {e}")
            return {'success': False, 'error': str(e), 'stacks': [], 'count': 0}

    def get_stack(self, name_or_id: str) -> dict:
        """One stack with the state of each of its containers (service_details)."""
        name = self._find(name_or_id)
        containers = self._containers_by_project().get(name, [])
        stack = self._describe(name, containers, annotations.all_for(self.db, 'stack'))
        stack['service_details'] = [{
            'id': c.id[:12],
            'name': c.name,
            'status': c.status,
            # the image the container was created from; an image with several tags would show an arbitrary one
            'image': (c.attrs.get('Config') or {}).get('Image') or (c.image.tags[0] if c.image.tags else c.image.id[:12]),
            'ports': c.ports,
        } for c in containers]
        return {'success': True, 'stack': stack}

    # ------------------------------------------------------------------
    # Adopting a compose project that DockerMate did not create
    # ------------------------------------------------------------------

    def draft_from_project(self, name: str) -> dict:
        """A compose file rebuilt from a running external project's containers, for review before it is saved.

        Lossy on purpose (see the warnings): the real file is always better when it can be found.
        """
        name = (name or '').strip()
        if _NAME.match(name) and os.path.isdir(self._dir(name)):
            raise ValidationError(f"'{name}' is already a DockerMate stack")
        containers = self._containers_by_project().get(name)
        if not containers:
            raise StackNotFoundError(f"No compose project '{name}' found")

        services: Dict[str, dict] = {}
        volumes: Dict[str, dict] = {}
        networks: Dict[str, dict] = {}
        for c in containers:
            attrs = c.attrs
            cfg, host = attrs.get('Config', {}), attrs.get('HostConfig', {})
            try:
                image_attrs = c.image.attrs
            except Exception:
                image_attrs = None
            image_cfg = (image_attrs or {}).get('Config', {})
            p = cli.params_from_inspect(attrs, image_attrs, mask_secrets=False)
            labels = cfg.get('Labels') or {}
            service = labels.get(SERVICE_LABEL) or p['name']
            if service in services:  # scaled replicas share one service entry
                continue

            svc: Dict[str, Any] = {'image': p['image']}
            if p['name'] not in (f"{name}-{service}-1", f"{name}_{service}_1"):
                svc['container_name'] = p['name']
            if p['ports']:
                svc['ports'] = [f"{host_side}:{cport.replace('/tcp', '')}" if host_side else cport.replace('/tcp', '')
                                for cport, host_side in p['ports'].items()]
            mounts = []
            for m in attrs.get('Mounts') or []:
                if m.get('Type') == 'bind':
                    mounts.append(f"{m['Source']}:{m['Destination']}" + ('' if m.get('RW', True) else ':ro'))
                elif m.get('Type') == 'volume' and m.get('Name'):
                    mounts.append(f"{m['Name']}:{m['Destination']}" + ('' if m.get('RW', True) else ':ro'))
                    volumes[m['Name']] = {'external': True, 'name': m['Name']}  # keep the exact volume, never prefix or delete it
            if mounts:
                svc['volumes'] = mounts
            if p['env_vars']:
                svc['environment'] = _escape_dollars(p['env_vars'])
            # compose's own labels are rebuilt on deploy; org.opencontainers.* ones belong to the image
            extra_labels = {k: v for k, v in p['labels'].items()
                            if not k.startswith(('com.docker.compose.', 'org.opencontainers.image.'))}
            if extra_labels:
                svc['labels'] = _escape_dollars(extra_labels)
            if p['restart_policy'] and p['restart_policy'] != 'no':
                svc['restart'] = p['restart_policy']
            for key, image_key in (('command', 'Cmd'), ('entrypoint', 'Entrypoint')):
                if cfg.get(image_key) and cfg.get(image_key) != image_cfg.get(image_key):
                    svc[key] = _escape_dollars(cfg[image_key])
            if cfg.get('User') and cfg.get('User') != image_cfg.get('User'):
                svc['user'] = cfg['User']
            if host.get('Privileged'):
                svc['privileged'] = True
            if host.get('CapAdd'):
                svc['cap_add'] = host['CapAdd']
            if p['cpu_limit']:
                svc['cpus'] = p['cpu_limit']
            if p['memory_limit']:
                svc['mem_limit'] = p['memory_limit']
            if host.get('NetworkMode') == 'host':
                svc['network_mode'] = 'host'
            else:
                custom = [n for n in (attrs.get('NetworkSettings', {}).get('Networks') or {})
                          if n not in (f"{name}_default", 'bridge')]
                if custom:
                    svc['networks'] = custom
                    networks.update({n: {'external': True, 'name': n} for n in custom})
            services[service] = svc

        data: Dict[str, Any] = {'services': services}
        if volumes:
            data['volumes'] = volumes
        if networks:
            data['networks'] = networks
        first = (containers[0].labels or {})
        return {
            'success': True,
            'name': name,
            'compose_yaml': yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
            'original_file': first.get('com.docker.compose.project.config_files'),
            'original_folder': first.get('com.docker.compose.project.working_dir'),
            'warnings': [
                "Rebuilt from the running containers, so treat it as a draft: healthchecks, depends_on, devices, logging "
                "and similar settings are not reconstructed. Use the original compose file if you can find it.",
                "Deploying it may recreate containers whose settings differ. Named volumes (kept as external) and "
                "bind-mounted data are not touched.",
                "Environment values, including any passwords, are written into the file exactly as they are.",
            ],
        }

    # ------------------------------------------------------------------
    # Create / update
    # ------------------------------------------------------------------

    def create_stack(self, name: str, compose_yaml: str, description: str = None, env_vars: dict = None,
                     env_text: str = None) -> dict:
        """Save a new stack (nothing runs until you deploy it).

        Also the way in for stacks from Portainer or an older host: keep the project name the same and
        deploy adopts the existing containers. The result's `warnings` say what will differ.
        """
        asked_name, name = name, self._sanitize_name(name)
        if not _NAME.match(name):
            raise ValidationError("Stack name must start with a letter or digit and use only letters, digits, '_' or '-'")
        if os.path.exists(self._file(name)):
            raise ValidationError(f"Stack '{name}' already exists")
        data = self._parse_yaml(compose_yaml)

        # The folder may already exist with files copied in for this stack; then only what we write is undone on failure
        made_folder = not os.path.exists(self._dir(name))
        written: List[str] = []
        os.makedirs(self._dir(name), exist_ok=True)
        try:
            self._write(self._file(name), compose_yaml)
            written.append(self._file(name))
            has_env_text = bool(env_text and env_text.strip())
            if has_env_text:
                self._write_env_text(name, env_text)
            else:
                self._write_env(name, env_vars)
            if has_env_text or env_vars:
                written.append(os.path.join(self._dir(name), '.env'))

            missing = self._missing_files(name, data)
            extra_notes: List[str] = []
            if missing['env_files']:
                if not has_env_text:
                    raise ValidationError(
                        f"The compose file reads {', '.join(missing['env_files'])} (env_file:). Paste that file's contents "
                        f"into the .env box and DockerMate saves it next to the compose file.")
                for rel in missing['env_files']:  # Portainer keeps a stack's variables in one stack.env
                    path = self._inside(name, rel)
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    self._write_env_text_to(path, env_text)
                    written.append(path)
                    extra_notes.append(f"Saved the .env contents as {rel}, which the compose file reads (env_file).")
            if missing['other_files']:
                raise ValidationError(
                    f"The compose file needs these files next to it: {', '.join(missing['other_files'])}. DockerMate cannot "
                    f"upload them: create the folder {host_path(self._dir(name))} if needed, copy them into it, then import again "
                    f"(a folder without a docker-compose.yml is fine).")

            compose_output = self._validate_with_compose(name, self._file(name))
            warnings = extra_notes + self._preflight(name, data, compose_output)
        except Exception:
            if made_folder:
                shutil.rmtree(self._dir(name), ignore_errors=True)  # a half-made stack must not stay behind
            else:
                for path in written:
                    if os.path.exists(path):
                        os.remove(path)
            raise

        if description:
            annotations.set_value(self.db, 'stack', name, 'description', description)
        self._mark_managed(name, self._containers_by_project().get(name, []))  # an adopted project's containers belong to this stack now
        if name != (asked_name or '').strip():
            warnings.insert(0, f"The name was saved as '{name}' (compose project names are lowercase letters, digits, - and _). "
                               f"To adopt existing containers it must match the old project's name.")
        stack = self.get_stack(name)['stack']
        logger.info(f"Stack '{name}' created with {stack['service_count']} services")
        return {'success': True, 'stack': stack, 'warnings': warnings,
                'message': f"Stack '{name}' created with {stack['service_count']} services"}

    def update_stack(self, name_or_id: str, compose_yaml: str, description: str = None, redeploy: bool = False) -> dict:
        """Replace a stack's compose file. With redeploy, `up -d` recreates the services that changed."""
        name = self._find(name_or_id)
        self._parse_yaml(compose_yaml)

        candidate = os.path.join(self._dir(name), 'docker-compose.candidate.yml')
        self._write(candidate, compose_yaml)
        try:
            self._validate_with_compose(name, candidate)
            os.replace(candidate, self._file(name))  # only a valid file replaces the old one
        finally:
            if os.path.exists(candidate):
                os.remove(candidate)

        if description is not None:
            annotations.set_value(self.db, 'stack', name, 'description', description or None)
        result = {'success': True, 'message': f"Stack '{name}' updated"}
        if redeploy:
            result.update(self.deploy_stack(name))
            result['message'] = f"Stack '{name}' updated and redeployed"
        else:
            result['stack'] = self.get_stack(name)['stack']
        return result

    # ------------------------------------------------------------------
    # Run: deploy / start / stop / delete
    # ------------------------------------------------------------------

    def _mark_managed(self, name: str, containers: list) -> None:
        """Containers of a DockerMate stack show up as managed on the containers page."""
        annotations.set_many(self.db, 'container',
                             {c.name.lstrip('/'): {'managed': 'true'} for c in containers})

    def deploy_stack(self, name_or_id: str) -> dict:
        """`docker compose up -d`: creates what is missing and recreates what changed."""
        name = self._find(name_or_id)
        self._run(name, 'deploy')

        containers = self._containers_by_project().get(name, [])
        self._mark_managed(name, containers)
        annotations.set_value(self.db, 'stack', name, 'deployed_at', datetime.now(timezone.utc).isoformat())
        networks = get_docker_client().networks.list(filters={'label': f'{PROJECT_LABEL}={name}'})
        return {
            'success': True,
            'stack': self.get_stack(name)['stack'],
            'deployed': {'containers': len(containers), 'networks': len(networks)},
            'message': f"Stack '{name}' deployed successfully",
        }

    def start_stack(self, name_or_id: str) -> dict:
        """`docker compose start`: starts the stack's existing containers."""
        name = self._find(name_or_id)
        if not self._containers_by_project().get(name):
            raise StackDeploymentError("This stack has no containers yet. Deploy it first")
        self._run(name, 'start')
        count = len(self._containers_by_project().get(name, []))
        return {'success': True, 'stack': name, 'started': count, 'message': f"Started {count} containers"}

    def stop_stack(self, name_or_id: str) -> dict:
        """`docker compose stop`."""
        name = self._find(name_or_id)
        self._run(name, 'stop')
        count = len(self._containers_by_project().get(name, []))
        return {'success': True, 'stack': name, 'stopped': count, 'message': f"Stopped {count} containers"}

    def delete_stack(self, name_or_id: str, remove_volumes: bool = False) -> dict:
        """
        `docker compose down` (with -v to remove volumes), then delete the stack's compose file.
        If compose cannot take the stack down, nothing is deleted so you can retry.
        """
        name = self._find(name_or_id)
        names = [c.name.lstrip('/') for c in self._containers_by_project().get(name, [])]
        self._run(name, 'down', volumes=remove_volumes)

        for container_name in names:
            annotations.forget(self.db, 'container', container_name)
        annotations.forget(self.db, 'stack', name)

        # Remove only the files DockerMate owns. Anything else in the folder (data a compose file
        # bind-mounts, e.g. ./data) is the user's, so it stays, and so does the folder around it.
        directory = self._dir(name)
        for owned in (COMPOSE_FILE, '.env', 'docker-compose.candidate.yml'):
            if os.path.isfile(os.path.join(directory, owned)):
                os.remove(os.path.join(directory, owned))
        kept_data = bool(os.listdir(directory))
        if not kept_data:
            os.rmdir(directory)
        message = f"Stack '{name}' deleted successfully"
        if kept_data:
            message += f" (the folder {host_path(directory)} still holds your data and was left in place)"
        return {'success': True, 'stack': name, 'message': message}
