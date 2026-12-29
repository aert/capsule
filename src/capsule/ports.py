"""Forwarding host ports to a VM with systemd user sockets (ADR 20).

Each forward is a transient `capsule_<vm>_<port>.socket` in your own systemd session that starts systemd's
socket proxy on the first connection. No root, nothing to clean up after a reboot."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from capsule.typedefs import Port
from capsule.ui import warn

PROXY = ("/usr/lib/systemd/systemd-socket-proxyd", "/lib/systemd/systemd-socket-proxyd")


def describe(p: Port) -> str:
    return f"{p['host_ip']}:{p['host']} -> {p['guest']}"


def unit(vm: str, host_port: object) -> str:
    return f"capsule_{vm}_{host_port}"  # VM names have no underscore, so `capsule_acme_*` never matches acme-web


def close_ports(vm: str) -> None:
    if shutil.which("systemctl"):
        for kind in ("socket", "service"):
            subprocess.run(["systemctl", "--user", "stop", unit(vm, f"*.{kind}")], capture_output=True)


def open_ports(vm: str, ip: str | None, ports: list[Port]) -> None:
    """Replace the VM's forwards by `ports`. A port that cannot be opened only warns."""
    close_ports(vm)
    if not ports:
        return
    proxy = next((p for p in PROXY if Path(p).exists()), None)
    if not proxy or not shutil.which("systemd-run"):
        warn("ports are not forwarded: this needs systemd (systemd-run and systemd-socket-proxyd)")
        return
    if not ip:
        warn(f"ports are not forwarded: {vm} has no IPv4 address; see `capsule doctor`, then run `capsule up`")
        return
    for p in ports:
        r = subprocess.run(
            [
                "systemd-run",
                "--user",
                "--collect",
                "--quiet",
                f"--unit={unit(vm, p['host'])}",
                f"--socket-property=ListenStream={p['host_ip']}:{p['host']}",
                proxy,
                f"{ip}:{p['guest']}",
            ],
            capture_output=True,
            text=True,
        )
        if r.returncode == 0:
            print(f"    {describe(p)}")
        else:
            why = "ports below 1024 need root" if p["host"] < 1024 else "is it already in use?"
            warn(f"could not forward host port {p['host']} ({why}); choose another `host` port in forwarded_ports")
