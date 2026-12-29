"""Host-level commands: setup, doctor and the Tailscale ACL generator."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

from capsule.config import host_path, resolve
from capsule.defaults import CAPSULEFILE, DEFAULTS, RESERVE_MIB
from capsule.errors import CapsuleError, die
from capsule.incus import incus, runs_vms
from capsule.machine import machines_of, managed, planned_name, stamp
from capsule.paths import config_path
from capsule.ports import PROXY
from capsule.project import find_project
from capsule.provision import id_warning
from capsule.ui import confirm, green, step, warn
from capsule.units import host_mem_mib, to_mib

PRESEED = """\
config: {}
networks:
  - name: incusbr0
    type: bridge
    config: {ipv4.address: 10.77.0.1/24, ipv4.nat: "true", ipv6.address: none}
storage_pools:
  - name: default
    driver: dir
profiles:
  - name: default
    devices:
      eth0: {name: eth0, network: incusbr0, type: nic}
      root: {path: /, pool: default, type: disk}
"""


OS_RELEASE = Path("/etc/os-release")
MIN_DEBIAN = 13
MIN_UBUNTU = (24, 4)


def host_os_problem(path: Path = OS_RELEASE) -> str | None:
    """None when the host is Debian 13+, Ubuntu 24.04+ or a derivative; else why it is unsupported (a warning, never a block)."""
    try:
        text = path.read_text()
    except OSError:
        return f"cannot read {path}, so the host distribution is unknown"
    info = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            info[key.strip()] = value.strip().strip("\"'")
    ident, like = info.get("ID", ""), info.get("ID_LIKE", "").split()
    name = info.get("PRETTY_NAME") or ident or "unknown"
    version = info.get("VERSION_ID", "")
    if ident == "debian":
        major = version.split(".")[0]
        if major.isdigit() and int(major) < MIN_DEBIAN:
            return f"{name} is older than Debian {MIN_DEBIAN} (its repositories have no incus package; bookworm only has it in backports)"
        return None  # Debian testing/sid has no VERSION_ID: assume recent
    if ident == "ubuntu":
        try:
            if tuple(int(x) for x in version.split(".")[:2]) < MIN_UBUNTU:
                return f"{name} is older than Ubuntu 24.04 (its repositories have no incus package)"
        except ValueError:
            pass
        return None
    if "debian" in like or "ubuntu" in like:
        return None  # derivative (Pop!_OS, Mint, ...): version numbers differ, so let apt decide
    return f"{name} is not Debian or Ubuntu based; capsule setup uses apt"


DOCKER_DAEMON_JSON = Path("/etc/docker/daemon.json")
NO_DROP = "ip-forward-no-drop"
MIN_DOCKER_NO_DROP = (28, 0)
NO_DROP_HOW = f'add "{NO_DROP}": true to {DOCKER_DAEMON_JSON}, then sudo systemctl restart docker'


def docker_installed() -> bool:
    return bool(shutil.which("dockerd") or shutil.which("docker"))


def docker_version() -> tuple[int, int] | None:
    """Docker Engine (major, minor), read without talking to the daemon; None when unknown."""
    for exe in ("dockerd", "docker"):
        if shutil.which(exe):
            try:
                out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            match = re.search(r"(\d+)\.(\d+)", out)
            if match:
                return int(match.group(1)), int(match.group(2))
    return None


def with_no_drop(text: str | None) -> str | None:
    """daemon.json content with ip-forward-no-drop set, keeping every other key; None when already set.

    Raises ValueError when the existing content is not a JSON object (capsule then leaves it alone)."""
    data = json.loads(text) if text and text.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("it is not a JSON object")
    if data.get(NO_DROP) is True:
        return None
    data[NO_DROP] = True
    return json.dumps(data, indent=2) + "\n"


def no_drop_problem(path: Path = DOCKER_DAEMON_JSON) -> str | None:
    """None when Docker is told to leave the FORWARD policy alone; else what is wrong."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        text = None
    except OSError as error:
        return f"cannot read {path} ({error.strerror})"
    try:
        return None if with_no_drop(text) is None else f"{NO_DROP} is not set in {path}"
    except ValueError as error:
        return f"{path} is not valid ({error})"


def ufw_enabled(path: Path = Path("/etc/ufw/ufw.conf")) -> bool:
    try:
        return "ENABLED=yes" in path.read_text()
    except OSError:
        return False


def lift_forward_drop(sudo) -> None:
    """Undo a FORWARD policy of DROP that Docker set earlier: ip-forward-no-drop only stops it from doing so again."""
    r = subprocess.run(["sudo", "iptables", "-S", "FORWARD"], capture_output=True, text=True)
    if "-P FORWARD DROP" not in r.stdout:
        return
    how = "sudo iptables -P FORWARD ACCEPT, or reboot"
    if ufw_enabled():  # then the policy may be the user's own choice
        warn("the firewall drops forwarded traffic, which cuts VMs off: sudo ufw route allow in on incusbr0")
    elif not sys.stdin.isatty() or not confirm(
        "The firewall still drops forwarded traffic from before, which cuts the VMs off. Accept it now (a reboot does the same)?",
        default=True,
    ):
        warn(f"VMs have no internet until you run: {how}")
    else:
        step("Setting the iptables FORWARD policy to ACCEPT")
        sudo("iptables", "-P", "FORWARD", "ACCEPT")


def fix_docker(sudo) -> None:
    """Stop Docker from setting the iptables FORWARD policy to DROP, which cuts the VMs off (ADR 16)."""
    version = docker_version()
    if version and version < MIN_DOCKER_NO_DROP:
        warn(
            f"Docker {version[0]}.{version[1]} on the host may cut VMs off the network (FORWARD policy DROP), and it "
            f"is older than 28, which added '{NO_DROP}'. Upgrade Docker (docs.docker.com/engine/install), or put "
            "net.ipv4.conf.all.forwarding=1 in /etc/sysctl.d/99-forwarding.conf and reboot"
        )
        return
    path = DOCKER_DAEMON_JSON
    try:
        text = path.read_text() if path.exists() else None
    except OSError:  # /etc/docker not readable by you
        read = subprocess.run(["sudo", "cat", str(path)], capture_output=True, text=True)
        text = read.stdout if read.returncode == 0 else None
    try:
        new = with_no_drop(text)
    except ValueError as error:
        warn(f"{path} is not valid ({error}); leaving it alone. Fix it by hand: {NO_DROP_HOW}")
        return
    if new is None:
        step(f"Docker already leaves VM traffic alone ({NO_DROP} in {path})")
        lift_forward_drop(sudo)
        return
    question = (
        f"Docker is installed; by default it drops forwarded traffic, which cuts the VMs off. "
        f"Add '{NO_DROP}: true' to {path} and restart Docker (running containers stop unless live-restore is on)?"
    )
    if not sys.stdin.isatty() or not confirm(question, default=True):
        warn(f"Docker will cut VMs off the network. To fix: {NO_DROP_HOW}")
        return
    step(f"Setting {NO_DROP} in {path} and restarting Docker")
    sudo("mkdir", "-p", str(path.parent))
    if text is not None:
        sudo("cp", "-p", str(path), f"{path}.capsule-bak")
    sudo("tee", str(path), input=new, stdout=subprocess.DEVNULL)
    sudo("systemctl", "restart", "docker")
    lift_forward_drop(sudo)


def vm_packages(machine: str | None = None) -> list[str]:
    """What Incus needs to run VMs. Its own package does not depend on (or even recommend) QEMU."""
    arm = (machine or platform.machine()) in ("aarch64", "arm64")
    qemu = ["qemu-system-arm", "qemu-efi-aarch64"] if arm else ["qemu-system-x86", "ovmf"]
    return [*qemu, "qemu-system-modules-spice", "gdisk"]


def cmd_setup(_: argparse.Namespace) -> None:
    """One-time host setup: packages, incus-admin group, storage pool and bridge."""

    def sudo(*args, **kw):
        if subprocess.run(["sudo", *args], text=True, **kw).returncode != 0:
            die(
                f"'{' '.join(args)}' failed",
                "if apt cannot find a package, see the Incus install docs for a repository (zabbly)",
            )

    if not shutil.which("sudo"):
        die("sudo is not installed", "as root: apt-get install sudo && usermod -aG sudo <you>, then log in again")
    problem = host_os_problem()
    if problem:
        warn(f"{problem}. Continuing; setup may fail. Supported: Debian {MIN_DEBIAN}+, Ubuntu 24.04+ and derivatives")
    step("Checking virtualisation")
    sudo("apt-get", "install", "-y", "cpu-checker")
    sudo("kvm-ok")
    if docker_installed():
        step("Checking Docker")
        fix_docker(sudo)
    step("Installing incus")
    sudo("apt-get", "install", "-y", "incus", "virtiofsd", *vm_packages())
    sudo("systemctl", "restart", "incus")  # it only looks for QEMU when it starts; running VMs keep running
    sudo("usermod", "-aG", "incus-admin", getpass.getuser())
    if subprocess.run(["sudo", "incus", "network", "show", "incusbr0"], capture_output=True).returncode == 0:
        step("Incus already initialised")
    else:
        step("Initialising incus (storage pool 'default', bridge incusbr0 on 10.77.0.0/24)")
        sudo("incus", "admin", "init", "--preseed", input=PRESEED)
    print(
        f"\n{green('✓')} Done. Log out and in again (group change), then, in a project folder: capsule init && capsule up"
    )


def cmd_doctor(_: argparse.Namespace) -> int:
    """Check the host, the config and the VMs; every problem comes with its fix."""
    bad = [0]

    def ok(m):
        print(f"  {green('ok')}    {m}")

    def meh(m, fix=""):
        print(f"  warn  {m}" + (f"\n        fix: {fix}" if fix else ""))

    def no(m, fix):
        bad[0] = 1
        print(f"  FAIL  {m}\n        fix: {fix}")

    print("Host")
    problem = host_os_problem()
    if problem:
        meh(problem, "supported: Debian 13+, Ubuntu 24.04+ and derivatives; install incus by hand if you know it works")
    else:
        ok("Debian/Ubuntu based host")
    if Path("/dev/kvm").exists():
        ok("/dev/kvm present")
    else:
        no("/dev/kvm missing", "enable VT-x/AMD-V in the firmware, then `capsule setup`")
    if not shutil.which("incus"):
        no("incus is not installed", "capsule setup")
    elif incus("list", "-f", "csv", "-c", "n", check=False, capture=True).returncode == 0:
        ok("incus installed and reachable")
        if runs_vms():
            ok("incus can run VMs (QEMU found)")
        else:
            no("incus cannot run VMs: QEMU is missing", "capsule setup")
    else:
        no("cannot talk to incus", "capsule setup, then log out and in (incus-admin group)")
    if docker_installed():
        version = docker_version()
        problem = no_drop_problem()
        if version and version < MIN_DOCKER_NO_DROP:
            meh(
                f"Docker {version[0]}.{version[1]} may cut VMs off the network (FORWARD policy DROP)",
                "upgrade Docker to 28+ and run capsule setup, or set net.ipv4.conf.all.forwarding=1 in /etc/sysctl.d/",
            )
        elif problem:
            meh(f"Docker will cut VMs off the network: {problem}", f"capsule setup, or {NO_DROP_HOW}")
        else:
            ok(f"Docker leaves VM traffic alone ({NO_DROP})")
    if not shutil.which("systemd-run") or not any(Path(p).exists() for p in PROXY):
        meh("systemd-run or systemd-socket-proxyd missing: forwarded_ports will not work", "install systemd's tools")
    try:
        free = shutil.disk_usage("/var/lib/incus" if Path("/var/lib/incus").exists() else "/").free / 2**30
        if free >= 50:
            ok(f"{free:.0f} GiB free disk")
        else:
            meh(
                f"only {free:.0f} GiB free disk (a VM takes {DEFAULTS['disk']} by default)",
                "free space or lower 'disk'",
            )
    except OSError:
        pass

    print("Config")
    try:
        cfgs = {"(defaults)": resolve()}
        ok(f"{config_path()} " + ("is valid" if config_path().exists() else "will be created on first use"))
        project = find_project()
        if project:
            cfgs.update({n: project.settings(n) for n in project.machines})
            ok(f"{project.file} is valid")
        else:
            print(f"        (no {CAPSULEFILE} here: only your personal config is checked)")
    except CapsuleError as error:
        no(
            f"config is invalid: {error}" + (f" ({error.hint})" if error.hint else ""),
            f"edit {config_path()} or the {CAPSULEFILE}",
        )
        return 1
    seen = set()
    for n, c in cfgs.items():
        for m in c["synced_folders"]:
            if m["source"] in seen:
                continue
            seen.add(m["source"])
            if Path(m["source"]).is_dir():
                ok(f"synced folder {m['source']}")
            elif m.get("optional"):
                meh(
                    f"dotfiles folder {m['source']} missing (dotfiles will be skipped)",
                    "create it or set 'dotfiles' in the config",
                )
            else:
                no(
                    f"synced folder {m['source']} missing (used by {n})",
                    f"mkdir -p {m['source']}, or remove it from 'synced_folders'",
                )
        u = c["user"]
        if id_warning(u) and n == "(defaults)":
            meh(
                id_warning(u)[0].upper() + id_warning(u)[1:],
                "set user.uid and user.gid (for example to 1000) in the config",
            )
        if c["synced_folders"] and (u["uid"], u["gid"]) != (os.getuid(), os.getgid()):
            meh(
                f"{n}: VM user {u['name']}:{u['uid']}:{u['gid']} differs from you ({os.getuid()}:{os.getgid()}): "
                "mounted files will show wrong ownership",
                "remove 'user' from the config to copy yourself",
            )
    keyfiles = {c["tailscale"]["key_file"] for c in cfgs.values() if c["tailscale"]}
    if keyfiles:
        if os.environ.get("TS_AUTHKEY") or any(host_path(k).is_file() for k in keyfiles):
            ok("Tailscale key available")
        else:
            meh(
                "no Tailscale key: VMs will not join your tailnet",
                f"save an OAuth client secret in {sorted(keyfiles)[0]} (mode 600) or export TS_AUTHKEY",
            )
    total = host_mem_mib()
    defined = sum(to_mib(c["memory"]) for n, c in cfgs.items() if n != "(defaults)")
    if total and defined > total - RESERVE_MIB:
        meh(
            f"this project's VMs reserve {defined / 1024:.0f} GiB RAM in total, host has {total / 1024:.0f} GiB: "
            "they cannot all run at once",
            "use size: small, lower 'ram', or halt the VMs you do not need",
        )
    print("\n" + (green("All good.") if not bad[0] else "Fix the FAIL items above."))
    return bad[0]


def cmd_acl(_: argparse.Namespace) -> None:
    """Print the Tailscale policy fragment for your VMs (merge it into your tailnet policy by hand)."""
    vms: dict[str, str] = {}
    try:
        existing = managed() if shutil.which("incus") else []
    except CapsuleError:  # incus not reachable: still useful for the current project
        existing = []
    for i in existing:
        vms[i["name"]] = stamp(i, "user")
    project = find_project()
    for m in machines_of(project, existing) if project else []:
        c, name = m.settings(), planned_name(m, set(vms))
        if c["tailscale"]:
            vms[name] = c["user"]["name"]
        else:
            vms.pop(name, None)
    example = not vms
    c = resolve()
    if not c["tailscale"]:
        die("Tailscale is disabled", f"remove `tailscale: null` from {config_path()}")
    if example:
        vms = {"acme": c["user"]["name"]}
    tags = [c["tailscale"]["tag"].replace("{name}", n) for n in sorted(vms)]
    users = sorted(set(vms.values()))
    policy = {
        "tagOwners": {t: ["autogroup:admin"] for t in tags},
        "acls": [{"action": "accept", "src": ["autogroup:member"], "dst": [f"{t}:*" for t in tags]}],
        "ssh": [{"action": "accept", "src": ["autogroup:member"], "dst": tags, "users": users}],
    }
    print(
        "// Tailscale policy fragment for your VMs. Merge into your tailnet policy; do not paste over it.\n"
        "// Your devices reach every VM; no rule lets a tag:cust-* node reach anything over Tailscale.\n"
        "// (On this computer VMs can still reach each other: see the README.) With an OAuth client allowed to apply tag:cust-*, you\n"
        '// can skip tagOwners. Add "tcp:<port>" destinations if you restrict ports.'
    )
    print(json.dumps(policy, indent=2))
    if example:
        print("// (no VMs yet, so 'acme' is an example; run again after `capsule up`)", file=sys.stderr)
