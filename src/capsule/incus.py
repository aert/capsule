"""Thin wrapper around the `incus` command line client and helpers to query VMs."""

from __future__ import annotations

import json
import shlex
import subprocess
import time
from typing import Any

import yaml

from capsule.errors import die


def incus(
    *args: object, check: bool = True, capture: bool = False, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    r = subprocess.run(["incus", *map(str, args)], text=True, capture_output=capture, input=stdin)
    if check and r.returncode != 0:
        die(f"'incus {args[0]}' failed" + (f": {r.stderr.strip()}" if capture else ""))
    return r


def instances() -> list[dict[str, Any]]:
    return json.loads(incus("list", "-f", "json", capture=True).stdout or "[]")


def runs_vms() -> bool:
    """Whether the Incus server found QEMU when it started; without it, it only runs containers."""
    info = yaml.safe_load(incus("info", capture=True).stdout) or {}
    return "qemu" in str((info.get("environment") or {}).get("driver", ""))


def vm_ip(i: dict[str, Any]) -> str | None:
    """The VM's address on the Incus bridge, not that of a Docker bridge or Tailscale inside it."""
    nets = (i.get("state") or {}).get("network") or {}
    mac = (i.get("config") or {}).get("volatile.eth0.hwaddr")
    nics = [v for v in nets.values() if mac and v.get("hwaddr") == mac] or [
        v for n, v in nets.items() if not n.startswith(("lo", "docker", "br-", "veth", "tailscale"))
    ]
    return next(
        (
            x["address"]
            for v in nics
            for x in v.get("addresses") or []
            if x["family"] == "inet" and x["scope"] == "global"
        ),
        None,
    )


def wait_agent(vm: str) -> None:
    for _ in range(90):
        if incus("exec", vm, "--", "true", check=False, capture=True).returncode == 0:
            return
        time.sleep(2)
    die(f"{vm} did not become ready in time", f"check: incus info {vm}")


def shut_down(vm: str) -> None:
    """Ask the VM to shut down, repeating the request until it has.

    The request is a press of the power button. Early in the boot nothing in the VM listens to it yet, so it is lost,
    and Incus itself would wait for ever. Pressing again during a slow shutdown does no harm."""
    for seconds in (5, 10, 15, 30, 60, 60):
        r = incus("stop", vm, "--timeout", seconds, check=False, capture=True)
        # It can also stop between two requests, which makes the next one fail.
        if r.returncode == 0 or any(i["name"] == vm and i["status"] == "Stopped" for i in instances()):
            return
    die(
        f"{vm} did not shut down within 3 minutes"
        + (f": {r.stderr.strip().splitlines()[0]}" if r.stderr.strip() else ""),
        f"try again, or cut its power: capsule halt --force {vm}",
    )


def as_user(vm: str, user: str, cmd: str) -> subprocess.CompletedProcess[str]:
    """Run a command line in a login shell of the VM user (so with its groups, docker included)."""
    return incus("exec", vm, "--", "su", "-l", user, "-c", cmd, check=False)


def in_folder(path: str, cmd: str) -> str:
    return f"cd {shlex.quote(path)} && {cmd}"
