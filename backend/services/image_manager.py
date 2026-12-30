"""
DockerMate - Image Manager Service
==================================

Docker images, read live from the Docker daemon. Docker is the source of truth
for what exists; the database only holds our own notes about images, keyed by
image ID (annotations table, kind 'image'):

* ``last_name``        the repo:tag the image had last time we saw it tagged. When a pull
                       moves the tag to a newer image, the old one becomes <none> and
                       this is how the UI can say "was nginx:latest".
* ``update_available`` / ``remote_digest`` / ``last_checked``
                       written by check_for_updates() (the scheduler runs it every 6h).

Usage:
    with ImageManager() as manager:
        manager.list_images()
        manager.pull_image('nginx', 'latest')
        manager.check_for_updates()
"""

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from docker.errors import APIError, NotFound
from sqlalchemy.orm import Session

from backend.models.database import SessionLocal
from backend.services import annotations
from backend.utils.docker_client import docker_operation, get_docker_client
from backend.utils.image_ref import split_image_ref
from backend.utils.exceptions import (
    ContainerOperationError,
    ImageNotFoundError,
    ValidationError,
)

logger = logging.getLogger(__name__)

_SHA256_PREFIX = 'sha256:'
_NONE_TAG = '<none>'
_NEVER_TAGGED = '0001-01-01'  # Docker's LastTagTime for an image that was never tagged


class ImageManager:
    """Docker image management (live from Docker, plus our notes)."""

    def __init__(self, db: Optional[Session] = None):
        self.db = db or SessionLocal()
        self._owns_session = db is None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._owns_session and self.db:
            self.db.close()

    # =========================================================================
    # DESCRIBING IMAGES
    # =========================================================================

    @staticmethod
    def _extract_image_metadata(docker_image) -> dict:
        """repository, tag, digest, size, created, pulled and labels of a Docker image object."""
        attrs = docker_image.attrs
        image_id = docker_image.id.removeprefix(_SHA256_PREFIX)

        if docker_image.tags:
            full_name = docker_image.tags[0]
            repository, tag = full_name.rsplit(':', 1) if ':' in full_name else (full_name, 'latest')
        else:
            repository, tag = _NONE_TAG, _NONE_TAG

        repo_digests = attrs.get('RepoDigests') or []
        digest = repo_digests[0].split('@')[-1] if repo_digests and '@' in repo_digests[0] else None

        last_tagged = (attrs.get('Metadata') or {}).get('LastTagTime') or ''
        return {
            'image_id': image_id,
            'repository': repository,
            'tag': tag,
            'digest': digest,
            'size_bytes': attrs.get('Size', 0),
            'labels_json': json.dumps(attrs.get('Config', {}).get('Labels') or {}),
            'created_at': attrs.get('Created') or None,
            'pulled_at': None if not last_tagged or last_tagged.startswith(_NEVER_TAGGED) else last_tagged,
        }

    @staticmethod
    def _repository_from_digests(docker_image) -> Optional[str]:
        """Docker keeps `repo@sha256:...` on an untagged image it pulled, so the repository survives."""
        for ref in docker_image.attrs.get('RepoDigests') or []:
            if '@' in ref:
                return ref.split('@')[0]
        return None

    def _describe(self, docker_image, notes: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
        """One image in the API/UI shape, with our notes merged in."""
        meta = self._extract_image_metadata(docker_image)
        note = notes.get(meta['image_id'], {})
        is_dangling = meta['tag'] == _NONE_TAG
        previous_name = None
        if is_dangling:
            previous_name = note.get('last_name') or self._repository_from_digests(docker_image)
        return {
            'id': meta['image_id'],
            **meta,
            'full_name': f"{meta['repository']}:{meta['tag']}",
            'previous_name': previous_name,
            'last_checked': note.get('last_checked'),
            'update_available': note.get('update_available') == 'true' and not is_dangling,  # stale note on an untagged image
        }

    def _remember_tags(self, images: List[Any], notes: Dict[str, Dict[str, str]]) -> None:
        """
        Keep the `last_name` note (repo:tag) current, so an image that later becomes <none>
        still knows what it used to be called, and drop notes for images that are gone.
        """
        changes: Dict[str, Dict[str, Optional[str]]] = {}
        dangling_without_note = []
        for img in images:
            meta = self._extract_image_metadata(img)
            note = notes.get(meta['image_id'], {})
            if meta['tag'] != _NONE_TAG:
                full_name = f"{meta['repository']}:{meta['tag']}"
                if note.get('last_name') != full_name:
                    changes[meta['image_id']] = {'last_name': full_name}
            elif not note.get('last_name'):
                dangling_without_note.append(meta['image_id'])

        # A dangling image we never saw tagged: a container that still uses it remembers the name
        if dangling_without_note:
            for image_id, name in self._names_from_containers(set(dangling_without_note)).items():
                changes[image_id] = {'last_name': name}
                notes.setdefault(image_id, {})['last_name'] = name

        for image_id, values in changes.items():
            notes.setdefault(image_id, {}).update(values)
        annotations.set_many(self.db, 'image', changes)
        annotations.forget_missing(self.db, 'image', {self._extract_image_metadata(i)['image_id'] for i in images})

    @staticmethod
    def _names_from_containers(image_ids: set) -> Dict[str, str]:
        """image_id -> repo:tag, from the image name written in the config of containers using it."""
        found: Dict[str, str] = {}
        try:
            for container in get_docker_client().containers.list(all=True):
                image_id = container.image.id.removeprefix(_SHA256_PREFIX)
                name = container.attrs.get('Config', {}).get('Image', '')
                if image_id in image_ids and image_id not in found and ':' in name:
                    repository, tag = split_image_ref(name)
                    if repository and tag and not tag.startswith(_SHA256_PREFIX) and len(tag) < 64:
                        found[image_id] = f"{repository}:{tag}"
        except Exception as e:
            logger.warning(f"Could not infer previous tags from containers: {e}")
        return found

    # =========================================================================
    # READ
    # =========================================================================

    def list_images(self, include_usage: bool = False) -> List[Dict[str, Any]]:
        """All images on the host. CLI equivalent: docker images"""
        client = get_docker_client()
        docker_images = client.images.list()
        notes = annotations.all_for(self.db, 'image')
        self._remember_tags(docker_images, notes)

        used_by: Dict[str, int] = {}
        if include_usage:
            for c in client.containers.list(all=True):
                image_id = c.image.id.removeprefix(_SHA256_PREFIX)
                used_by[image_id] = used_by.get(image_id, 0) + 1

        result = []
        for docker_image in docker_images:
            data = self._describe(docker_image, notes)
            data['containers_using'] = used_by.get(data['image_id'], 0)
            data['in_use'] = data['containers_using'] > 0
            result.append(data)
        return result

    def get_image(self, name_or_id: str) -> Dict[str, Any]:
        """One image by name (repository:tag) or ID. CLI equivalent: docker inspect <image>"""
        try:
            docker_image = get_docker_client().images.get(name_or_id)
        except NotFound:
            raise ImageNotFoundError(f"Image '{name_or_id}' not found")
        return self._describe(docker_image, annotations.all_for(self.db, 'image'))

    # =========================================================================
    # PULL / REMOVE / TAG
    # =========================================================================

    @docker_operation
    def pull_image(self, repository: str, tag: str = 'latest', platform: Optional[str] = None) -> Dict[str, Any]:
        """Pull an image from a registry. CLI equivalent: docker pull <repository>:<tag>"""
        if not repository or not repository.strip():
            raise ValidationError("Repository name cannot be empty")
        if not tag or not tag.strip():
            raise ValidationError("Tag cannot be empty")

        logger.info(f"Pulling image: {repository}:{tag}")
        try:
            docker_image = get_docker_client().images.pull(repository, tag=tag, platform=platform)
        except APIError as e:
            raise ContainerOperationError(f"Failed to pull image {repository}:{tag}: {e.explanation}")
        return self._describe(docker_image, annotations.all_for(self.db, 'image'))

    @docker_operation
    def remove_image(self, name_or_id: str, force: bool = False, noprune: bool = False) -> Dict[str, str]:
        """Remove an image. CLI equivalent: docker rmi [-f] <image>"""
        logger.info(f"Removing image: {name_or_id} (force={force})")
        try:
            get_docker_client().images.remove(name_or_id, force=force, noprune=noprune)
        except NotFound:
            logger.warning(f"Image {name_or_id} not found in Docker (already removed)")
        except APIError as e:
            raise ContainerOperationError(f"Failed to remove image {name_or_id}: {e.explanation}")
        # Notes about the removed image are dropped the next time images are listed
        return {'status': 'removed', 'message': f"Image '{name_or_id}' successfully removed"}

    @docker_operation
    def tag_image(self, name_or_id: str, repository: str, tag: str = 'latest') -> Dict[str, Any]:
        """Give an image another name. CLI equivalent: docker tag <source> <repository>:<tag>"""
        logger.info(f"Tagging image: {name_or_id} as {repository}:{tag}")
        client = get_docker_client()
        try:
            if not client.images.get(name_or_id).tag(repository, tag=tag):
                raise ContainerOperationError(f"Failed to tag image {name_or_id}")
            tagged = client.images.get(f"{repository}:{tag}")
        except NotFound:
            raise ImageNotFoundError(f"Image '{name_or_id}' not found")
        except APIError as e:
            raise ContainerOperationError(f"Failed to tag image: {e.explanation}")
        return self._describe(tagged, annotations.all_for(self.db, 'image'))

    # =========================================================================
    # UPDATE DETECTION
    # =========================================================================

    def check_for_updates(self) -> List[Dict[str, Any]]:
        """
        Compare every tagged local image with its registry and remember the result.

        The daemon looks up the remote digest (works for any registry the daemon can
        reach). Images it cannot check (private, offline, no local digest) keep their
        previous status. The result is stored as notes, so the images page, the health
        page and "update all" read it without calling any registry.

        Returns the images that have an update available.
        """
        logger.info("Checking for image updates")
        client = get_docker_client()
        docker_images = client.images.list()
        notes = annotations.all_for(self.db, 'image')
        now = datetime.now(timezone.utc).isoformat()

        changes: Dict[str, Dict[str, Optional[str]]] = {}
        for docker_image in docker_images:
            meta = self._extract_image_metadata(docker_image)
            if meta['tag'] == _NONE_TAG:
                continue
            values: Dict[str, Optional[str]] = {'last_checked': now}
            try:
                remote = client.images.get_registry_data(f"{meta['repository']}:{meta['tag']}").id
            except Exception as e:
                logger.debug(f"Update check skipped for {meta['repository']}:{meta['tag']}: {e}")
            else:
                values['remote_digest'] = remote
                if meta['digest']:
                    values['update_available'] = 'true' if meta['digest'] != remote else 'false'
            changes[meta['image_id']] = values
            notes.setdefault(meta['image_id'], {}).update({k: v for k, v in values.items() if v is not None})

        annotations.set_many(self.db, 'image', changes)

        updates = [self._describe(i, notes) for i in docker_images]
        updates = [u for u in updates if u['update_available']]
        logger.info(f"Update check complete. {len(updates)} image(s) have updates")
        return updates

    def images_with_updates(self) -> List[Dict[str, Any]]:
        """Images the last update check flagged (no registry calls)."""
        return [i for i in self.list_images() if i['update_available']]
