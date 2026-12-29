# capsule

A lightweight Vagrant for Incus: one VM per project, described by a `Capsulefile` in the project, with Vagrant's commands. Python package `capsule-vm` (command `capsule`), installed with `uv tool install`. Docs: `README.md` (users, workflow, config reference, risks, first-run checklist) and `CONTRIBUTING.md` (architecture, ADRs, conventions, recipes). Read CONTRIBUTING.md before changing structure.

## Status
Unit-tested, and tried end to end with real VMs on Pop!_OS 24.04 only (list in README, Project status). Tailscale is not verified. Do not claim otherwise. Supported hosts: Debian 13+ and Ubuntu 24.04+ and derivatives (apt); `host.host_os_problem()` warns, never blocks (ADR 15). Only Pop!_OS 24.04 was used by the maintainer. The dev machine may have no Incus (a Mac): flows that call `incus` are tested with a fake `incus` script (see `tests/conftest.py`).

## Commands you will use
```bash
uv sync                                   # set up .venv
uv run pytest -q                          # all tests (about 15 s)
uv run pytest tests/test_config.py -k mise   # one test
uvx ruff check . && uvx ruff format .     # lint + format (CI checks both)
CAPSULE_CONFIG=/tmp/c.yml uv run capsule config   # exercise the CLI; ALWAYS set CAPSULE_CONFIG
uv run --python 3.9 pytest -q             # check the oldest supported Python
uv build                                  # wheel + sdist into dist/
```

## Layout (`src/capsule/`)
`errors` `paths` `defaults` `units` `ui` `typedefs` (leaf modules) -> `config` (load/validate/`resolve(*layers)`) -> `project` (find the Capsulefile), `incus` (CLI wrapper), `ports` (systemd user sockets), `network` (isolation), `cloudinit` (first boot), `scaffold` (generated files) -> `provision` (repeatable, in a running VM) -> `machine` (`Machine`, `target`, `targets`, host access approval) -> `commands/{lifecycle,access,info,snapshots,host,completion}.py` (one `cmd_<name>(args)` per subcommand) -> `cli` (HELP, parser, `run`, `main`). Lower layers never import higher ones. Diagrams and the per-module table are in CONTRIBUTING.md.

Tests: `tests/test_{config,cloudinit,units,cli,machine,network}.py`; fixtures `cfg` (scratch personal config), `project`, `fake_incus` (stateful), `capsule(...)` and `answer(...)` in `conftest.py`.

## Rules of the road
- **Errors:** `die(message, hint)` raises `CapsuleError`; only `cli.main()` prints it and exits 1. Never call `sys.exit` elsewhere. The hint should carry the fix.
- **Follow Vagrant:** when a command or behaviour is in doubt, do what Vagrant does, and list real differences in the README table.
- **One source of truth:** a machine's settings come only from `Project.settings(machine)` (which calls `config.resolve`).
- **State lives in Incus only:** `user.capsule.*` keys on the VM, never a file in the project (ADR 17).
- **The Capsulefile is untrusted:** the VM can edit it. Anything it can open on the host goes through `machine.host_access()` and approval; settings naming host files are in `defaults.PERSONAL` (ADR 18).
- **VMs are isolated:** one network and ACL per project (ADR 21). Exceptions only come from the personal `network_access`.
- **Config format:** `version:` in both files (missing = 2); `config.check_version` + `MIGRATIONS`. Prefer adding optional settings; a breaking change needs `CONFIG_VERSION` bumped and a migration (see CONTRIBUTING.md).
- **Config path:** always `paths.config_path()` (reads `$CAPSULE_CONFIG` each call), never a module-level constant.
- **Prompts** only when `sys.stdin.isatty()`; scripts must not hang. Output via `ui.step/warn/confirm/ask`.
- **Python 3.9+** at runtime (`from __future__ import annotations` is on, so `X | None` in annotations is fine, but not in runtime expressions).
- **Traps:** `cmd_ssh` ends in `os.execvp` (replaces the process; never reach it in a test). The first run writes the personal config. YAML is read with `config.Loader`, because plain SafeLoader reads `80:22` as a base-60 number.
- A new command needs its name in `defaults.COMMANDS`, a subparser in `cli.build_parser`, a line in `cli.HELP` (a test enforces they agree). A new setting needs `DEFAULTS`, `config.layer/resolve`, `scaffold`, the README settings table and a test. Full recipes: CONTRIBUTING.md.

## Principles (changing them needs the maintainer's say-so)
- Simple and ergonomic: instinctive commands, friendly errors with the fix, strict config validation (unknown keys are errors).
- No template/clone flow (cloud-init provisions each VM), no secrets management, no blocking resource guards (warn, do not refuse), no settings outside the Capsulefile and the personal `config.yml`.
- Synced folders are always written in a file: `capsule init` writes `.:/capsule`, nothing is shared implicitly. Only the dotbot folder is added automatically when `dotfiles:` is set. The VM user copies the host user (virtiofs does not remap ids). `capsule acl` only prints the Tailscale policy.
- herdr here is the terminal UI (TUI) from herdr.dev, not a desktop app; it is installed via `mise:`.
- Starter personal config tools: apt `neovim tig btop`; mise `lazygit herdr github:can1357/oh-my-pi` (all global, `mise use -g`).

## Before you finish
Run pytest and ruff; update README.md (keep its Mermaid diagrams valid) and, for design changes, add or amend an ADR in CONTRIBUTING.md. Never put secrets in the repo. Commit only when asked.
