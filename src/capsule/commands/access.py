"""Commands to get into a machine: ssh, ssh-config and port."""

from __future__ import annotations

import argparse
import os
import shlex

from capsule.config import personal_layer
from capsule.errors import die
from capsule.incus import vm_ip
from capsule.machine import Machine, stamp, target
from capsule.ports import describe


def running(name: str | None) -> Machine:
    m = target(name)
    if m.state != "running":
        die(f"{m.label} is {m.state}", f"start it with `capsule {'resume' if m.state == 'suspended' else 'up'}`")
    return m


def start_folder(m: Machine) -> str | None:
    """Where the project's folder is in the VM, if it is shared."""
    root = stamp(m.info, "root")
    devices = (m.info.get("devices") or {}).values()
    return next((d["path"] for d in devices if root and d.get("source") == root and d.get("path")), None)


def ssh_command(m: Machine, command: str | None) -> str:
    """The shell line run in the VM as its user."""
    folder = start_folder(m)
    cd = f"cd {shlex.quote(folder)} 2>/dev/null; " if folder else ""
    if command:
        return cd + command
    sh = m.settings()["shell"] if m.project else personal_layer().get("shell")
    if not sh:
        return f"{cd}exec bash -l"
    return (
        f"{cd}if command -v {shlex.quote(shlex.split(sh)[0])} >/dev/null; then exec {sh}; fi; "
        f"echo {shlex.quote(f'capsule: {sh} is not installed in this VM (see `shell` in your config); opening bash')}; "
        "exec bash -l"
    )


def cmd_ssh(a: argparse.Namespace) -> None:
    m = running(a.name)
    # --session-command, unlike -c, keeps the terminal attached, so Ctrl-C and job control work.
    option = "-c" if a.command_line else "--session-command"
    line = ssh_command(m, a.command_line)
    os.execvp("incus", ["incus", "exec", m.vm, "--", "su", "-l", m.user, option, line])


def cmd_ssh_config(a: argparse.Namespace) -> None:
    m = target(a.name)
    if not m.settings()["tailscale"]:
        die(f"{m.vm} is not on Tailscale, the only way to reach it with ssh", "use `capsule ssh`")
    print(f"Host {m.vm}\n  HostName {m.vm}\n  User {m.user}")


def cmd_port(a: argparse.Namespace) -> None:
    m = running(a.name)
    ports = m.settings()["forwarded_ports"]
    for p in ports:
        print(f"{p['guest']} (vm) => {p['host']} (host)   {describe(p)}")
    if not ports:
        print("No forwarded ports. Add `forwarded_ports: [3000:3000]` to the Capsulefile, then `capsule reload`.")
    ip = vm_ip(m.info)
    if ip:
        print(f"Any port is also reachable from this computer at {ip}, for example http://{ip}:3000")
    print("Servers in the VM must listen on 0.0.0.0, not 127.0.0.1.")
