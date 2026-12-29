"""Isolation: the address arithmetic, and which network each VM ends up on."""

from ipaddress import IPv4Address, IPv4Network

import pytest
import yaml

from capsule.config import resolve
from capsule.errors import CapsuleError
from capsule.network import acl, network_name, public_ranges


def allowed(address: str, ranges) -> bool:
    return any(IPv4Address(address) in IPv4Network(r) for r in ranges)


@pytest.mark.parametrize(
    "ip", ["1.1.1.1", "8.8.8.8", "151.101.2.132", "172.15.0.1", "172.32.0.1", "11.0.0.1", "223.1.1.1"]
)
def test_the_internet_is_allowed(ip):
    assert allowed(ip, public_ranges())


@pytest.mark.parametrize(
    "ip",
    [
        "10.77.0.1",
        "192.168.1.1",
        "172.17.0.1",
        "172.31.9.9",
        "100.100.1.1",
        "127.0.0.1",
        "169.254.169.254",
        "255.255.255.255",
    ],
)
def test_private_addresses_are_not(ip):
    assert not allowed(ip, public_ranges())


def test_the_hosts_own_public_address_is_not():
    ranges = public_ranges([IPv4Network("203.0.113.7")])
    assert not allowed("203.0.113.7", ranges)
    assert allowed("203.0.113.8", ranges)


def test_exceptions_become_rules():
    rules = acl("10.9.8.1", ["192.168.1.0/24", "host:5432"])
    assert [(r["destination"], r.get("protocol"), r.get("destination_port")) for r in rules["egress"][1:]] == [
        ("192.168.1.0/24", None, None),
        ("10.9.8.1", "tcp", "5432"),
        ("10.9.8.1", "udp", "5432"),
    ]
    assert [r["source"] for r in rules["ingress"]] == ["10.9.8.1"]


def test_exceptions_are_validated_and_personal(cfg, project, capsule):
    cfg("network_access: [192.168.1.20, 192.168.1.0/24:443, host:22]\n")
    assert resolve()["network_access"] == ["192.168.1.20/32", "192.168.1.0/24:443", "host:22"]
    for bad in ("nas.local", "192.168.1.5/24", "host:", "host:99999", "192.168.1.1:80:90"):
        cfg(f"network_access: ['{bad}']\n")
        with pytest.raises(CapsuleError, match="network_access"):
            resolve()
    cfg("")
    project("network_access: [host:22]\n")
    with pytest.raises(CapsuleError, match="personal setting"):
        capsule("up")


def test_a_project_shares_one_network_and_cleans_it_up(project, capsule, fake_incus):
    root = project("machines: {web: {}, db: {}}\n")
    capsule("up")
    name = network_name(root)
    assert len(name) <= 15
    assert fake_incus.network_of("acme-web") == fake_incus.network_of("acme-db") == name
    assert fake_incus.networks[name]["security.acls"] == name
    capsule("destroy", "-f", "web")
    assert name in fake_incus.networks
    capsule("destroy", "-f", "db")
    assert fake_incus.networks == {}
    assert not list(fake_incus.dir.glob("acl-*"))


def test_projects_do_not_share_a_network(project, capsule, fake_incus, tmp_path, monkeypatch):
    project("size: small\n")
    capsule("up")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "Capsulefile").write_text("")
    monkeypatch.chdir(tmp_path / "other")
    capsule("up")
    assert fake_incus.network_of("acme") != fake_incus.network_of("other")


def test_reload_moves_an_older_vm_and_updates_the_rules(project, capsule, fake_incus, cfg):
    root = project("size: small\n")
    capsule("up")
    devices = {k: v for k, v in fake_incus.vms["acme"]["devices"].items() if k != "eth0"}
    fake_incus.edit("acme", devices=devices)
    cfg("tailscale: null\nnetwork_access: [192.168.1.20]\n")
    capsule("reload")
    assert fake_incus.network_of("acme") == network_name(root)
    rules = yaml.safe_load((fake_incus.dir / f"acl-{network_name(root)}").read_text())
    assert rules["egress"][-1]["destination"] == "192.168.1.20/32"
