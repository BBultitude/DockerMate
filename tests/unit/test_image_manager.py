"""
Tests for ImageManager: images are read live from Docker; the tag an image used to
have and the result of the update check are kept as notes keyed by image ID.
A fake Docker client stands in for the daemon.
"""

from unittest.mock import MagicMock, patch

import pytest

from backend.models.annotation import Annotation
from backend.models.database import SessionLocal, init_db
from backend.services import image_manager
from backend.services.image_manager import ImageManager


class FakeImage:
    def __init__(self, image_id, tags=(), digest=None, last_tagged='2026-02-01T00:00:00Z'):
        self.id = f'sha256:{image_id}'
        self.tags = list(tags)
        self.attrs = {
            'RepoDigests': [f"{tags[0].rsplit(':', 1)[0]}@{digest}"] if tags and digest else [],
            'Size': 1000, 'Created': '2026-01-01T00:00:00Z',
            'Config': {'Labels': {'a': 'b'}},
            'Metadata': {'LastTagTime': last_tagged},
        }


@pytest.fixture
def db():
    init_db()
    session = SessionLocal()
    yield session
    session.query(Annotation).delete()
    session.commit()
    session.close()


@pytest.fixture
def docker(db):
    client = MagicMock()
    client.images.list.return_value = []
    client.containers.list.return_value = []
    with patch.object(image_manager, 'get_docker_client', return_value=client):
        yield client


def registry_says(docker, digests):
    """Make the daemon's registry lookup answer from {'repo:tag': digest}; unknown refs fail."""
    def get_registry_data(ref):
        if ref not in digests:
            raise Exception('unauthorized')
        return MagicMock(id=digests[ref])
    docker.images.get_registry_data.side_effect = get_registry_data


def test_describe_gives_the_ui_shape_and_hides_a_never_tagged_pull_time(docker):
    docker.images.list.return_value = [
        FakeImage('aaa', ['nginx:1.27'], 'sha256:d1'),
        FakeImage('bbb', [], last_tagged='0001-01-01T00:00:00Z'),
    ]
    with ImageManager() as m:
        by_id = {i['image_id']: i for i in m.list_images()}

    nginx = by_id['aaa']
    assert (nginx['repository'], nginx['tag'], nginx['full_name']) == ('nginx', '1.27', 'nginx:1.27')
    assert nginx['digest'] == 'sha256:d1' and nginx['pulled_at'] == '2026-02-01T00:00:00Z'
    assert nginx['labels_json'] == '{"a": "b"}' and nginx['update_available'] is False
    assert (by_id['bbb']['tag'], by_id['bbb']['pulled_at']) == ('<none>', None)


def test_a_retagged_image_remembers_what_it_was_called(docker):
    old = FakeImage('old', ['nginx:latest'], 'sha256:d1')
    docker.images.list.return_value = [old]
    with ImageManager() as m:
        m.list_images()  # seen tagged: remembered

        docker.images.list.return_value = [FakeImage('old', []), FakeImage('new', ['nginx:latest'], 'sha256:d2')]
        by_id = {i['image_id']: i for i in m.list_images()}

    assert by_id['old']['tag'] == '<none>' and by_id['old']['previous_name'] == 'nginx:latest'
    assert by_id['new']['previous_name'] is None


def test_a_dangling_image_never_seen_tagged_is_named_by_a_container_using_it(docker):
    docker.images.list.return_value = [FakeImage('ghost', [])]
    container = MagicMock()
    container.image.id = 'sha256:ghost'
    container.attrs = {'Config': {'Image': 'redis:7'}}
    docker.containers.list.return_value = [container]

    with ImageManager() as m:
        assert m.list_images()[0]['previous_name'] == 'redis:7'


def test_a_dangling_image_never_shows_an_update_even_with_a_stale_note(docker):
    old = FakeImage('old', ['nginx:latest'], 'sha256:d1')
    docker.images.list.return_value = [old]
    with ImageManager() as m:
        m.list_images()
        from backend.services import annotations
        annotations.set_many(m.db, 'image', {'old': {'update_available': 'true'}})
        docker.images.list.return_value = [FakeImage('old', [])]  # the tag moved on: it is untagged now
        assert m.list_images()[0]['update_available'] is False


def test_a_dangling_image_with_no_note_and_no_container_still_names_its_repository(docker):
    ghost = FakeImage('ghost', [])
    ghost.attrs['RepoDigests'] = ['dperson/samba@sha256:abc']
    docker.images.list.return_value = [ghost]
    docker.containers.list.return_value = []

    with ImageManager() as m:
        assert m.list_images()[0]['previous_name'] == 'dperson/samba'


def test_update_check_flags_changed_digests_and_keeps_status_when_the_registry_is_unreachable(docker):
    docker.images.list.return_value = [
        FakeImage('aaa', ['nginx:latest'], 'sha256:old'),
        FakeImage('bbb', ['redis:7'], 'sha256:same'),
        FakeImage('ccc', ['private/app:1'], 'sha256:p1'),
        FakeImage('ddd', []),
    ]
    registry_says(docker, {'nginx:latest': 'sha256:new', 'redis:7': 'sha256:same'})
    with ImageManager() as m:
        updates = m.check_for_updates()
        by_id = {i['image_id']: i for i in m.list_images()}

    assert [u['full_name'] for u in updates] == ['nginx:latest']
    assert by_id['aaa']['update_available'] is True
    assert by_id['bbb']['update_available'] is False
    assert by_id['ccc']['update_available'] is False and by_id['ccc']['last_checked']  # tried, no answer
    assert by_id['ddd']['last_checked'] is None  # dangling images are not checked


def test_a_later_check_clears_the_flag_once_the_image_is_up_to_date(docker):
    docker.images.list.return_value = [FakeImage('aaa', ['nginx:latest'], 'sha256:old')]
    with ImageManager() as m:
        registry_says(docker, {'nginx:latest': 'sha256:new'})
        assert len(m.check_for_updates()) == 1

        docker.images.list.return_value = [FakeImage('aaa', ['nginx:latest'], 'sha256:new')]
        assert m.check_for_updates() == []


def test_images_with_updates_reads_stored_results_without_calling_a_registry(docker):
    docker.images.list.return_value = [FakeImage('aaa', ['nginx:latest'], 'sha256:old')]
    registry_says(docker, {'nginx:latest': 'sha256:new'})
    with ImageManager() as m:
        m.check_for_updates()
        docker.images.get_registry_data.reset_mock()
        flagged = m.images_with_updates()

    assert [i['full_name'] for i in flagged] == ['nginx:latest']
    docker.images.get_registry_data.assert_not_called()


def test_notes_for_removed_images_are_dropped(docker, db):
    docker.images.list.return_value = [FakeImage('aaa', ['nginx:latest']), FakeImage('bbb', ['redis:7'])]
    with ImageManager() as m:
        m.list_images()
        assert {a.name for a in db.query(Annotation).filter_by(kind='image')} == {'aaa', 'bbb'}

        docker.images.list.return_value = [FakeImage('aaa', ['nginx:latest'])]
        m.list_images()

    db.expire_all()
    assert {a.name for a in db.query(Annotation).filter_by(kind='image')} == {'aaa'}


def test_scheduler_runs_the_first_check_after_the_initial_delay_then_repeats():
    import threading
    from backend.services.scheduler import _RepeatingTimer

    calls = threading.Event()
    count = []

    def job():
        count.append(1)
        if len(count) >= 2:
            calls.set()

    timer = _RepeatingTimer(interval=0.05, func=job, initial_delay=0.01)
    timer.start()
    assert calls.wait(2), "the job should run at the initial delay and again every interval"
    timer.stop()
