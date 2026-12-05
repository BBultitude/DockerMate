"""
Where a path inside DockerMate's own container is on the Docker host.

Anything DockerMate asks the Docker daemon to bind-mount (backup helper containers,
the relative paths inside a compose file) is resolved by the daemon on the HOST, so
it needs the host path, not the path as seen from inside DockerMate's container.
"""

import os

from backend.utils.docker_client import get_docker_client


def host_path(path: str) -> str:
    """The host path behind *path*, using this container's own mounts.

    Not running in a container (development): the path already is a host path.
    """
    try:
        own = get_docker_client().containers.get(os.environ.get('HOSTNAME', ''))
        for mount in own.attrs.get('Mounts', []):
            dest, source = mount.get('Destination'), mount.get('Source')
            if dest and source and (path == dest or path.startswith(dest.rstrip('/') + '/')):
                return source + path[len(dest):]
    except Exception:
        pass
    return path
