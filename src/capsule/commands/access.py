"""Commands to get into a machine: ssh, ssh-config and port."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess

from capsule.config import personal_layer
from capsule.errors import die
from capsule.incus import vm_ip
from capsule.machine import Machine, stamp, target
from capsule.paths import ssh_key_path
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


def public_key() -> str:
    """The public half of capsule's own SSH key, without its comment. Creates the key the first time."""
    key = ssh_key_path()
    if not key.exists():
        if not shutil.which("ssh-keygen"):
            die("ssh-keygen is not installed", "sudo apt install openssh-client")
        key.parent.mkdir(parents=True, exist_ok=True)
        make = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "capsule", "-f", str(key)]
        if subprocess.run(make, stdin=subprocess.DEVNULL).returncode != 0:
            die(f"could not create the SSH key {key}")
    r = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(key)], capture_output=True, text=True)
    if r.returncode != 0:
        die(f"cannot read the SSH key {key}: {r.stderr.strip()}", "delete it, then run `capsule ssh-config` again")
    return " ".join(r.stdout.split()[:2])


def proxy_command(vm: str, public: str) -> str:
    """Start an SSH server in the VM for one connection, over `incus exec`: it listens on no port (ADR 22).

    The accepted key is an argument, so nothing has to be installed in the VM or kept up to date there."""
    options = [
        "UsePAM=yes",  # the VM user has no password, which sshd would otherwise take for a locked account
        "PermitRootLogin=no",
        "PasswordAuthentication=no",
        "KbdInteractiveAuthentication=no",
        "AuthorizedKeysFile=none",
        f"AuthorizedKeysCommand=/bin/echo {public}",
        "AuthorizedKeysCommandUser=nobody",
        "Subsystem=sftp internal-sftp",
    ]
    sshd = shlex.join(["/usr/sbin/sshd", "-i", "-f", "/dev/null", *(x for o in options for x in ("-o", o))])
    missing = "capsule: this VM has no SSH server yet: run capsule provision"
    script = f"[ -x /usr/sbin/sshd ] || {{ echo '{missing}' >&2; exit 1; }}; mkdir -p -m 755 /run/sshd; exec {sshd}"
    line = shlex.join(["incus", "exec", vm, "--force-noninteractive", "--", "sh", "-c", script])
    return line.replace("%", "%%")


def cmd_ssh_config(a: argparse.Namespace) -> None:
    m = target(a.name)
    settings = {
        "HostName": m.vm,
        "User": m.user,
        "IdentityFile": f'"{ssh_key_path()}"',
        "IdentitiesOnly": "yes",
        "ForwardAgent": "no",  # a VM must not use your other keys, whatever your ssh config says
        "ForwardX11": "no",
        # `incus exec` already guarantees which VM answers, and a rebuild changes its host key.
        "StrictHostKeyChecking": "no",
        "UserKnownHostsFile": "/dev/null",
        "LogLevel": "ERROR",
        "ProxyCommand": proxy_command(m.vm, public_key()),
    }
    print("\n".join([f"Host {m.vm}", *(f"  {k} {v}" for k, v in settings.items())]))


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
