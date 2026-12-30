"""
DockerMate - Volume Manager Service
===================================

Docker volumes, read live from the Docker daemon. Docker is the source of truth
for what exists; our own notes (adopted/released) live in the annotations table.

* CRUD through the Docker SDK (list, get, create, delete).
* Usage tracking: which containers mount which volumes.
* Adopt / release: a note saying DockerMate manages (or stopped managing) a volume.
* Prune: removes unused volumes that DockerMate manages. Volumes it does not
  manage are never touched.
* Backup / restore: a throwaway helper container runs `tar` against the volume,
  writing to / reading from the exports folder. The commands are exactly the
  ones backend/cli.py shows ('volume.backup' / 'volume.restore').

Usage
-----
    with VolumeManager() as manager:
        manager.list_volumes()
        manager.create_volume('data-vol')
        manager.backup_volume('data-vol')
"""

import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from docker.errors import APIError, ContainerError, NotFound
from sqlalchemy.orm import Session

from backend import cli
from backend.models.database import SessionLocal
from backend.services import annotations
from backend.utils.docker_client import get_docker_client
from backend.utils.host_path import host_path
from backend.utils.exceptions import (
    DockerConnectionError,
    ValidationError,
    VolumeInUseError,
    VolumeNotFoundError,
)
from config import Config

logger = logging.getLogger(__name__)

_HELPER_IMAGE = 'alpine'
COMPOSE_PROJECT_LABEL = 'com.docker.compose.project'
_CONTENTS_TIMEOUT = 60        # seconds for a look inside a volume
_CONTENTS_OUTPUT_CAP = 200_000  # bytes of helper output we read
_NEIGHBOUR_SECONDS = 60       # containers created this close to a volume are named as likely owners
_BACKUP_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*\.tar\.gz$')
_DF_TTL = 30  # seconds; `docker system df` is slow on hosts with many volumes

# shortcut: per-process cache of volume sizes, fine for one gunicorn worker.
_df_cache: Dict[str, Any] = {'at': 0.0, 'sizes': {}}


def _volume_sizes(client) -> Dict[str, Optional[int]]:
    """Volume name -> size in bytes. Only `docker system df` fills this in, so cache it briefly."""
    if time.monotonic() - _df_cache['at'] < _DF_TTL:
        return _df_cache['sizes']
    try:
        sizes = {}
        for vol in client.df().get('Volumes') or []:
            size = (vol.get('UsageData') or {}).get('Size')
            sizes[vol.get('Name')] = size if size is not None and size >= 0 else None
    except Exception as e:
        logger.warning(f"Volume sizes unavailable: {e}")
        sizes = {}
    _df_cache.update(at=time.monotonic(), sizes=sizes)
    return sizes


def _parse_docker_time(value: Optional[str]) -> Optional[datetime]:
    """Docker timestamps carry nanoseconds and a Z or offset; None when unreadable."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(re.sub(r'(\.\d{6})\d+', r'\1', value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _looks_like(entries: List[Dict[str, Any]]) -> Optional[str]:
    """A guess at the kind of data from well-known file names in the first two levels."""
    names = {e['path'].rsplit('/', 1)[-1] for e in entries}
    folders = {e['path'] for e in entries if e['type'] == 'folder'}
    if 'PG_VERSION' in names:
        return 'PostgreSQL data'
    if 'ibdata1' in names or 'mysql' in folders:
        return 'MySQL / MariaDB data'
    if 'dump.rdb' in names or 'appendonly.aof' in names or 'appendonlydir' in names:
        return 'Redis data'
    if 'mongod.lock' in names or 'WiredTiger' in names:
        return 'MongoDB data'
    if any(n.endswith(('.sqlite', '.sqlite3', '.db')) for n in names):
        return 'SQLite database'
    return None


class VolumeManager:
    """Docker volume management (live from Docker, plus our notes)."""

    def __init__(self, db: Optional[Session] = None):
        self.db = db or SessionLocal()
        self._owns_session = db is None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._owns_session and self.db:
            self.db.close()

    # =========================================================================
    # READ
    # =========================================================================

    def _describe(self, docker_volume, usage: List[Dict], notes: Dict, sizes: Dict) -> Dict[str, Any]:
        """One volume as the API/UI shape."""
        attrs = docker_volume.attrs
        name = docker_volume.name
        return {
            'id': name,         # Docker identifies volumes by name (the UI keys its list on id)
            'volume_id': name,
            'name': name,
            'driver': attrs.get('Driver', 'local'),
            'mount_point': attrs.get('Mountpoint', ''),
            'labels': attrs.get('Labels') or {},
            'options': attrs.get('Options') or {},
            'size_bytes': sizes.get(name),
            'managed': annotations.is_managed(attrs.get('Labels'), notes.get(name)),
            'compose_project': (attrs.get('Labels') or {}).get(COMPOSE_PROJECT_LABEL),
            'created_at': attrs.get('CreatedAt'),
            'containers_using': len(usage),
            'container_names': [c['name'].lstrip('/') for c in usage],
            'mount_details': usage,
        }

    def list_volumes(self, include_external: bool = True, driver_filter: Optional[str] = None) -> Dict[str, Any]:
        """All volumes with usage and size. CLI equivalent: docker volume ls"""
        try:
            client = get_docker_client()
            usage_map = self._build_volume_usage_map()
            notes = annotations.all_for(self.db, 'volume')
            sizes = _volume_sizes(client)

            result = []
            for docker_volume in client.volumes.list():
                data = self._describe(docker_volume, usage_map.get(docker_volume.name, []), notes, sizes)
                if not include_external and not data['managed']:
                    continue
                if driver_filter and data['driver'] != driver_filter:
                    continue
                result.append(data)

            result.sort(key=lambda v: v['name'])
            return {'success': True, 'volumes': result, 'count': len(result)}
        except Exception as e:
            logger.error(f"Failed to list volumes: {e}")
            raise DockerConnectionError(f"Failed to list volumes: {str(e)}")

    def get_volume(self, name_or_id: str) -> Dict[str, Any]:
        """One volume with full details. CLI equivalent: docker volume inspect <name>"""
        try:
            client = get_docker_client()
            try:
                docker_volume = client.volumes.get(name_or_id)
            except NotFound:
                raise VolumeNotFoundError(f"Volume not found: {name_or_id}")
            usage = self._build_volume_usage_map().get(docker_volume.name, [])
            data = self._describe(docker_volume, usage, annotations.all_for(self.db, 'volume'),
                                  _volume_sizes(client))
            return {'success': True, 'volume': data}
        except VolumeNotFoundError:
            raise
        except Exception as e:
            logger.error(f"Failed to get volume {name_or_id}: {e}")
            raise DockerConnectionError(f"Failed to get volume: {str(e)}")

    # =========================================================================
    # CREATE / DELETE
    # =========================================================================

    def create_volume(self, name: str, driver: str = 'local', labels: Optional[Dict] = None,
                      options: Optional[Dict] = None) -> Dict[str, Any]:
        """Create a volume, labelled as created by DockerMate. CLI: docker volume create <name>"""
        logger.info(f"Creating volume: {name} (driver={driver})")
        self._validate_volume_name(name)

        try:
            client = get_docker_client()
            try:
                client.volumes.get(name)
                raise ValidationError(f"Volume already exists: {name}")
            except NotFound:
                pass

            docker_volume = client.volumes.create(
                name=name,
                driver=driver,
                labels={**(labels or {}), annotations.MANAGED_LABEL: 'true'},
                driver_opts=options or {},
            )
            _df_cache['at'] = 0.0
            data = self._describe(docker_volume, [], {}, {})
            return {'success': True, 'volume': data, 'message': f"Volume '{name}' created successfully"}
        except ValidationError:
            raise
        except Exception as e:
            logger.error(f"Failed to create volume {name}: {e}")
            raise DockerConnectionError(f"Failed to create volume: {str(e)}")

    def delete_volume(self, name_or_id: str, force: bool = False) -> Dict[str, Any]:
        """
        Delete a volume. Refuses a volume in use unless force=True, which stops the
        containers using it first. CLI equivalent: docker volume rm <name>
        """
        logger.info(f"Deleting volume: {name_or_id} (force={force})")
        try:
            client = get_docker_client()
            volume_name = self.get_volume(name_or_id)['volume']['name']
            usage = self._build_volume_usage_map().get(volume_name, [])

            if usage and not force:
                names = ', '.join(c['name'].lstrip('/') for c in usage)
                raise VolumeInUseError(
                    f"Volume is in use by containers: {names}. Use force=true to delete anyway."
                )
            for container_info in usage:
                try:
                    client.containers.get(container_info['id']).stop(timeout=5)
                    logger.info(f"Stopped container {container_info['name']}")
                except Exception as e:
                    logger.warning(f"Failed to stop container {container_info['name']}: {e}")

            client.volumes.get(volume_name).remove(force=force)
            annotations.forget(self.db, 'volume', volume_name)
            _df_cache['at'] = 0.0
            return {'success': True, 'message': f"Volume '{volume_name}' deleted successfully"}
        except (VolumeNotFoundError, VolumeInUseError):
            raise
        except NotFound:
            raise VolumeNotFoundError(f"Volume not found: {name_or_id}")
        except Exception as e:
            logger.error(f"Failed to delete volume {name_or_id}: {e}")
            raise DockerConnectionError(f"Failed to delete volume: {str(e)}")

    # =========================================================================
    # ADOPT / RELEASE (a note; Docker is unchanged)
    # =========================================================================

    def adopt_volume(self, name_or_id: str) -> Dict[str, Any]:
        """Mark an external volume as managed by DockerMate."""
        volume = self.get_volume(name_or_id)['volume']
        annotations.set_value(self.db, 'volume', volume['name'], 'managed', 'true')
        volume['managed'] = True
        return {'success': True, 'volume': volume,
                'message': f"Volume '{volume['name']}' is now managed by DockerMate"}

    def release_volume(self, name_or_id: str) -> Dict[str, Any]:
        """Stop managing a volume (it stays in Docker and can be adopted again)."""
        name = self.get_volume(name_or_id)['volume']['name']
        annotations.set_value(self.db, 'volume', name, 'managed', 'false')
        return {'success': True, 'message': f"Volume '{name}' is no longer managed by DockerMate"}

    # =========================================================================
    # PRUNE (managed volumes only)
    # =========================================================================

    def prune_unused_volumes(self) -> Dict[str, Any]:
        """
        Remove unused volumes that DockerMate manages. Unused volumes it does not
        manage are left alone and reported as skipped.
        """
        try:
            client = get_docker_client()
            usage_map = self._build_volume_usage_map()
            notes = annotations.all_for(self.db, 'volume')
            sizes = _volume_sizes(client)

            deleted, skipped_external, skipped_compose, space_reclaimed = [], [], [], 0
            for docker_volume in client.volumes.list():
                name = docker_volume.name
                if name in usage_map:
                    continue
                if (docker_volume.attrs.get('Labels') or {}).get(COMPOSE_PROJECT_LABEL):
                    # a stopped or removed project keeps its data here for the next `compose up`
                    skipped_compose.append(name)
                    continue
                if not annotations.is_managed(docker_volume.attrs.get('Labels'), notes.get(name)):
                    skipped_external.append(name)
                    continue
                try:
                    docker_volume.remove()
                except Exception as e:
                    logger.warning(f"Failed to prune volume {name}: {e}")
                    continue
                annotations.forget(self.db, 'volume', name)
                deleted.append(name)
                space_reclaimed += sizes.get(name) or 0

            _df_cache['at'] = 0.0
            message = f"Pruned {len(deleted)} unused volumes"
            if skipped_external:
                message += f" (left {len(skipped_external)} unmanaged unused volume(s) alone)"
            if skipped_compose:
                message += f" (left {len(skipped_compose)} compose project volume(s) alone)"
            logger.info(message)
            return {
                'success': True,
                'volumes_deleted': deleted,
                'count': len(deleted),
                'skipped_external': skipped_external,
                'skipped_compose': skipped_compose,
                'space_reclaimed': space_reclaimed,
                'message': message,
            }
        except Exception as e:
            logger.error(f"Failed to prune volumes: {e}")
            raise DockerConnectionError(f"Failed to prune volumes: {str(e)}")

    # =========================================================================
    # BACKUP / RESTORE
    # =========================================================================

    @staticmethod
    def exports_dir() -> str:
        """The folder backups are written to (inside this container)."""
        return Config.EXPORTS_DIR

    @staticmethod
    def host_exports_dir() -> str:
        """Where the exports folder is on the Docker host (the helper container is started by the daemon)."""
        return host_path(Config.EXPORTS_DIR)

    def list_backups(self) -> Dict[str, Any]:
        """Backup archives found in the exports folder, newest first."""
        directory = self.exports_dir()
        backups = []
        if os.path.isdir(directory):
            for entry in os.scandir(directory):
                if entry.is_file() and _BACKUP_NAME.match(entry.name):
                    stat = entry.stat()
                    backups.append({
                        'file': entry.name,
                        'size_bytes': stat.st_size,
                        'modified': datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                    })
        backups.sort(key=lambda b: b['modified'], reverse=True)
        return {'success': True, 'backups': backups, 'directory': self.host_exports_dir()}

    def _run_helper(self, command: List[str], volume: str, volume_mode: str, backup_mode: str) -> None:
        """Run `alpine <command>` with the volume at /data and the exports folder at /backup."""
        client = get_docker_client()
        try:
            client.containers.run(
                _HELPER_IMAGE, command, remove=True,
                volumes={volume: {'bind': '/data', 'mode': volume_mode},
                         self.host_exports_dir(): {'bind': '/backup', 'mode': backup_mode}},
            )
        except ContainerError as e:
            stderr = (e.stderr or b'').decode('utf-8', 'replace').strip()
            raise DockerConnectionError(f"Backup helper failed: {stderr or e}")
        except APIError as e:
            raise DockerConnectionError(f"Docker error: {e.explanation or e}")

    def backup_volume(self, name_or_id: str) -> Dict[str, Any]:
        """
        Archive a volume to <exports>/<name>-<timestamp>.tar.gz. Safe while the volume is
        in use (it is mounted read-only), but files being written mid-backup may be
        inconsistent: stop the container first for a clean copy of a database.
        """
        name = self.get_volume(name_or_id)['volume']['name']
        os.makedirs(self.exports_dir(), exist_ok=True)
        file = f"{name}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.tar.gz"
        self._run_helper(['tar', 'czf', f'/backup/{file}', '-C', '/data', '.'], name, 'ro', 'rw')

        path = os.path.join(self.exports_dir(), file)
        size = os.path.getsize(path) if os.path.exists(path) else None
        logger.info(f"Backed up volume '{name}' to {file}")
        return {'success': True, 'file': file, 'size_bytes': size, 'directory': self.host_exports_dir(),
                'message': f"Backed up '{name}' to {file}"}

    def restore_volume(self, name_or_id: str, file: str) -> Dict[str, Any]:
        """
        Extract a backup archive into a volume. Files in the archive overwrite files with
        the same name; other files already in the volume stay. Refused while any container
        is using the volume.
        """
        if not file or not _BACKUP_NAME.match(file):
            raise ValidationError("Backup must be a file name ending in .tar.gz (no folders)")
        if not os.path.isfile(os.path.join(self.exports_dir(), file)):
            raise ValidationError(f"Backup file not found: {file}")

        name = self.get_volume(name_or_id)['volume']['name']
        usage = self._build_volume_usage_map().get(name, [])
        if usage:
            names = ', '.join(c['name'].lstrip('/') for c in usage)
            raise VolumeInUseError(f"Volume is in use by: {names}. Stop them before restoring.")

        self._run_helper(['tar', 'xzf', f'/backup/{file}', '-C', '/data'], name, 'rw', 'ro')
        _df_cache['at'] = 0.0
        logger.info(f"Restored volume '{name}' from {file}")
        return {'success': True, 'message': f"Restored '{name}' from {file}"}

    # =========================================================================
    # LOOK INSIDE (read-only)
    # =========================================================================

    def inspect_contents(self, name_or_id: str) -> Dict[str, Any]:
        """
        What is in a volume, without changing it: size, file count, the first two folder levels, a guess at
        what kind of data it is, and containers created at about the same time. Docker does not record which
        container last used a volume, so those are hints. CLI equivalent: docker run --rm -v <vol>:/data:ro alpine ...
        """
        volume = self.get_volume(name_or_id)['volume']
        output = self._read_contents(volume['name'])

        totals = {'FILES': 0, 'SIZEKB': 0, 'ENTRIES': 0}
        entries: List[Dict[str, Any]] = []
        for line in output.splitlines():
            if line.startswith('ENTRY|'):
                parts = line.split('|', 4)
                if len(parts) == 5 and parts[2].isdigit() and parts[3].isdigit():
                    entries.append({'path': parts[4].removeprefix('./'), 'type': 'folder' if parts[1] == 'directory' else 'file',
                                    'size_bytes': int(parts[2]),
                                    'modified': datetime.fromtimestamp(int(parts[3]), timezone.utc).isoformat()})
            else:
                key, _, value = line.partition(' ')
                if key in totals and value.strip().isdigit():
                    totals[key] = int(value)

        neighbours = [f"{c.name.lstrip('/')} ({c.status})" for c in self._created_near(volume.get('created_at'))]
        return {
            'success': True,
            'name': volume['name'],
            'mount_point': volume['mount_point'],
            'host_command': f"sudo ls -la {volume['mount_point']}",
            'file_count': totals['FILES'],
            'size_bytes': totals['SIZEKB'] * 1024,
            'entries': entries,
            'truncated': totals['ENTRIES'] > len(entries),
            'looks_like': _looks_like(entries),
            'created_near': neighbours,
        }

    def _read_contents(self, volume_name: str) -> str:
        client = get_docker_client()
        helper = None
        try:
            helper = client.containers.run(
                _HELPER_IMAGE, ['sh', '-c', cli.VOLUME_CONTENTS_SCRIPT], detach=True, network_mode='none', mem_limit='128m',
                volumes={volume_name: {'bind': '/data', 'mode': 'ro'}})
            try:
                code = helper.wait(timeout=_CONTENTS_TIMEOUT).get('StatusCode', 1)
            except Exception:  # the SDK raises its read timeout here
                helper.kill()
                raise DockerConnectionError(f"Looking inside the volume took longer than {_CONTENTS_TIMEOUT} seconds")
            output = helper.logs(stdout=True, stderr=True)[:_CONTENTS_OUTPUT_CAP].decode('utf-8', 'replace')
        except DockerConnectionError:
            raise
        except ContainerError as e:
            raise DockerConnectionError(f"Helper failed: {(e.stderr or b'').decode('utf-8', 'replace').strip() or e}")
        except APIError as e:
            raise DockerConnectionError(f"Docker error: {e.explanation or e}")
        finally:
            if helper is not None:
                try:
                    helper.remove(force=True)
                except Exception as e:
                    logger.warning(f"Could not remove the volume helper container: {e}")
        if code != 0:
            raise DockerConnectionError(f"Could not read the volume: {output.strip()[-200:] or 'the helper failed'}")
        return output

    @staticmethod
    def _created_near(created_at: Optional[str]) -> list:
        """Containers (running or stopped) created within a minute of the volume."""
        created = _parse_docker_time(created_at)
        if not created:
            return []
        near = []
        for container in get_docker_client().containers.list(all=True):
            when = _parse_docker_time(container.attrs.get('Created'))
            if when and abs((when - created).total_seconds()) <= _NEIGHBOUR_SECONDS:
                near.append(container)
        return near

    # =========================================================================
    # HELPERS
    # =========================================================================

    def _build_volume_usage_map(self) -> Dict[str, List[Dict]]:
        """volume name -> containers mounting it: {id, name, mount_path, read_only}."""
        usage_map: Dict[str, List[Dict]] = {}
        try:
            for container in get_docker_client().containers.list(all=True):
                for mount in container.attrs.get('Mounts', []):
                    if mount.get('Type') != 'volume' or not mount.get('Name'):
                        continue  # bind mounts are not volumes
                    usage_map.setdefault(mount['Name'], []).append({
                        'id': container.id,
                        'name': container.name,
                        'mount_path': mount.get('Destination', ''),
                        'read_only': mount.get('RW', True) is False,
                    })
        except Exception as e:
            logger.warning(f"Failed to build volume usage map: {e}")
        return usage_map

    def _validate_volume_name(self, name: str):
        """Docker volume names: [a-zA-Z0-9][a-zA-Z0-9_.-]*, at most 255 characters."""
        if not name:
            raise ValidationError("Volume name cannot be empty")
        if len(name) > 255:
            raise ValidationError("Volume name cannot exceed 255 characters")
        if not re.match(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]*$', name):
            raise ValidationError(
                "Volume name must start with alphanumeric character and contain only "
                "alphanumeric characters, hyphens, underscores, and dots"
            )
