"""Type aliases shared across modules."""

from __future__ import annotations

from typing import Any, TypedDict

# The effective, validated settings of one VM, as returned by `config.resolve` (see CONTRIBUTING.md for the keys).
Settings = dict[str, Any]


class Folder(TypedDict, total=False):
    """One host folder shared into a VM.

    `personal` marks folders that come from your own config.yml rather than the project's Capsulefile;
    `optional` marks the automatic dotfiles folder, which is skipped if missing."""

    source: str
    path: str
    readonly: bool
    personal: bool
    optional: bool


class Port(TypedDict):
    """One port forwarded from the host to a VM."""

    host_ip: str
    host: int
    guest: int
    personal: bool
