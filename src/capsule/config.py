"""Loading, validating and merging the personal config and the Capsulefile into the effective settings of one VM."""

from __future__ import annotations

import copy
import difflib
import ipaddress
import os
import re
import shlex
from pathlib import Path
from typing import Any, Callable

import yaml

from capsule.defaults import (
    ADDITIVE,
    ALIASES,
    CAPSULEFILE,
    CONFIG_VERSION,
    DEFAULTS,
    FOLDER_KEYS,
    PERSONAL,
    PORT_KEYS,
    SIZES,
)
from capsule.errors import die
from capsule.paths import config_path
from capsule.typedefs import Folder, Port, Settings
from capsule.units import size

INT_TAG = "tag:yaml.org,2002:int"


class Loader(yaml.SafeLoader):
    """SafeLoader without YAML 1.1 base-60 integers, which would silently read `80:22` as 4822."""


Loader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != INT_TAG]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
Loader.add_implicit_resolver(INT_TAG, re.compile(r"[-+]?(?:0|[1-9][0-9]*)$"), list("-+0123456789"))


def host_path(p: object) -> Path:
    return Path(os.path.expandvars(str(p))).expanduser()


def vm_path(p: object, home: str) -> str:
    p = str(p)
    if p == "~" or p.startswith("~/"):
        p = home + p[1:]
    if not p.startswith("/"):
        die(f"'{p}' must be an absolute path or start with ~")
    return os.path.normpath(p)


def merge(base: dict[str, Any], over: dict[str, Any] | None) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k in ADDITIVE and isinstance(v, list):
            out[k] = out.get(k, []) + copy.deepcopy(v)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def check_keys(d: dict[str, Any], schema: dict[str, Any], where: str) -> None:
    for k, v in d.items():
        if k not in schema:
            close = difflib.get_close_matches(str(k), schema, 1)
            die(
                f"{where}: unknown setting '{k}'" + (f". Did you mean '{close[0]}'?" if close else ""),
                f"valid settings: size, {', '.join(schema)}",
            )
        if isinstance(schema[k], dict) and isinstance(v, dict):
            check_keys(v, schema[k], f"{where}.{k}")


def parse_folder(m: object, base: Path | None, where: str) -> dict[str, Any]:
    """A synced folder with an absolute source. Relative sources need `base`, the folder of the Capsulefile."""
    if isinstance(m, str):  # "src", "src:dest", "src:dest:ro"
        parts = m.split(":")
        ro = parts[-1] in ("ro", "rw") and len(parts) > 1 and parts.pop() == "ro"
        if len(parts) > 2:
            die(f"{where}: '{m}' has too many colons", "use src:dest or src:dest:ro")
        m = {"source": parts[0], **({"path": parts[1]} if len(parts) > 1 else {}), "readonly": ro}
    if not isinstance(m, dict) or not m.get("source") or set(m) - FOLDER_KEYS:
        die(f"{where}: use 'source', optional 'path' and 'readonly' (or the string form src:dest[:ro])")
    src = host_path(m["source"])
    if not src.is_absolute():
        if base is None:
            die(f"{where}: '{m['source']}' must be an absolute path or start with ~")
        src = base / src
    # Links are followed here, so that what you approve is what gets mounted.
    source = src.resolve() if base else Path(os.path.normpath(src))
    out = {"source": str(source), "readonly": bool(m.get("readonly", False)), "personal": base is None}
    return {**out, **({"path": m["path"]} if m.get("path") else {})}


def parse_port(p: object, personal: bool, where: str) -> Port:
    """`3000`, `host:guest`, `address:host:guest` or `{guest, host, host_ip}`."""
    if isinstance(p, dict):
        if "guest" not in p or set(p) - PORT_KEYS:
            die(f"{where}: use 'guest', optional 'host' and 'host_ip' (or the string form host:guest)")
        address, host, guest = p.get("host_ip", "127.0.0.1"), p.get("host", p["guest"]), p["guest"]
    else:
        parts = str(p).split(":")
        if len(parts) > 3:
            die(f"{where}: '{p}' is not a port", "use for example 3000 or 8080:80 (host:guest)")
        address = parts[0] if len(parts) == 3 else "127.0.0.1"
        host, guest = parts[-2:] if len(parts) > 1 else parts * 2
    for n in (host, guest):
        if not re.fullmatch(r"[0-9]{1,5}", str(n)) or not 1 <= int(n) <= 65535:
            die(f"{where}: '{n}' is not a port number", "use for example 3000 or 8080:80 (host:guest)")
    try:
        ipaddress.IPv4Address(str(address))
    except ValueError:
        die(f"{where}: '{address}' is not an IPv4 address", "leave it out to listen on 127.0.0.1 only")
    return {"host_ip": str(address), "host": int(host), "guest": int(guest), "personal": personal}


def check_access(entry: object) -> str:
    """One `network_access` entry: `address[/bits][:port]` or `host[:port]`."""
    address, _, port = str(entry).partition(":")
    try:
        if address != "host":
            address = str(ipaddress.IPv4Network(address))
        if ":" in str(entry) and not (re.fullmatch(r"[0-9]{1,5}", port) and 1 <= int(port) <= 65535):
            raise ValueError
    except ValueError:
        die(f"network_access: '{entry}' is not valid", "use for example 192.168.1.20, 192.168.1.0/24:443 or host:5432")
    return f"{address}:{port}" if port else address


def layer(d: object, where: str, base: Path | None = None) -> dict[str, Any]:
    """One config layer: accept aliases and shorthands, reject typos. `base` is set for Capsulefile layers."""
    if d is None:
        return {}
    if not isinstance(d, dict):
        die(f"{where}: expected a mapping of settings")
    d = dict(d)
    for old, new in ALIASES.items():
        if old in d:
            d[new] = d.pop(old)
    if "size" in d:  # size: small|medium|large sets cpu and memory
        sz = d.pop("size")
        if sz not in SIZES:
            die(
                f"{where}.size: '{sz}' is not a size",
                f"use one of: {', '.join(f'{k} ({v[0]} CPU, {v[1]})' for k, v in SIZES.items())}",
            )
        d.setdefault("cpu", SIZES[sz][0])
        d.setdefault("memory", SIZES[sz][1])
    if isinstance(d.get("user"), str):  # user: dev  or  dev:1000  or  dev:1000:1000
        n, *ids = d["user"].split(":")
        if len(ids) > 2 or not all(i.isdigit() for i in ids):
            die(f"{where}.user: use name, name:uid or name:uid:gid")
        d["user"] = {"name": n, **dict(zip(("uid", "gid"), map(int, ids)))}
        if len(ids) == 1:
            d["user"]["gid"] = d["user"]["uid"]
    if isinstance(d.get("mise"), dict):  # mise: {lazygit: latest, node: "22"}
        d["mise"] = [f"{k}@{v}" if v else str(k) for k, v in d["mise"].items()]
    for k in ADDITIVE:  # packages: htop  ==  packages: [htop]
        if k in d and d[k] is None:
            d[k] = []
        elif k in d and not isinstance(d[k], list):
            d[k] = [d[k]]
    check_keys(d, DEFAULTS, where)
    if base is not None:
        for k in PERSONAL:
            if k in d and not (k == "tailscale" and d[k] is None):  # `tailscale: null` opts a project out
                die(f"{where}: '{k}' is a personal setting, not a project one", f"move it to {config_path()}")
    for k, parse in (
        ("synced_folders", lambda x, w: parse_folder(x, base, w)),
        ("forwarded_ports", lambda x, w: parse_port(x, base is None, w)),
    ):
        if k in d:
            d[k] = [parse(x, f"{where}.{k}[{i}]") for i, x in enumerate(d[k])]
    return d


# Upgrades a file written for format version N to N+1, in memory (the file on disk is never rewritten).
# Add `{2: upgrade_v2_to_v3}` here when the format changes, and bump CONFIG_VERSION in defaults.py.
FIRST_VERSION = 2  # version 1 was the single capsule.yml of capsule 0.1 (ADR 17)
MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def check_version(cfg: dict[str, Any], path: Path) -> dict[str, Any]:
    """Validate the optional `version:` key (missing means FIRST_VERSION) and migrate older formats."""
    version = cfg.pop("version", FIRST_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        die(f"{path}: 'version' must be a whole number, {FIRST_VERSION} or higher (got {version!r})")
    if version < FIRST_VERSION:
        die(
            f"{path} uses the capsule 0.1 format, which is no longer read",
            f"personal defaults go at the top level of {config_path()}; each VM gets a {CAPSULEFILE} (capsule init)",
        )
    if version > CONFIG_VERSION:
        die(
            f"{path} uses config format version {version}, but this capsule understands up to {CONFIG_VERSION}",
            "upgrade capsule: uv tool upgrade capsule-vm",
        )
    while version < CONFIG_VERSION:
        cfg = MIGRATIONS[version](cfg)
        version += 1
    return cfg


def load_file(path: Path) -> dict[str, Any]:
    """Read one YAML file and check its version. Settings are validated later, by `layer`."""
    try:
        cfg = yaml.load(path.read_text(), Loader)  # noqa: S506 (a SafeLoader subclass)
    except yaml.YAMLError as e:
        die(f"{path} is not valid YAML", str(e).replace("\n", "\n  "))
    except (OSError, UnicodeDecodeError) as e:
        die(f"cannot read {path}: {e}")
    if cfg is None:
        cfg = {}
    if not isinstance(cfg, dict):
        die(f"{path}: expected a mapping of settings")
    return check_version(cfg, path)


def personal_layer() -> dict[str, Any]:
    """Your own config.yml (empty if it does not exist)."""
    return layer(load_file(config_path()), config_path().name) if config_path().exists() else {}


def covered_by(m: Folder, folders: list[Folder]) -> bool:
    """True if an existing folder already exposes m's folder at m's path."""
    for o in folders:
        try:
            rel = Path(m["path"]).relative_to(o["path"])
        except ValueError:
            continue
        if Path(o["source"]) / rel == Path(m["source"]):
            return True
    return False


def place(m: dict[str, Any], home: str) -> Folder:
    """Fill in where a folder goes in the VM: by default the same place relative to the home."""
    if "path" in m:
        path = vm_path(m["path"], home)
    else:
        try:
            path = f"{home}/{Path(m['source']).relative_to(Path.home())}"
        except ValueError:
            path = m["source"]
    return {**m, "path": path}


def resolve(*layers: dict[str, Any], user_name: str | None = None) -> Settings:
    """Effective settings: built-in < personal config < `layers` (Capsulefile, then the machine's own block).

    `user_name` is the user an existing VM was created with, which wins over the config."""
    c = DEFAULTS
    for one in (personal_layer(), *layers):
        c = merge(c, one)
    u = c["user"]
    if user_name:
        u["name"] = user_name
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", str(u["name"])):
        die(f"invalid VM user name {u['name']!r}", "set user.name in the config: lowercase letters, digits, - and _")
    for k in ("uid", "gid"):
        if not isinstance(u[k], int) or u[k] < 1:
            die(
                f"user.{k} must be a number >= 1, got {u[k]!r}",
                "capsule copies your host user by default; set user.uid and user.gid in the config if you run it as root",
            )
    if not isinstance(c["box"], str) or not re.fullmatch(r"[A-Za-z0-9][^\s]*", c["box"]):
        die(f"invalid box {c['box']!r}", "use an Incus image name, for example images:debian/13/cloud")
    if isinstance(c["cpu"], bool) or not isinstance(c["cpu"], int) or c["cpu"] < 1:
        die(f"invalid cpu {c['cpu']!r}", "use a whole number, for example 4")
    c["memory"], c["disk"] = size(c["memory"], "memory"), size(c["disk"], "disk")
    c["network_access"] = [check_access(x) for x in c["network_access"]]
    if c["shell"] is not None and (not isinstance(c["shell"], str) or not c["shell"].strip()):
        die(f"invalid shell {c['shell']!r}", "use a command, for example herdr, or null for a login shell")
    for k in ("packages", "mise", "run"):
        if not all(isinstance(x, str) for x in c[k]):
            die(f"'{k}' must be a list of strings")
    for p in c["packages"]:
        if not re.fullmatch(r"[a-z0-9][a-z0-9.+:-]*", p):
            die(f"'{p}' is not an apt package name")
    specs = {}
    for t in c["mise"]:  # "lazygit" == "lazygit@latest"; a later entry replaces an earlier one
        name, _, ver = t.rpartition("@") if "@" in t else (t, "", "latest")
        specs[name] = f"{name}@{ver or 'latest'}"
    c["mise"] = list(specs.values())
    c["home"] = home = f"/home/{u['name']}"
    # A later layer replaces a folder at the same VM path, or a forward of the same host port.
    c["synced_folders"] = list({m["path"]: m for m in (place(f, home) for f in c["synced_folders"])}.values())
    c["forwarded_ports"] = list({p["host"]: p for p in c["forwarded_ports"]}.values())
    if c["dotfiles"]:
        if not isinstance(c["dotfiles"], str):
            die("dotfiles must be the path of your dotbot install script", "for example: dotfiles: ~/dotfiles/install")
        script, *args = shlex.split(c["dotfiles"])  # the folder is wherever the script lives
        script = host_path(script)
        m = place(parse_folder({"source": str(script.parent)}, None, "dotfiles"), home)
        c["dotfiles"] = {
            "source": m["source"],
            "path": m["path"],
            "script": script.name,
            "install": " ".join([f"./{shlex.quote(script.name)}", *map(shlex.quote, args)]),
        }
        if not covered_by(m, c["synced_folders"]):
            c["synced_folders"].append({**m, "optional": True})  # skipped with a warning if missing
    return c
