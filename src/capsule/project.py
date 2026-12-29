"""Projects: finding the Capsulefile, and the machines it defines."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from capsule.config import layer, load_file, resolve
from capsule.defaults import CAPSULEFILE, DEFAULT_MACHINE, MACHINE_RE
from capsule.errors import die
from capsule.typedefs import Settings


@dataclass(frozen=True)
class Project:
    """One folder with a Capsulefile. `machines` maps each machine name to its own validated settings layer."""

    root: Path
    shared: dict[str, Any]
    machines: dict[str, dict[str, Any]]

    @property
    def file(self) -> Path:
        return self.root / CAPSULEFILE

    def settings(self, machine: str, user_name: str | None = None) -> Settings:
        return resolve(self.shared, self.machines[machine], user_name=user_name)

    def instance_name(self, machine: str, taken: set[str]) -> str:
        """A name for a new VM: the folder's, plus the machine's if named, plus a suffix if another VM has it."""
        slug = re.sub(r"[^a-z0-9]+", "-", self.root.name.lower())[:28].strip("-") or "capsule"
        if slug[0].isdigit():  # Incus names start with a letter
            slug = f"vm-{slug}"
        name = slug if machine == DEFAULT_MACHINE else f"{slug}-{machine}"
        if name not in taken:
            return name
        return f"{name[:56]}-{hashlib.sha256(f'{self.root}:{machine}'.encode()).hexdigest()[:6]}"


def load_project(root: Path) -> Project:
    root = root.resolve()
    data = load_file(root / CAPSULEFILE)
    machines = data.pop("machines", None)
    shared = layer(data, CAPSULEFILE, root)
    if machines is None:
        return Project(root, shared, {DEFAULT_MACHINE: {}})
    if not isinstance(machines, dict) or not machines:
        die(f"{CAPSULEFILE}: 'machines' must map machine names to settings", "for example: machines: {web: {}, db: {}}")
    for name in machines:
        if not isinstance(name, str) or not MACHINE_RE.fullmatch(name):
            die(f"{CAPSULEFILE}: invalid machine name {name!r}", "use lowercase letters, digits and dashes")
    return Project(root, shared, {n: layer(d, f"{CAPSULEFILE}.machines.{n}", root) for n, d in machines.items()})


def find_project(start: Path | None = None) -> Project | None:
    """The project of the current folder: the nearest Capsulefile here or above, like Vagrant."""
    start = (start or Path.cwd()).resolve()
    for folder in (start, *start.parents):
        if (folder / CAPSULEFILE).is_file():
            return load_project(folder)
    return None
