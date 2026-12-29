"""The files capsule writes for you: a project's Capsulefile, and your personal config on first run."""

from __future__ import annotations

import json
import sys

from capsule.defaults import CONFIG_VERSION, DEFAULTS
from capsule.paths import config_path, legacy_config_path
from capsule.ui import warn


def capsulefile(box: str | None = None, minimal: bool = False) -> str:
    box = json.dumps(box) if box else DEFAULTS["box"]  # a JSON string is a valid quoted YAML one
    if minimal:
        return f"version: {CONFIG_VERSION}\nbox: {box}\nsynced_folders:\n  - .:/capsule\n"
    return f"""\
# This project's VM. `capsule up` creates it, `capsule ssh` opens it, `capsule reload` applies changes made here.
# Commit this file. Your own preferences (dotfiles, editor, Tailscale) go in {config_path().name}, not here.

version: {CONFIG_VERSION}

box: {box}
size: medium                     # small = 2 CPU/4GiB, medium = 4/8GiB, large = 8/16GiB. Or set cpu: and ram:
# disk: 40GiB

synced_folders:                  # host:vm[:ro]. The VM can write to them, so share only what it needs
  - .:/capsule                   # this folder; delete the line to share nothing

# forwarded_ports:               # host:vm, on this computer's localhost
#   - 3000:3000

# Installed by the first `capsule up`; run again with `capsule provision`.
# packages: [postgresql-client]  # apt
# mise: [node@22]                # https://mise.jdx.dev
# run:                           # shell commands, as the VM user; they should be safe to repeat
#   - cd /capsule && npm ci

# machines:                      # several VMs; each one starts from the settings above
#   web: {{}}
#   db: {{size: small}}
"""


def personal_config() -> str:
    u = DEFAULTS["user"]
    return f"""\
# Your personal capsule config, created on first run. It applies to every VM you create, under each project's
# Capsulefile, and takes the same settings. `capsule config` shows the combined result.

version: {CONFIG_VERSION}

user: {u["name"]}:{u["uid"]}:{u["gid"]}   # name:uid:gid, copied from you: files in synced folders keep your ownership
packages: [neovim, tig, btop]      # apt
mise:                              # installed globally in each VM (`mise use -g`); name@version, "latest" by default
  - lazygit@latest
  - herdr@latest
  - github:can1357/oh-my-pi@latest # oh-my-pi: installs the `omp` command

# shell: herdr                     # what `capsule ssh` opens; a login shell by default
# dotfiles: ~/dotfiles/install     # your dotbot install script (args ok): its folder is mounted (live), the script runs
# synced_folders:                  # shared with every VM
#   - ~/Docs:/mnt/docs:ro
# network_access: [host:5432]       # VMs reach the internet but not your network or this computer; list exceptions
# tailscale: {{key_file: ~/.config/capsule/tailscale-key, tag: "tag:cust-{{name}}"}}   # or `tailscale: null`
"""


def ensure_config() -> None:
    """First run: write the personal config with your detected user and the defaults."""
    path, old = config_path(), legacy_config_path()
    if path.exists():
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(personal_config())
        print(f"capsule: first run, created your personal config: {path}", file=sys.stderr)
        if old.exists() and old != path:
            warn(f"{old} is from capsule 0.1 and is no longer read: copy what you need from its 'defaults:' to {path}")
    except OSError as e:
        warn(f"could not create {path}: {e}; using built-in defaults")
