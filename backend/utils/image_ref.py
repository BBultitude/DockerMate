"""Split an image name such as ``registry:5000/team/app:1.2`` into repository and tag."""

from typing import Optional, Tuple


def split_image_ref(ref: str) -> Tuple[str, Optional[str]]:
    """Return ``(repository, tag)``.

    A ':' only starts a tag after the last '/', so ``registry:5000/app`` has no tag
    (it means ``:latest``). A name without a tag gives ``'latest'``. A digest-only name
    (``app@sha256:...``) gives ``None``: it is pinned, there is no tag to follow.
    """
    name, _, digest = ref.partition('@')
    head, _, last = name.rpartition('/')
    if ':' in last:
        short, _, tag = last.partition(':')
        return (f"{head}/{short}" if head else short), tag
    return name, (None if digest else 'latest')
