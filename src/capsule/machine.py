"""A machine: one entry of a Capsulefile, linked to its Incus VM by the keys capsule stamps on the VM.

Incus is the only place where state lives (ADR 17). The keys, all under `user.capsule.`:
  user         the VM user's name
  root         folder of the Capsulefile
  machine      machine name in it
  provisioned  "true" once the first provisioning finished
  approved     JSON list of the host access you agreed to (ADR 18)
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from capsule.cloudinit import user_data
from capsule.defaults import CAPSULEFILE, DEFAULT_MACHINE
from capsule.errors import CapsuleError, die
from capsule.incus import incus, instances, runs_vms, shut_down, vm_ip, wait_agent
from capsule.network import ensure_network, remove_unused
from capsule.ports import close_ports, describe, open_ports
from capsule.project import Project, find_project, load_project
from capsule.provision import (
    check_ids,
    check_internet,
    id_warning,
    provision,
    ram_warning,
    tailscale_key,
    wait_provision,
)
from capsule.typedefs import Folder, Settings
from capsule.ui import bold, confirm, green, step, warn
from capsule.units import to_mib

KEY = "user.capsule."
STATES = {"Running": "running", "Stopped": "stopped", "Frozen": "suspended"}


def stamp(info: dict[str, Any], key: str) -> str:
    return (info.get("config") or {}).get(KEY + key, "")


def managed() -> list[dict[str, Any]]:
    """Every VM capsule created, whatever its project."""
    return [i for i in instances() if stamp(i, "user")]


@dataclass
class Machine:
    name: str
    project: Project | None  # None when the VM's Capsulefile is gone
    info: dict[str, Any] | None  # the VM as `incus list` reports it; None when not created

    @property
    def vm(self) -> str:
        if not self.info:
            die(f"{self.label} is not created yet", "run `capsule up`")
        return self.info["name"]

    @property
    def label(self) -> str:
        if self.info:
            return self.info["name"]
        return f"'{self.name}'" if self.name != DEFAULT_MACHINE else "this project's VM"

    @property
    def state(self) -> str:
        return STATES.get(self.info["status"], self.info["status"].lower()) if self.info else "not created"

    @property
    def user(self) -> str:
        return stamp(self.info or {}, "user")

    def refresh(self) -> None:
        self.info = next((i for i in instances() if i["name"] == self.vm), None)

    def settings(self) -> Settings:
        if not self.project:
            root = stamp(self.info or {}, "root")
            die(
                f"{self.label} has no {CAPSULEFILE}" + (f" any more (it was in {root})" if root else ""),
                "ssh, halt and destroy still work; if the project moved, run `capsule up` in its new folder",
            )
        return self.project.settings(self.name, self.user or None)

    def set(self, **stamps: str) -> None:
        incus("config", "set", self.vm, *(f"{KEY}{k}={v}" for k, v in stamps.items()))
        self.info.setdefault("config", {}).update({KEY + k: v for k, v in stamps.items()})

    # Bringing it up

    def up(self, reprovision: bool = False, yes: bool = False) -> None:
        if not self.info:
            self.adopt()
        if self.state == "suspended":
            self.resume()
        if self.state == "running" and stamp(self.info, "provisioned"):
            print(f"{self.vm}: already running (after a {CAPSULEFILE} change: capsule reload)")
            self.forward(self.settings())
            if reprovision:
                self.provision()
            return
        c = self.settings()
        check_folders(c, self.label)
        if not self.info:
            if not runs_vms():  # before Incus downloads an image it cannot use
                die("Incus cannot run VMs on this computer: QEMU is missing", "run `capsule setup`")
            self.create(c, self.approve(c, yes))
        elif self.state != "running":
            self.approve(c, yes)
            self.apply(c)
        self.boot(c, reprovision)

    def create(self, c: Settings, access: list[str], name: str | None = None) -> None:
        """`incus init` plus devices. `access` is the host access the user agreed to."""
        name = name or self.project.instance_name(self.name, {i["name"] for i in instances()})
        u = c["user"]
        if id_warning(u):
            warn(id_warning(u))
        if c["tailscale"] and not tailscale_key(c):
            warn(f"no Tailscale key: {name} will only be reachable from this computer (README, Installation)")
        step(
            f"Creating {bold(name)}: {c['cpu']} CPU, {c['memory']} RAM, {c['disk']} disk, "
            f"user {u['name']}:{u['uid']}:{u['gid']}, {len(c['synced_folders'])} synced folder(s)"
        )
        stamps = {
            "user": u["name"],
            "root": str(self.project.root),
            "machine": self.name,
            "approved": json.dumps(access),
        }
        config = {
            "limits.cpu": c["cpu"],
            "limits.memory": c["memory"],
            "cloud-init.user-data": user_data(c),
            **{KEY + k: v for k, v in stamps.items()},
        }
        flags = [x for k, v in config.items() for x in ("-c", f"{k}={v}")]
        incus("init", c["box"], name, "--vm", "-p", "default", *flags, "-d", f"root,size={c['disk']}")
        self.info = {
            "name": name,
            "status": "Stopped",
            "config": {k: str(v) for k, v in config.items()},
            "devices": {},
        }
        self.connect(c)
        self.sync_folders(c)

    def apply(self, c: Settings) -> None:
        """Bring a stopped VM in line with the config: size, disk and synced folders."""
        incus("config", "set", self.vm, f"limits.cpu={c['cpu']}", f"limits.memory={c['memory']}")
        have, want = ((self.info.get("devices") or {}).get("root") or {}).get("size", ""), c["disk"]
        if have and to_mib(want) > to_mib(have):
            step(f"Growing the disk from {have} to {want}")
            incus("config", "device", "set", self.vm, "root", f"size={want}")
        elif have and to_mib(want) < to_mib(have):
            warn(f"a disk cannot shrink: {self.vm} keeps {have} (`capsule rebuild` starts over with {want})")
        self.connect(c)
        self.sync_folders(c)

    def connect(self, c: Settings) -> None:
        """Put the stopped VM on its project's own network, whose firewall rules follow the config."""
        network = ensure_network(self.project.root, c["network_access"])
        nic = (self.info.get("devices") or {}).get("eth0")  # unset: still the shared one of the default profile
        if nic and nic.get("network") == network:
            return
        if nic:
            incus("config", "device", "remove", self.vm, "eth0", capture=True)
        incus("config", "device", "add", self.vm, "eth0", "nic", "name=eth0", f"network={network}", capture=True)
        remove_unused()

    def sync_folders(self, c: Settings) -> None:
        want = {device_name(m): m for m in c["synced_folders"]}
        have = {n: d for n, d in (self.info.get("devices") or {}).items() if n.startswith("sync-")}
        for n, d in have.items():
            m = want.get(n)
            if m and (d.get("source"), d.get("readonly") == "true") == (m["source"], m["readonly"]):
                del want[n]
            else:
                incus("config", "device", "remove", self.vm, n, capture=True)
        for n, m in want.items():
            options = [f"source={m['source']}", f"path={m['path']}"] + (["readonly=true"] if m["readonly"] else [])
            incus("config", "device", "add", self.vm, n, "disk", *options, capture=True)

    def boot(self, c: Settings, reprovision: bool = False, kept: bool = True) -> None:
        """Start the VM; the first time, wait for cloud-init and provision it. `kept` is False when the caller removes it on failure."""
        first = not stamp(self.info, "provisioned")
        if self.state != "running":
            ram_warning(to_mib(c["memory"]))
            step(f"Booting {self.vm}")
            incus("start", self.vm)
        try:
            wait_agent(self.vm)
            if first:
                check_internet(self.vm)
                step("Installing the base tools (a few minutes)")
                wait_provision(self.vm)
                check_ids(self.vm, c)
            self.own_parents(c)
            self.refresh()
            self.forward(c)  # before provisioning, so a failed step does not leave the ports closed
            if first or reprovision:
                provision(self.vm, c)
            if first:
                self.set(provisioned="true")
        except (CapsuleError, KeyboardInterrupt):
            if kept and first:
                print(f"\n{self.vm} was kept: `capsule up` tries again, `capsule destroy` removes it.", file=sys.stderr)
            elif reprovision:
                print(f"\n{self.vm} was left running: `capsule provision` tries again.", file=sys.stderr)
            raise
        for m in c["synced_folders"]:
            print(f"    {m['source']} => {m['path']}" + (" (read-only)" if m["readonly"] else ""))
        print(f"{green('✓')} {bold(self.vm)} is ready: capsule ssh" + self.arg())

    def provision(self) -> None:
        c = self.settings()
        check_folders(c, self.vm)
        if stamp(self.info, "provisioned"):
            provision(self.vm, c)
        else:
            self.boot(c)  # the first provisioning never finished: complete all of it

    def arg(self) -> str:
        """What to type after a command to mean this machine from its own project folder."""
        return f" {self.name}" if self.project and len(self.project.machines) > 1 else ""

    def own_parents(self, c: Settings) -> None:
        """Folders Incus had to create above a mount point inside the home belong to root: hand them to the user."""
        mounts = {m["path"] for m in c["synced_folders"]}
        parents = {
            str(p)
            for m in mounts
            for p in Path(m).parents
            if Path(c["home"]) in p.parents and not any(str(q) in mounts for q in (p, *p.parents))
        }
        if parents:
            u = c["user"]["name"]
            incus("exec", self.vm, "--", "chown", "-h", f"{u}:", *sorted(parents), check=False, capture=True)

    def forward(self, c: Settings) -> None:
        """(Re)open the forwarded ports. Ones the user has not agreed to yet wait for the next `reload`."""
        approved = self.approved()
        ports = [p for p in c["forwarded_ports"] if p["personal"] or port_access(p) in approved]
        if ports:
            step("Forwarding ports")
            for _ in range(15):  # DHCP can finish a little after the agent answers
                if vm_ip(self.info):
                    break
                time.sleep(2)
                self.refresh()
        open_ports(self.vm, vm_ip(self.info), ports)

    # Host access (ADR 18)

    def approved(self) -> list[str]:
        try:
            return list(json.loads(stamp(self.info or {}, "approved") or "[]"))
        except ValueError:
            return []

    def approve(self, c: Settings, yes: bool = False) -> list[str]:
        """Ask before a Capsulefile reaches outside its folder in a way you have not agreed to yet."""
        access = host_access(c, self.project.root)
        new = [a for a in access if a not in self.approved()]
        if new:
            print(f"{self.project.file} asks for access to this computer:")
            for a in new:
                print(f"    {a}")
            if not confirm("Allow it?", yes=yes, flag="--yes"):
                die("aborted: nothing was changed", f"edit {CAPSULEFILE}, then run the command again")
        if self.info and access != self.approved():
            self.set(approved=json.dumps(access))
        return access

    # A project folder that moved

    def adopt(self) -> None:
        """Offer to link this project to a VM whose own folder is gone, if it looks like the same project moved."""
        root = self.project.root
        for i in managed():
            old = Path(stamp(i, "root") or "/")
            if (
                stamp(i, "machine") != self.name
                or old.exists()
                or not (old.name == root.name or old.parent == root.parent)
            ):
                continue
            question = f"{i['name']} was created in {old}, which no longer exists. Did that project move here?"
            if not sys.stdin.isatty():
                warn(f"{question} Creating a new VM; to link the old one instead, run `capsule up` in a terminal")
            elif confirm(question):
                self.info = i
                self.set(root=str(root))
                if self.state == "running":
                    print("Its synced folders still point to the old place until you run `capsule reload`.")
                return

    # Everything else

    def halt(self, force: bool = False) -> None:
        close_ports(self.vm)
        if self.state == "stopped":
            print(f"{self.vm}: already stopped")
            return
        if self.state == "suspended" and not force:  # a paused VM cannot react to a shutdown request
            self.resume()
        step(f"Stopping {self.vm}")
        if force:
            incus("stop", self.vm, "--force")
        else:
            shut_down(self.vm)
        self.info["status"] = "Stopped"

    def reload(self, reprovision: bool = False, yes: bool = False) -> None:
        c = self.settings()
        check_folders(c, self.vm)
        self.approve(c, yes)  # before stopping anything
        if self.state != "stopped":
            self.halt()
        self.apply(c)
        self.boot(c, reprovision)

    def suspend(self) -> None:
        if self.state != "running":
            die(f"{self.vm} is {self.state}, not running")
        incus("pause", self.vm)
        self.info["status"] = "Frozen"
        print(f"{self.vm}: suspended. It keeps its RAM; `capsule halt` frees it. Continue with `capsule resume`")

    def resume(self) -> None:
        if self.state != "suspended":
            die(
                f"{self.vm} is {self.state}, not suspended",
                "start it with `capsule up`" if self.state == "stopped" else None,
            )
        incus("resume", self.vm)
        self.info["status"] = "Running"
        print(f"{self.vm}: resumed")

    def destroy(self) -> None:
        close_ports(self.vm)
        incus("delete", "--force", self.vm)
        remove_unused()
        self.info = None

    def rebuild(self, yes: bool = False) -> None:
        """Replace the VM by a fresh one. The old one is kept, stopped, as <name>-prev, and put back on failure."""
        c = self.settings()
        check_folders(c, self.vm)
        if any(i["name"] == f"{self.vm}-prev" for i in instances()):
            die(f"{self.vm}-prev already exists", f"delete it first: capsule destroy {self.vm}-prev")
        access = self.approve(c, yes)
        name, old, new = self.vm, f"{self.vm}-prev", Machine(self.name, self.project, None)
        if self.state != "stopped":
            self.halt()
        incus("rename", name, old)
        # Without these two keys the old VM belongs to no project, so the new one takes its place.
        for k in ("root", "machine"):
            incus("config", "unset", old, KEY + k)
        try:
            new.create(c, access, name)
            new.boot(c, kept=False)
        except (CapsuleError, KeyboardInterrupt):
            print(f"\nRebuild failed: putting the old {name} back.", file=sys.stderr)
            if new.info:
                new.destroy()
            incus("rename", old, name)
            self.set(root=str(self.project.root), machine=self.name)
            raise
        print(f"The old VM is kept, stopped, as {old}. Copy what you need, then: capsule destroy {old}")
        if c["tailscale"]:
            print("If it was on Tailscale, remove its node in the admin console too.")


def device_name(m: Folder) -> str:
    """Short and unique per VM path: it becomes a virtiofs tag, which has a length limit."""
    slug = re.sub(r"[^a-z0-9]+", "-", m["path"].lower())[-12:].strip("-") or "root"
    return f"sync-{slug}-{hashlib.sha256(m['path'].encode()).hexdigest()[:6]}"


def port_access(p: dict[str, Any]) -> str:
    return f"port {describe(p)}"


def host_access(c: Settings, root: Path) -> list[str]:
    """What the Capsulefile (not your own config) opens on the host beyond the project's folder itself."""
    out = []
    for m in c["synced_folders"]:
        src = Path(m["source"])
        inside = (src == root or root in src.parents) and src != Path.home() and src not in Path.home().parents
        if not m["personal"] and not inside:
            out.append(f"folder {src} -> {m['path']}" + (" (read-only)" if m["readonly"] else ""))
    return out + [port_access(p) for p in c["forwarded_ports"] if not p["personal"]]


def check_folders(c: Settings, label: str) -> None:
    """Every synced folder must exist; missing dotfiles only warn and are dropped."""
    for m in list(c["synced_folders"]):
        if Path(m["source"]).is_dir():
            continue
        if not m.get("optional"):
            die(f"synced folder {m['source']} does not exist", "create it, or change 'synced_folders'")
        c["synced_folders"].remove(m)
    df = c["dotfiles"]
    if df and not (Path(df["source"]) / df["script"]).is_file():
        warn(f"dotfiles script {df['source']}/{df['script']} not found: no dotfiles for {label}")
        c["synced_folders"] = [m for m in c["synced_folders"] if not m.get("optional")]
        c["dotfiles"] = None


# Finding machines


def machines_of(project: Project, vms: list[dict[str, Any]]) -> list[Machine]:
    out = []
    for name in project.machines:
        found = [i for i in vms if (stamp(i, "root"), stamp(i, "machine")) == (str(project.root), name)]
        if len(found) > 1:  # `incus copy` copies our keys too
            names = ", ".join(i["name"] for i in found)
            die(f"several VMs claim to be {name} of {project.root}: {names}", f"incus config unset <copy> {KEY}root")
        out.append(Machine(name, project, found[0] if found else None))
    return out


def from_info(info: dict[str, Any]) -> Machine:
    """The machine behind any capsule VM, with its project if the Capsulefile is still there."""
    root, name = stamp(info, "root"), stamp(info, "machine")
    if root and (Path(root) / CAPSULEFILE).is_file():
        try:
            project = load_project(Path(root))
        except CapsuleError as error:
            warn(str(error))  # a broken Capsulefile must not stop you from halting its VM
            project = None
        if project and name in project.machines:
            return Machine(name, project, info)
    return Machine(name or DEFAULT_MACHINE, None, info)


def targets(names: list[str]) -> list[Machine]:
    """The machines a command acts on: all of this project's, or the ones named.

    A name is a machine of the current Capsulefile first, then any VM listed by `capsule global-status`."""
    vms = managed()
    try:
        project = find_project()
    except CapsuleError:
        if not names or not all(any(i["name"] == n for i in vms) for n in names):
            raise
        project = None  # a broken Capsulefile here does not matter for VMs named explicitly
    mine = machines_of(project, vms) if project else []
    if not names:
        if not project:
            die(
                f"no {CAPSULEFILE} in this folder or above it",
                "create one with `capsule init`, or name a VM from `capsule global-status`",
            )
        return mine
    out = []
    for n in names:
        found = next((m for m in mine if m.name == n), None)
        info = next((i for i in vms if i["name"] == n), None)
        if not found and not info:
            known = [m.name for m in mine] + [i["name"] for i in vms]
            close = difflib.get_close_matches(n, known, 1)
            die(
                f"no machine or VM named '{n}'",
                f"did you mean '{close[0]}'?" if close else "see `capsule global-status`",
            )
        out.append(found or from_info(info))
    return out


def target(name: str | None) -> Machine:
    """Exactly one machine, for commands that cannot act on several."""
    found = targets([name] if name else [])
    if len(found) > 1:
        die("this project has several machines: say which one", f"one of: {', '.join(m.name for m in found)}")
    return found[0]


def planned_name(m: Machine, taken: set[str]) -> str:
    return m.info["name"] if m.info else m.project.instance_name(m.name, taken)
