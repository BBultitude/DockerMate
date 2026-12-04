"""
Tests for NetworkManager: networks are read live from Docker; our own notes
(managed/adopted flag, purpose) live in annotations and IP reservations in
ip_reservations. A fake Docker client stands in for the daemon.
"""

from unittest.mock import MagicMock, patch

import pytest

from backend.models.annotation import Annotation
from backend.models.database import SessionLocal, init_db
from backend.models.ip_reservation import IPReservation
from backend.services.network_manager import NetworkManager

SUBNET, GATEWAY = '172.20.0.0/24', '172.20.0.1'


class FakeNetwork:
    def __init__(self, name='apps', containers=None, labels=None, subnet=SUBNET):
        self.name = name
        self.id = f'id-{name}'
        self.attrs = {
            'Driver': 'bridge',
            'Labels': labels or {},
            'IPAM': {'Config': [{'Subnet': subnet, 'Gateway': GATEWAY}]},
            'Containers': {f'c-{n}': {'Name': n, 'IPv4Address': f'{ip}/24'}
                           for n, ip in (containers or {}).items()},
        }
        self.connect = MagicMock()
        self.disconnect = MagicMock()
        self.remove = MagicMock()

    def reload(self):
        pass


@pytest.fixture
def db():
    init_db()
    session = SessionLocal()
    yield session
    session.query(Annotation).delete()
    session.query(IPReservation).delete()
    session.commit()
    session.close()


@pytest.fixture
def docker(db):
    """A fake Docker client patched into the network manager."""
    client = MagicMock()
    client.networks.list.return_value = []
    client.containers.list.return_value = []
    with patch('backend.services.network_manager.get_docker_client', return_value=client):
        yield client


def manager_with(docker, net):
    docker.networks.get.return_value = net
    docker.networks.list.return_value = [net]
    return NetworkManager()


def reserve(manager, net, name, start, end):
    result = manager.reserve_ip_range(net.id, name, start, end)
    assert result['success'], result


def test_next_free_ip_skips_assigned_and_reserved_unless_a_range_is_asked_for(docker):
    net = FakeNetwork(containers={'web': '172.20.0.2'})
    manager = manager_with(docker, net)
    reserve(manager, net, 'web-services', '172.20.0.10', '172.20.0.12')

    assert manager.next_free_ip(net.id) == {'success': True, 'ip': '172.20.0.3'}  # .1 gateway, .2 used
    assert manager.next_free_ip(net.id, 'web-services') == {'success': True, 'ip': '172.20.0.10'}
    assert 'No reservation named' in manager.next_free_ip(net.id, 'nope')['error']

    # Once the whole block is taken the range is full, but the open pool still has addresses
    net.attrs['Containers'] = {f'c{i}': {'Name': f'w{i}', 'IPv4Address': f'172.20.0.{i}/24'} for i in (10, 11, 12)}
    assert 'No free IPs' in manager.next_free_ip(net.id, 'web-services')['error']
    assert manager.next_free_ip(net.id)['ip'] == '172.20.0.2'


@pytest.mark.parametrize('ip, expected', [
    ('172.20.0.1', 'gateway'),
    ('172.20.0.255', 'not a usable address'),
    ('10.0.0.5', 'not a usable address'),
    ('172.20.0.2', "already used by 'web'"),
    ('not-an-ip', 'not a valid IP'),
    ('172.20.0.5', None),
    ('172.20.0.10', None),   # inside a reservation: allowed, that is what reserving is for
])
def test_check_ip(docker, ip, expected):
    net = FakeNetwork(containers={'web': '172.20.0.2'})
    manager = manager_with(docker, net)
    reserve(manager, net, 'web-services', '172.20.0.10', '172.20.0.12')

    problem = manager.check_ip(net.id, ip)

    if expected is None:
        assert problem is None
    else:
        assert expected in problem


def test_connect_with_fixed_ip_refuses_a_taken_ip_and_passes_a_free_one(docker):
    net = FakeNetwork(containers={'web': '172.20.0.2'})
    manager = manager_with(docker, net)
    docker.containers.get.return_value = MagicMock(name='c')
    docker.containers.get.return_value.name = '/api'

    refused = manager.connect_container(net.id, 'api', ip='172.20.0.2')
    assert not refused['success'] and 'already used' in refused['error']
    net.connect.assert_not_called()

    ok = manager.connect_container(net.id, 'api', ip='172.20.0.20')
    assert ok['success'] and ok['ip'] == '172.20.0.20'
    net.connect.assert_called_once_with(docker.containers.get.return_value, ipv4_address='172.20.0.20')


def test_reservations_reject_overlaps_and_addresses_outside_the_subnet(docker):
    net = FakeNetwork()
    manager = manager_with(docker, net)
    reserve(manager, net, 'a', '172.20.0.10', '172.20.0.19')

    overlap = manager.reserve_ip_range(net.id, 'b', '172.20.0.15', '172.20.0.25')
    outside = manager.reserve_ip_range(net.id, 'c', '172.20.1.5', '172.20.1.9')

    assert 'already reserved' in overlap['error']
    assert 'outside the usable range' in outside['error']


def test_managed_comes_from_the_label_or_an_adopt_note(docker, db):
    created = FakeNetwork('made-by-us', labels={'com.dockermate.managed': 'true'})
    external = FakeNetwork('someone-elses')
    docker.networks.list.return_value = [created, external]
    docker.networks.get.side_effect = lambda ref: {n.id: n for n in (created, external)}.get(ref, external)
    manager = NetworkManager()

    managed = {n['name']: n['managed'] for n in manager.list_networks()}
    assert managed == {'made-by-us': True, 'someone-elses': False}

    assert manager.adopt_network(external.id)['success']
    assert {n['name']: n['managed'] for n in manager.list_networks()}['someone-elses'] is True
    assert 'already managed' in manager.adopt_network(external.id)['error']

    assert manager.release_network(created.id)['success']  # a note overrides the label
    assert {n['name']: n['managed'] for n in manager.list_networks()}['made-by-us'] is False


def test_deleting_a_network_removes_its_notes_and_reservations(docker, db):
    net = FakeNetwork()
    manager = manager_with(docker, net)
    reserve(manager, net, 'a', '172.20.0.10', '172.20.0.12')
    manager.adopt_network(net.id)
    assert db.query(IPReservation).count() == 3 and db.query(Annotation).count() == 1

    assert manager.delete_network(net.id) == {'success': True, 'name': 'apps'}

    db.expire_all()
    assert db.query(IPReservation).count() == 0 and db.query(Annotation).count() == 0
    net.remove.assert_called_once()


def test_refuses_to_delete_a_network_with_containers_attached(docker):
    net = FakeNetwork(containers={'web': '172.20.0.2'})
    manager = manager_with(docker, net)

    result = manager.delete_network(net.id)

    assert not result['success'] and 'container(s) attached' in result['error']
    net.remove.assert_not_called()
