"""Commands that create, start, stop, provision and delete machines."""

from __future__ import annotations

import argparse
from pathlib import Path

from capsule.defaults import CAPSULEFILE
from capsule.errors import die
from capsule.machine import target, targets
from capsule.scaffold import capsulefile
from capsule.ui import confirm, warn


def cmd_init(a: argparse.Namespace) -> None:
    path = Path.cwd() / CAPSULEFILE
    if path.exists() and not a.force:
        die(f"{path} already exists", "edit it, or replace it with `capsule init --force`")
    path.write_text(capsulefile(a.box, a.minimal))
    print(
        f"A {CAPSULEFILE} has been placed in this folder. You are now ready to `capsule up` your first VM!\n"
        f"Read its comments to change the size, the synced folders or the tools."
    )
    if path.parent == Path.home() or path.parent in Path.home().parents:
        warn(f"this is your home folder: '.:/capsule' would share all of it with the VM. Edit {CAPSULEFILE} first")


def cmd_up(a: argparse.Namespace) -> None:
    for m in targets(a.names):
        m.up(reprovision=a.provision, yes=a.yes)


def cmd_halt(a: argparse.Namespace) -> None:
    for m in created(a.names):
        m.halt(force=a.force)


def cmd_reload(a: argparse.Namespace) -> None:
    for m in created(a.names):
        m.reload(reprovision=a.provision, yes=a.yes)


def cmd_provision(a: argparse.Namespace) -> None:
    for m in created(a.names):
        if m.state != "running":
            die(f"{m.vm} is {m.state}", "start it with `capsule up`")
        m.provision()


def cmd_suspend(a: argparse.Namespace) -> None:
    for m in created(a.names):
        m.suspend()


def cmd_resume(a: argparse.Namespace) -> None:
    for m in created(a.names):
        m.resume()


def cmd_destroy(a: argparse.Namespace) -> None:
    for m in created(a.names):
        snaps = len(m.info.get("snapshots") or [])
        lost = f" and its {snaps} snapshot(s)" if snaps else ""
        if not confirm(
            f"Destroy {m.vm}{lost}? Synced folders on this computer are not touched.", yes=a.force, flag="--force"
        ):
            print(f"{m.vm}: kept")
            continue
        name = m.vm
        m.destroy()
        print(f"{name}: destroyed. If it was on Tailscale, remove its node in the admin console")


def cmd_rebuild(a: argparse.Namespace) -> None:
    m = target(a.name)
    question = f"Rebuild {m.vm}? It gets a fresh disk; the old VM is kept, stopped, as {m.vm}-prev."
    if not confirm(question, yes=a.yes, flag="--yes"):
        die("aborted")
    m.rebuild(yes=a.yes)


def created(names: list[str]) -> list:
    """The targets that exist. Fails if none does, so a command never silently does nothing."""
    found = targets(names)
    out = [m for m in found if m.info]
    for m in found:
        if not m.info and (names or not out):
            m.vm  # noqa: B018 (raises "not created yet")
    return out
