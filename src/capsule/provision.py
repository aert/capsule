"""What happens inside a running VM: waiting for cloud-init, then packages, dotfiles, mise, `run:` and Tailscale."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import tempfile
import time
from typing import Any

from capsule.config import host_path
from capsule.defaults import RESERVE_MIB
from capsule.errors import die
from capsule.incus import as_user, in_folder, incus, instances
from capsule.typedefs import Settings
from capsule.ui import TTY, step, warn
from capsule.units import host_mem_mib, to_mib


def wait_provision(vm: str) -> None:
    """Wait for cloud-init, showing elapsed time and the latest install log line."""
    start, last = time.time(), 0.0
    while time.time() - start < 1800:
        r = incus(
            "exec",
            vm,
            "--",
            "sh",
            "-c",
            "cloud-init status 2>&1 | head -n 1; tail -n 1 /var/log/cloud-init-output.log 2>/dev/null",
            check=False,
            capture=True,
        )
        lines = r.stdout.splitlines()
        status = lines[0].replace("status:", "").strip() if lines else ""
        if TTY:
            print("\r\033[K", end="")
        if status.startswith("error"):
            die(
                f"provisioning failed in {vm}",
                f"read the log: incus exec {vm} -- cat /var/log/cloud-init-output.log; then: capsule destroy {vm}, capsule up",
            )
        if status.startswith(("done", "degraded")):
            if status.startswith("degraded"):
                warn(f"provisioning in {vm} finished with recoverable errors; see /var/log/cloud-init-output.log")
            return
        elapsed = int(time.time() - start)
        tail = re.sub(r"[^\x20-\x7e]", "", lines[1] if len(lines) > 1 else "")
        msg = f"  [{elapsed // 60}:{elapsed % 60:02d}] {tail}"[: max(20, shutil.get_terminal_size().columns - 1)]
        if TTY:
            print(msg, end="", flush=True)
        elif time.time() - last > 30:
            print(msg, flush=True)
            last = time.time()
        time.sleep(3)
    die(
        f"provisioning of {vm} is taking over 30 minutes",
        f"check: incus exec {vm} -- tail -f /var/log/cloud-init-output.log",
    )


def check_internet(vm: str) -> None:
    """Fail in seconds, not after cloud-init has tried hundreds of downloads."""
    probe = "timeout 4 bash -c '</dev/tcp/deb.debian.org/80' 2>/dev/null"
    for _ in range(8):  # the network can come up a little after the agent
        if incus("exec", vm, "--", "sh", "-c", probe, check=False, capture=True).returncode == 0:
            return
        time.sleep(2)
    die(
        f"{vm} cannot reach the internet, so nothing can be installed in it",
        f"if this computer is online, a firewall (often Docker's) blocks VMs: run `capsule setup`. "
        f"Then: capsule destroy {vm}, capsule up",
    )


def ram_warning(new_mib: float) -> None:
    total = host_mem_mib()
    if not total:
        return
    used = sum(
        to_mib(i.get("expanded_config", {}).get("limits.memory", 0)) for i in instances() if i["status"] == "Running"
    )
    if used + new_mib > total - RESERVE_MIB:
        warn(
            f"running VMs have {used / 1024:.0f} GiB of RAM reserved; adding {new_mib / 1024:.0f} GiB exceeds the "
            f"{(total - RESERVE_MIB) / 1024:.0f} GiB budget (host {total / 1024:.0f} GiB minus {RESERVE_MIB // 1024} GiB). "
            "Stop a VM or use a smaller size."
        )


def id_warning(user: dict[str, Any]) -> str:
    """uid/gid below 1000 can collide with system accounts and groups in the Debian image (20 = dialout, 33 = www-data...)."""
    low = [f"{k} {user[k]}" for k in ("uid", "gid") if user[k] < 1000]
    return (
        (
            f"the VM user's {' and '.join(low)} are in the system range (below 1000) and may collide with an account or "
            "group in the Debian image; files on mounts could show the wrong owner"
        )
        if low
        else ""
    )


def tailscale_key(c: Settings) -> str:
    kf = host_path(c["tailscale"]["key_file"])
    return os.environ.get("TS_AUTHKEY") or (kf.read_text().strip() if kf.is_file() else "")


def check_ids(vm: str, c: Settings) -> None:
    """After the first boot: files on synced folders only look right if the VM user got the ids we asked for."""
    u = c["user"]
    if incus("exec", vm, "--", "id", "-u", u["name"], capture=True).stdout.strip() != str(u["uid"]):
        die(f"user {u['name']} did not get uid {u['uid']} (the image may ship its own user with that uid)")
    got = incus("exec", vm, "--", "id", "-g", u["name"], capture=True).stdout.strip()
    if got != str(u["gid"]):
        warn(
            f"user {u['name']} got gid {got} instead of {u['gid']} (that gid is probably used by a system group in the "
            "image): files in synced folders will show the wrong group. Set user.gid to a free number, such as 1000, "
            "in your config."
        )


def provision(vm: str, c: Settings) -> None:
    """Install and run everything the config lists. Repeatable: `capsule provision` calls it on an existing VM.

    Stops at the first step that fails, like Vagrant: later steps may need it, and scripts must see the failure."""
    again = "then run the command again"
    if incus("exec", vm, "--", "test", "-x", "/usr/sbin/sshd", check=False, capture=True).returncode != 0:
        step("Installing the SSH server used by `capsule ssh-config`")  # VMs made before it was a base package
        cmd = (
            "export DEBIAN_FRONTEND=noninteractive; systemctl mask -q ssh.service ssh.socket 2>/dev/null; "  # never listens
            "apt-get update -qq && apt-get install -y -qq -o Dpkg::Use-Pty=0 openssh-server"
        )
        if incus("exec", vm, "--", "sh", "-c", cmd, check=False).returncode != 0:
            die(f"apt could not install openssh-server in {vm}", "check its network, then run the command again")
    u = c["user"]["name"]
    if c["packages"]:
        step(f"Installing packages: {' '.join(c['packages'])}")
        names = " ".join(map(shlex.quote, c["packages"]))
        cmd = f"export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get install -y -qq -o Dpkg::Use-Pty=0 {names}"
        if incus("exec", vm, "--", "sh", "-c", cmd, check=False).returncode != 0:
            die(f"apt could not install the packages in {vm}", f"check the names under 'packages', {again}")
    df = c["dotfiles"]
    if df:
        step(f"Running dotbot ({df['install']} in {df['path']})")
        if as_user(vm, u, in_folder(df["path"], df["install"])).returncode != 0:
            die(f"the dotfiles install command failed in {vm}", f"check 'dotfiles' in your config, {again}")
    for spec in c["mise"]:
        step(f"Installing {spec} with mise")
        if as_user(vm, u, f"mise use -g -y {shlex.quote(spec)}").returncode != 0:
            die(
                f"mise could not install '{spec}' in {vm}",
                f"check the name with `mise registry`, or use a backend such as github:owner/repo, {again}",
            )
    # herdr's Claude hook, if herdr is installed
    as_user(vm, u, "if command -v herdr >/dev/null; then herdr integration install claude; fi")
    for cmd in c["run"]:
        step(f"Running: {cmd}")
        if as_user(vm, u, cmd).returncode != 0:
            die(f"command failed in {vm}: {cmd}", f"fix it under 'run', {again}")
    join_tailscale(vm, c)


def join_tailscale(vm: str, c: Settings) -> None:
    ts = c["tailscale"]
    if not ts or incus("exec", vm, "--", "tailscale", "ip", "-4", check=False, capture=True).stdout.strip():
        return  # disabled, or already joined
    key, tag = tailscale_key(c), ts["tag"].replace("{name}", vm)
    if not key:
        print("(not on your tailnet: add a Tailscale key, then run `capsule provision`)")
        return
    step(f"Joining Tailscale as {tag}")
    with tempfile.NamedTemporaryFile("w") as f:  # created with mode 600
        f.write(key)
        f.flush()
        incus("file", "push", "--mode", "600", f.name, f"{vm}/run/ts-authkey")
    try:
        up = ["tailscale", "up", "--auth-key=file:/run/ts-authkey", f"--hostname={vm}", f"--advertise-tags={tag}"]
        if incus("exec", vm, "--", *up, "--ssh", check=False).returncode != 0:
            die(f"{vm} could not join your tailnet", "check the key and its tags, then run the command again")
    finally:
        incus("exec", vm, "--", "rm", "-f", "/run/ts-authkey", check=False)
