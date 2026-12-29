"""Commands that only show things: status, global-status, validate and config."""

from __future__ import annotations

import argparse

import yaml

from capsule.config import resolve
from capsule.defaults import CAPSULEFILE
from capsule.errors import die
from capsule.incus import vm_ip
from capsule.machine import STATES, managed, stamp, targets
from capsule.project import find_project
from capsule.ui import TTY


def table(rows: list[tuple[str, ...]]) -> None:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(cell.ljust(w) for cell, w in zip(r, widths)).rstrip())


def cmd_status(a: argparse.Namespace) -> None:
    found = targets(a.names)
    table(
        [("MACHINE", "STATE", "VM", "IP")]
        + [(m.name, m.state, m.info["name"] if m.info else "-", vm_ip(m.info or {}) or "-") for m in found]
    )
    project = found[0].project
    if project and not a.names:
        for i in managed():  # left behind when a machine is renamed or removed
            if stamp(i, "root") == str(project.root) and stamp(i, "machine") not in project.machines:
                print(f"\n{i['name']} is no longer in the {CAPSULEFILE}: capsule destroy {i['name']}")
    if TTY and all(not m.info for m in found):
        print("\nCreate it with `capsule up`.")


def cmd_global_status(_: argparse.Namespace) -> None:
    rows = []
    for i in managed():
        cfg, snaps = i.get("config") or {}, i.get("snapshots") or []
        rows.append(
            (
                i["name"],
                STATES.get(i["status"], i["status"].lower()),
                vm_ip(i) or "-",
                cfg.get("limits.cpu", "-"),
                cfg.get("limits.memory", "-"),
                snaps[-1]["name"] if snaps else "-",
                stamp(i, "root") or "-",
            )
        )
    if not rows:
        print("No VMs yet. In a project folder: capsule init, then capsule up")
        return
    table([("VM", "STATE", "IP", "CPU", "RAM", "LAST SNAPSHOT", "PROJECT"), *rows])
    if TTY:
        print("\nThese names work from any folder, for example: capsule ssh " + rows[0][0])


def cmd_validate(_: argparse.Namespace) -> None:
    project = find_project()
    if not project:
        die(f"no {CAPSULEFILE} in this folder or above it", "create one with `capsule init`")
    for name in project.machines:
        project.settings(name)
    print(f"{CAPSULEFILE} validated successfully.")


def cmd_config(a: argparse.Namespace) -> None:
    """Effective settings (built-in, personal config, Capsulefile), without creating anything."""
    project = find_project()
    if not project:
        if a.name:
            die(f"no {CAPSULEFILE} in this folder or above it", "create one with `capsule init`")
        settings = {"your defaults (no Capsulefile here)": resolve()}
    else:
        if a.name and a.name not in project.machines:
            die(f"no machine named '{a.name}'", f"one of: {', '.join(project.machines)}")
        settings = {n: project.settings(n) for n in ([a.name] if a.name else project.machines)}
    for name, c in settings.items():
        for k in ("synced_folders", "forwarded_ports"):
            c[k] = [{x: v for x, v in item.items() if x not in ("personal", "optional")} for item in c[k]]
        print(f"# {name}")
        print(yaml.safe_dump({k: v for k, v in c.items() if k != "home"}, sort_keys=False), end="")
