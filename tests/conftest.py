"""Shared fixtures: a scratch home, a project folder, and fake `incus`/systemd executables, so no test needs real ones."""

import json
import sys

import pytest

FAKE_INCUS = r"""
import json, os, sys
from pathlib import Path

state = Path(os.environ["FAKE_DIR"])
args = sys.argv[1:]
with open(state / "calls", "a") as f:
    f.write(" ".join(args).replace("\n", " ") + "\n")
db = state / "vms.json"
vms = json.loads(db.read_text()) if db.exists() else {}


def vm(name):
    if name not in vms:
        sys.exit(f"Error: {name}: not found")
    return vms[name]


def pairs(items):
    return dict(x.split("=", 1) for x in items)


def start(v):
    v["status"] = "Running"
    v["state"] = {"network": {
        "docker0": {"hwaddr": "x", "addresses": [{"family": "inet", "scope": "global", "address": "172.17.0.1"}]},
        "enp5s0": {"hwaddr": "y", "addresses": [{"family": "inet", "scope": "global", "address": "10.77.0.5"}]},
    }}


cmd, rest = args[0], args[1:]
netdb = state / "networks.json"
nets = json.loads(netdb.read_text()) if netdb.exists() else {}
if cmd == "network":
    action, *rest = rest
    if action == "acl":
        action, name = rest[0], rest[1]
        file = state / f"acl-{name}"
        if action == "show" and not file.exists():
            sys.exit(1)
        if action == "create":
            file.touch()
        if action == "edit":
            file.write_text(sys.stdin.read())
        if action == "delete":
            file.unlink()
    elif action == "list":
        users = lambda n: [v["name"] for v in vms.values() if v["devices"].get("eth0", {}).get("network") == n]
        print(json.dumps([{"name": n, "config": c, "used_by": users(n)} for n, c in nets.items()]))
    elif action == "create":
        nets[rest[0]] = {**pairs(rest[1:]), "ipv4.address": "10.9.8.1/24"}
    elif action == "set":
        nets[rest[0]].update(pairs(rest[1:]))
    elif action == "get":
        print(nets[rest[0]][rest[1]])
    elif action == "delete":
        del nets[rest[0]]
    netdb.write_text(json.dumps(nets))
    sys.exit()
if cmd == "list":
    print(json.dumps(list(vms.values())) if "json" in rest else "")
elif cmd == "info":
    print("environment:\n  driver: " + os.environ.get("FAKE_DRIVER", "lxc | qemu"))
elif cmd == "init":
    name, rest = rest[1], rest[2:]
    if name in vms:
        sys.exit("Error: already exists")
    config = pairs(rest[i + 1] for i, x in enumerate(rest) if x == "-c")
    size = rest[rest.index("-d") + 1].split("size=")[1]
    vms[name] = {"name": name, "status": "Stopped", "config": config, "devices": {"root": {"size": size}},
                 "snapshots": [], "state": None}
elif cmd == "config" and rest[0] == "device":
    action, name, dev, *rest = rest[1:]
    devices = vm(name)["devices"]
    if action == "add":
        if dev in devices:
            sys.exit("Error: device exists")
        devices[dev] = {"type": rest[0], **pairs(rest[1:])}
    elif action == "set":
        devices[dev].update(pairs(rest))
    elif action == "remove":
        del devices[dev]
elif cmd == "config" and rest[0] == "set":
    vm(rest[1])["config"].update(pairs(rest[2:]))
elif cmd == "config" and rest[0] == "unset":
    vm(rest[1])["config"].pop(rest[2], None)
elif cmd in ("start", "resume"):
    start(vm(rest[0]))
elif cmd == "stop":
    lost = state / "lost-stops"  # how many shutdown requests the VM still misses
    left = int(lost.read_text()) if lost.exists() else 0
    if left and "--force" not in rest:
        lost.write_text(str(left - 1))
        sys.exit("Error: Failed shutting down instance")
    vm(rest[0]).update(status="Stopped", state=None)
elif cmd == "pause":
    vm(rest[0])["status"] = "Frozen"
elif cmd == "rename":
    v = vm(rest[0])
    del vms[rest[0]]
    vms[rest[1]] = {**v, "name": rest[1]}
elif cmd == "delete":
    vm(rest[-1])
    del vms[rest[-1]]
elif cmd == "snapshot":
    action, name, snap = rest
    v = vm(name)
    if action == "create":
        v["snapshots"].append({"name": snap, "config": dict(v["config"])})
    elif action == "delete":
        v["snapshots"] = [s for s in v["snapshots"] if s["name"] != snap]
    elif action == "restore":  # like Incus, the config comes back with the disk
        v["config"] = dict(next(s for s in v["snapshots"] if s["name"] == snap)["config"])
elif cmd == "exec":
    vm(rest[0])
    line = " ".join(rest)
    fail = os.environ.get("FAKE_FAIL")
    if fail and fail in line:
        sys.exit(1)
    if "id -u" in line:
        print(os.getuid())
    elif "id -g" in line:
        print(os.getgid())
    elif "cloud-init status" in line:
        print("status: done\nall good")
db.write_text(json.dumps(vms))
"""

FAKE_SYSTEMD = """#!/bin/sh
echo "$(basename "$0") $*" >> "$FAKE_DIR/calls"
"""


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A scratch home folder. `Path.home()` and `~` point to it, and no personal config exists yet."""
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(path / ".config"))
    monkeypatch.delenv("CAPSULE_CONFIG", raising=False)
    monkeypatch.delenv("TS_AUTHKEY", raising=False)
    return path


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """Your personal config. Call `cfg(text)` to fill it; `cfg.path` is the file."""
    path = tmp_path / "config.yml"
    monkeypatch.setenv("CAPSULE_CONFIG", str(path))

    def write(text: str):
        path.write_text(text)
        return path

    write.path = path
    return write


@pytest.fixture
def project(home, monkeypatch):
    """A project folder, made the current one. Call `project(text)` to write its Capsulefile."""
    root = home / "code" / "acme"
    root.mkdir(parents=True)
    monkeypatch.chdir(root)

    def write(text: str):
        (root / "Capsulefile").write_text(text)
        return root

    write.root = root
    return write


class FakeIncus:
    """Handle on the fakes: `calls` is what capsule ran, `vms` the VMs that now exist."""

    def __init__(self, directory):
        self.dir = directory

    @property
    def calls(self) -> list[str]:
        file = self.dir / "calls"
        return file.read_text().splitlines() if file.exists() else []

    @property
    def vms(self) -> dict:
        file = self.dir / "vms.json"
        return json.loads(file.read_text()) if file.exists() else {}

    @property
    def networks(self) -> dict:
        file = self.dir / "networks.json"
        return json.loads(file.read_text()) if file.exists() else {}

    def network_of(self, name: str) -> str:
        return self.vms[name]["devices"]["eth0"]["network"]

    def edit(self, name: str, **changes) -> None:
        vms = self.vms
        vms.setdefault(name, {"name": name, "status": "Stopped", "config": {}, "devices": {}}).update(changes)
        (self.dir / "vms.json").write_text(json.dumps(vms))

    def folders(self, name: str) -> dict[str, str]:
        return {d["path"]: d["source"] for d in self.vms[name]["devices"].values() if d.get("path")}

    def forget_calls(self) -> None:
        (self.dir / "calls").unlink(missing_ok=True)


@pytest.fixture
def fake_incus(tmp_path, monkeypatch):
    """Put a stateful fake `incus` and recording systemd fakes first on PATH."""
    state = tmp_path / "incus-state"
    state.mkdir()
    folder = tmp_path / "bin"
    folder.mkdir()
    scripts = {"incus": f"#!{sys.executable} -IS\n{FAKE_INCUS}", "systemd-run": FAKE_SYSTEMD, "systemctl": FAKE_SYSTEMD}
    for name, text in scripts.items():
        (folder / name).write_text(text)
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_DIR", str(state))
    monkeypatch.setattr("capsule.ports.PROXY", (str(folder / "systemd-run"),))  # any existing file
    return FakeIncus(state)


@pytest.fixture
def capsule(monkeypatch, cfg, fake_incus):
    """Run a command line like `capsule("up")`, against the fakes and without Tailscale."""
    from capsule import cli

    cfg("tailscale: null\n")
    monkeypatch.setattr(cli.os, "getuid", lambda: 1000)
    return lambda *argv: cli.run(list(argv))


@pytest.fixture
def answer(monkeypatch):
    """Pretend to be a terminal where the user gives these answers, in order."""

    def set_answers(*answers: str):
        left = list(answers)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
        monkeypatch.setattr("builtins.input", lambda _: left.pop(0))

    return set_answers
