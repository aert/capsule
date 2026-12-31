"""Where capsule keeps its files (XDG base directories)."""

from __future__ import annotations

import os
from pathlib import Path


def xdg_config() -> Path:
    """`$XDG_CONFIG_HOME`, or `~/.config` when it is not set."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def config_path() -> Path:
    """Your personal config: `$CAPSULE_CONFIG`, else `$XDG_CONFIG_HOME/capsule/config.yml`. Read on every call, so tests can change it."""
    override = os.environ.get("CAPSULE_CONFIG")
    return Path(override).expanduser() if override else xdg_config() / "capsule" / "config.yml"


def ssh_key_path() -> Path:
    """The private key `capsule ssh-config` creates. The VMs only ever see its public half."""
    return xdg_config() / "capsule" / "ssh_key"


def legacy_config_path() -> Path:
    """Where capsule 0.1 kept its single config file. Never read, only mentioned."""
    return xdg_config() / "capsule.yml"
