"""`capsule snapshot save|restore|list|delete`."""

from __future__ import annotations

import argparse

from capsule.errors import die
from capsule.incus import incus, wait_agent
from capsule.machine import KEY, Machine, stamp, target
from capsule.ui import confirm, warn


def pick(a: argparse.Namespace) -> tuple[Machine, str]:
    """`[machine] name`, as in Vagrant: a single word is the snapshot's name."""
    m = target(a.words[0] if len(a.words) == 2 else None)
    name = a.words[-1]
    if name.startswith("-") or "/" in name or any(ch.isspace() for ch in name):
        die(f"invalid snapshot name '{name}'", "use letters, digits and dashes")
    return m, name


def saved(m: Machine) -> list[str]:
    m.vm  # noqa: B018 (fails when not created)
    return [s["name"] for s in m.info.get("snapshots") or []]


def need(m: Machine, name: str) -> None:
    names = saved(m)
    if name not in names:
        hint = f"available: {', '.join(names)}" if names else "take one with `capsule snapshot save <name>`"
        die(f"{m.vm} has no snapshot '{name}'", hint)


def cmd_save(a: argparse.Namespace) -> None:
    m, name = pick(a)
    if name in saved(m):
        if not a.force:
            die(f"{m.vm} already has a snapshot '{name}'", "pick another name, or replace it with --force")
        incus("snapshot", "delete", m.vm, name)
    incus("snapshot", "create", m.vm, name)
    print(f"{m.vm}: saved '{name}'. Synced folders are not included. Roll back: capsule snapshot restore {name}")


def cmd_restore(a: argparse.Namespace) -> None:
    m, name = pick(a)
    need(m, name)
    if not confirm(f"Roll {m.vm} back to '{name}'? Changes since then are lost.", yes=a.yes, flag="--yes"):
        die("aborted")
    # Incus restores the VM's config with its disk, our keys included: put back where the VM belongs *now*.
    keys = {k: stamp(m.info, k) for k in ("root", "machine")}
    incus("snapshot", "restore", m.vm, name)
    for k, v in keys.items():
        incus("config", *(["set", m.vm, f"{KEY}{k}={v}"] if v else ["unset", m.vm, KEY + k]))
    nic = ((m.info.get("devices") or {}).get("eth0") or {}).get("network")
    m.refresh()
    if ((m.info.get("devices") or {}).get("eth0") or {}).get("network") != nic:
        warn("this snapshot was taken on another network: run `capsule reload` to isolate the VM again")
    if m.state == "running":  # Incus restarts it
        wait_agent(m.vm)
    print(f"{m.vm}: restored '{name}'. If the Capsulefile changed since then: capsule reload")


def cmd_list(a: argparse.Namespace) -> None:
    m = target(a.name)
    print("\n".join(saved(m)) or "No snapshots yet: capsule snapshot save <name>")


def cmd_delete(a: argparse.Namespace) -> None:
    m, name = pick(a)
    need(m, name)
    incus("snapshot", "delete", m.vm, name)
    print(f"{m.vm}: deleted snapshot '{name}'")
