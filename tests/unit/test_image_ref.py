import pytest

from backend.utils.image_ref import split_image_ref


@pytest.mark.parametrize('ref, expected', [
    ('nginx', ('nginx', 'latest')),
    ('nginx:1.25', ('nginx', '1.25')),
    ('ghcr.io/team/app:2', ('ghcr.io/team/app', '2')),
    ('registry:5000/app', ('registry:5000/app', 'latest')),
    ('registry:5000/app:3', ('registry:5000/app', '3')),
    ('app@sha256:abc', ('app', None)),
    ('app:1@sha256:abc', ('app', '1')),
])
def test_split_image_ref(ref, expected):
    assert split_image_ref(ref) == expected
