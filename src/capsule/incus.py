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


def as_user(vm: str, user: str, cmd: str) -> subprocess.CompletedProcess[str]:
    """Run a command line in a login shell of the VM user (so with its groups, docker included)."""
    return incus("exec", vm, "--", "su", "-l", user, "-c", cmd, check=False)


def in_folder(path: str, cmd: str) -> str:
    return f"cd {shlex.quote(path)} && {cmd}"
