"""Built-in defaults and the constants the rest of capsule agrees on."""

from __future__ import annotations

import getpass
import os
import re

from capsule.paths import xdg_config

# Built-in defaults. The personal config.yml overrides them, then the Capsulefile, then `machines.<name>:` in it.
# Mappings merge key by key; the lists in ADDITIVE add up; other settings replace.
# "~" and $VARS in host paths (synced folder source, dotfiles script, key_file) mean the host; in VM paths "~" means
# the VM user's home.
DEFAULTS = {
    "box": "images:debian/13/cloud",  # the Incus image a VM is created from
    "cpu": 4,
    "memory": "8GiB",
    "disk": "40GiB",
    "user": {
        "name": getpass.getuser(),
        "uid": os.getuid(),
        "gid": os.getgid(),
    },  # your host user: virtiofs does not remap ids
    "synced_folders": [],  # `capsule init` writes ".:/capsule"
    "forwarded_ports": [],  # host:guest, on the host's localhost
    "network_access": [],  # private addresses VMs may reach: 192.168.1.20, 10.0.0.0/24:443, host:5432
    # Path of your dotbot install script on the host (arguments allowed). Its folder is found from the script's
    # location, mounted into the VM (kept, so host changes show up live) and the script runs there. null = none.
    "dotfiles": None,
    "tailscale": {
        "key_file": str(xdg_config() / "capsule" / "tailscale-key"),
        "tag": "tag:cust-{name}",
    },  # null to skip
    "shell": None,  # what `capsule ssh` runs; null = a login shell
    "packages": [],  # extra apt packages, added to the built-in list
    "mise": [],  # tools installed with mise: "lazygit@latest", "node@22", "github:owner/repo@1"
    "run": [],  # shell commands run as the VM user, last, each time the VM is provisioned
}


ADDITIVE = ("synced_folders", "forwarded_ports", "network_access", "packages", "mise", "run")


# Settings a Capsulefile may not contain. They describe you or reach into your home, and an agent in the VM can edit
# the Capsulefile through the synced folder (ADR 18).
PERSONAL = ("user", "dotfiles", "tailscale", "network_access")


SIZES = {"small": (2, "4GiB"), "medium": (4, "8GiB"), "large": (8, "16GiB")}


ALIASES = {"ram": "memory", "cpus": "cpu", "mem": "memory"}


FOLDER_KEYS = {"source", "path", "readonly"}
PORT_KEYS = {"guest", "host", "host_ip"}


PACKAGES = [
    "git",
    "sudo",
    "docker.io",
    "build-essential",
    "curl",
    "jq",
    "nodejs",
    "npm",
    "ca-certificates",
    "openssh-server",
]


CAPSULEFILE = "Capsulefile"
DEFAULT_MACHINE = "default"  # the machine of a Capsulefile without `machines:`
MACHINE_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?")


RESERVE_MIB = 4096  # RAM kept free for the host
CONFIG_VERSION = 2  # the format of Capsulefile and config.yml; see config.check_version


COMMANDS = [
    "init",
    "up",
    "ssh",
    "halt",
    "reload",
    "provision",
    "suspend",
    "resume",
    "destroy",
    "rebuild",
    "status",
    "global-status",
    "snapshot",
    "port",
    "ssh-config",
    "validate",
    "config",
    "setup",
    "doctor",
    "acl",
    "completion",
    "help",
]


# Commands of capsule 0.1 and what replaced them: used only to word the "unknown command" hint.
RENAMED = {
    "new": "init, then capsule up",
    "add": "init",
    "shell": "ssh",
    "ls": "global-status",
    "open": "port",
    "start": "up",
    "stop": "halt",
    "restart": "reload",
    "snap": "snapshot save",
    "snaps": "snapshot list",
    "restore": "snapshot restore",
    "rm": "destroy",
}
