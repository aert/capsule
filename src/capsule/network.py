"""One Incus network per project, firewalled from everything private (ADR 21).

Machines of a project share a bridge and talk freely. An Incus network ACL guards the edge of that bridge: out to
public addresses and the `network_access` exceptions only, in from this computer only. Incus cannot filter between
VMs on one bridge, hence a bridge per project. And since its reject rules win over allow rules, private addresses are
left out of the allowed ones rather than rejected."""

from __future__ import annotations

import hashlib
import json
import subprocess
from ipaddress import IPv4Interface, IPv4Network, collapse_addresses
from pathlib import Path
from typing import Any

import yaml

from capsule.incus import incus

# Not the public internet: private, shared (also Tailscale), loopback, link-local, multicast and reserved ranges.
PRIVATE = [
    IPv4Network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/3",
    )
]
ROOT_KEY = "user.capsule.root"


def network_name(root: Path) -> str:
    return f"cap-{hashlib.sha256(str(root).encode()).hexdigest()[:10]}"  # an interface name: at most 15 characters


def host_addresses() -> list[IPv4Network]:
    """This computer's own addresses: a public one must not count as "the internet"."""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True, text=True).stdout
        return [
            IPv4Network(a["local"]) for i in json.loads(out or "[]") for a in i.get("addr_info", []) if "local" in a
        ]
    except (OSError, ValueError):
        return []


def public_ranges(also_private: list[IPv4Network] | None = None) -> list[str]:
    """Every IPv4 address except the private ones, as CIDR ranges."""
    ranges = [IPv4Network("0.0.0.0/0")]
    for out in collapse_addresses([*PRIVATE, *(also_private or [])]):
        ranges = [part for r in ranges for part in (r.address_exclude(out) if out.subnet_of(r) else [r])]
    return [str(r) for r in sorted(ranges)]


def acl(gateway: str, access: list[str]) -> dict[str, Any]:
    """The rules for a network. Whatever matches none of them is rejected."""
    egress = [{"action": "allow", "state": "enabled", "destination": ",".join(public_ranges(host_addresses()))}]
    for entry in access:
        address, _, port = entry.partition(":")
        rule = {"action": "allow", "state": "enabled", "destination": gateway if address == "host" else address}
        if port:
            egress += [{**rule, "protocol": p, "destination_port": port} for p in ("tcp", "udp")]
        else:
            egress.append(rule)
    return {
        "description": "capsule: managed, edits are overwritten",
        "egress": egress,
        "ingress": [{"action": "allow", "state": "enabled", "source": gateway}],
        "config": {},
    }


def ours() -> list[dict[str, Any]]:
    """The networks capsule created."""
    found = json.loads(incus("network", "list", "-f", "json", capture=True).stdout or "[]")
    return [n for n in found if ROOT_KEY in (n.get("config") or {})]


def ensure_network(root: Path, access: list[str]) -> str:
    """Create or update the project's network and its rules, and return its name."""
    name = network_name(root)
    if not any(n["name"] == name for n in ours()):
        options = ["ipv4.address=auto", "ipv4.nat=true", "ipv6.address=none", f"{ROOT_KEY}={root}"]
        incus("network", "create", name, *options, capture=True)
    address = incus("network", "get", name, "ipv4.address", capture=True).stdout.strip()
    if incus("network", "acl", "show", name, check=False, capture=True).returncode != 0:
        incus("network", "acl", "create", name, capture=True)
    rules = {"name": name, **acl(str(IPv4Interface(address).ip), access)}
    incus("network", "acl", "edit", name, capture=True, stdin=yaml.safe_dump(rules))
    incus("network", "set", name, f"security.acls={name}", capture=True)
    return name


def remove_unused() -> None:
    """Delete our networks that no VM uses any more."""
    for n in ours():
        if n.get("used_by"):
            continue
        if incus("network", "delete", n["name"], check=False, capture=True).returncode == 0:
            incus("network", "acl", "delete", n["name"], check=False, capture=True)
