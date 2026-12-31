# Contributing to capsule

This is the developer guide: how the code is organised, why it is built this way, and how to make a change. For using capsule, read [README.md](README.md).

## Quick start

```bash
git clone <repository URL> && cd capsule
uv sync                          # creates .venv with the dev tools
uv run pytest                    # unit tests, no Incus needed
uvx ruff check . && uvx ruff format --check .
CAPSULE_CONFIG=/tmp/c.yml uv run capsule config     # try the CLI against a scratch personal config
```

Requirements: [uv](https://docs.astral.sh/uv/). Python 3.9 or newer is supported (CI runs 3.9 and 3.13), so do not use syntax newer than 3.9 at runtime. `from __future__ import annotations` is on in every module, so `int | None` in annotations is fine.

Capsule only really runs on a Linux host with Incus. On a Mac you can edit, test and run everything that does not call `incus` (`init`, `validate`, `config`, `acl`, `help`, `completion`). Everything else is covered by tests that use a fake `incus` executable.

## Architecture

Capsule is one Python package, `src/capsule/`, split by responsibility. Lower layers never import higher ones.

```mermaid
flowchart TD
    cli["cli<br/>help, parsing, entry point"]
    cmds["commands/<br/>lifecycle, access, info,<br/>snapshots, host, completion"]
    mach["machine<br/>a machine and its VM"]
    prov["provision<br/>inside a running VM"]
    ports["ports<br/>forwarding"]
    net["network<br/>isolation"]
    proj["project<br/>find the Capsulefile"]
    scaf["scaffold<br/>files we write"]
    ci["cloudinit<br/>user-data generation"]
    inc["incus<br/>wrapper around the incus CLI"]
    conf["config<br/>load, validate, resolve"]
    leaf["defaults, paths, units, ui,<br/>errors, typedefs"]

    cli --> cmds
    cli --> scaf
    cmds --> mach
    cmds --> scaf
    mach --> prov
    mach --> ports
    mach --> net
    mach --> proj
    mach --> ci
    mach --> inc
    prov --> inc
    prov --> conf
    proj --> conf
    ports --> leaf
    net --> inc
    scaf --> leaf
    inc --> leaf
    conf --> leaf
```

| Module | Responsibility | Talks to the outside world? |
|---|---|---|
| `errors` | `CapsuleError` and `die()`: every user-facing failure | no |
| `paths` | `config_path()` and XDG directories | environment only |
| `defaults` | Built-in defaults and shared constants (`DEFAULTS`, `PERSONAL`, `SIZES`, `COMMANDS`, ...) | no |
| `units` | `size()`, `to_mib()`, `host_mem_mib()` | reads `/proc/meminfo` |
| `ui` | Colours, `step()`, `warn()`, `confirm()`, `ask()` | terminal |
| `typedefs` | `Settings`, `Folder` and `Port` types | no |
| `config` | Read and validate one file or layer, merge layers, `resolve(*layers)` | reads config files |
| `project` | `find_project()`, `Project.settings(machine)`, VM names | reads the Capsulefile |
| `scaffold` | The generated Capsulefile and personal config | writes the personal config |
| `incus` | `incus()` subprocess wrapper, `instances`, `vm_ip`, `as_user`, ... | runs `incus` |
| `cloudinit` | `user_data(settings)`: the cloud-config of the first boot | no |
| `ports` | Forwards as systemd user sockets | runs `systemd-run`, `systemctl --user` |
| `network` | One Incus network per project and its firewall rules | runs `incus`, `ip` |
| `provision` | `provision()`: the repeatable part, plus first-boot checks | runs `incus`, reads key files |
| `machine` | `Machine` (up, halt, reload, rebuild, ...), host access approval, `target()` / `targets()` | runs `incus` |
| `commands/*` | One function per subcommand, `cmd_<name>(args)` | via the modules above |
| `cli` | `HELP`, `build_parser()`, `check_command()`, `run()`, `main()` | argv, exit status |

### One command, from argv to exit status

```mermaid
flowchart TD
    A["capsule up web"] --> B["main()"]
    B --> C["run(argv)"]
    C --> D["check_command<br/>help, version,<br/>unknown command hints"]
    D --> E["build_parser().parse_args"]
    E --> F["ensure_config<br/>first-run personal config"]
    F --> G["preflight<br/>incus installed and reachable?"]
    G --> H["args.fn(args)<br/>cmd_up, cmd_ssh, ..."]
    H --> I{"raised CapsuleError?"}
    I -->|"yes"| J["print message and hint<br/>exit status 1"]
    I -->|"no"| K["exit status 0"]
```

### Which machine a command means

`machine.targets(names)` turns the words on the command line into `Machine` objects; `target(name)` insists on exactly one. A name is first a machine of the nearest Capsulefile, then the name of any VM capsule created. A `Machine` is a machine name, its `Project` (None if the Capsulefile is gone) and the VM as `incus list` reports it (None if not created). They are linked by `user.capsule.root` and `user.capsule.machine` on the VM (ADR 17).

### Effective settings: one place decides

A machine's settings only come from `Project.settings(machine)`, which calls `config.resolve()`. This keeps `capsule config` honest: it prints exactly what `capsule up` will use.

```mermaid
flowchart LR
    A["DEFAULTS<br/>defaults.py"] --> M["merge()"]
    B["config.yml<br/>layer()"] --> M
    C["Capsulefile<br/>layer(base=root)"] --> M
    D["machines.NAME<br/>layer(base=root)"] --> M
    M --> V["validate + normalise<br/>sizes, user ids, VM paths,<br/>dotfiles, mise specs"]
    V --> S["Settings dict"]
```

`layer()` accepts the friendly forms (`ram` for `memory`, `size: small`, folders and ports as strings, `mise` as a mapping) and rejects unknown keys. With `base` set (a Capsulefile) it also rejects `PERSONAL` settings, makes folder sources absolute with links followed, and leaves `personal: False` on folders and ports so that they need approval. `merge()` merges mappings, concatenates the `ADDITIVE` lists, and replaces everything else.

### Bringing a VM up

`Machine.up()` does whatever is missing, so running it again after a failure continues the job.

```mermaid
flowchart TD
    A["up"] --> B{"VM exists?"}
    B -->|"no"| C["adopt: did the<br/>project move?"]
    C -->|"no"| D["approve host access"]
    D --> E["create: incus init,<br/>stamps, folders"]
    B -->|"stopped"| F["approve, then apply:<br/>size, disk, folders"]
    C -->|"yes"| F
    E --> G["boot: incus start"]
    F --> G
    B -->|"running, not provisioned"| H
    G --> H{"provisioned?"}
    H -->|"no"| I["wait for cloud-init,<br/>check ids"]
    H -->|"yes"| J["forward ports"]
    I --> J
    B -->|"running, provisioned"| J
    J -->|"first time, or --provision"| K["provision, stamp"]
    K -->|"a step fails"| L["exit 1, not stamped"]
```

## Architecture decision records

Short records of the decisions that shape the code. If you want to change one, open an issue first and propose a new record that supersedes it.

### ADR 1: One VM per project, on Incus
**Context.** Customer projects must not share ports, services or code unless asked. Containers share a kernel, Docker-only setups give the agent `docker.sock`, Vagrant is heavier, Proxmox replaces the OS, cloud servers you do not own can read your VM memory.
**Decision.** Incus VMs (KVM) on the existing Linux host, reached over Tailscale.
**Consequences.** A real kernel and network stack per project, and two projects can both use port 3000. Costs: RAM and disk per VM, and an Incus install on the host.

### ADR 2: A single CLI configured by one strictly validated YAML file
**Context.** Per-VM CPU, RAM, user, mounts and tools must be configurable without editing code.
**Status.** Superseded by ADR 17; strict validation and the YAML format stay.
**Decision.** `~/.config/capsule.yml` with `defaults:` and `vms:`; unknown keys are errors with a "did you mean" hint; `capsule config <vm>` shows the result. The file is created on first run.
**Consequences.** A typo never silently falls back to a default. New settings need a schema entry in `defaults.py` and validation in `config.py`.

### ADR 3: Python, distributed with uv
**Context.** The tool mostly shells out to `incus`, so raw speed is irrelevant; install and update must be easy. Bash cannot merge and validate YAML sanely.
**Decision.** A Python 3.9+ package (`capsule-vm`, command `capsule`) installed with `uv tool install`, PyYAML as the only dependency.
**Consequences.** One command to install and upgrade, isolated from system Python. A standalone binary would need a rewrite (for example in Go) or PyInstaller; not planned.

### ADR 4: Provision each VM with cloud-init; no template or clone
**Context.** Templates drift, need cleanup (machine-id, host keys, Tailscale state) and a rebuild step.
**Decision.** `images:debian/13/cloud` plus generated cloud-init user-data at every `capsule new`.
**Consequences.** Always current, nothing to maintain; the price is a few minutes per VM. `capsule rebuild` replaces a VM from the config. Since 0.2 cloud-init only sets up the user and base tools; what the config lists is installed by the repeatable `provision` (ADR 19).

### ADR 5: The VM user is a copy of the host user
**Context.** virtiofs does not remap ids, so a different uid or gid gives wrong ownership on every mounted file.
**Decision.** Default the VM user to the host user's name, uid and gid; allow overrides; warn on ids below 1000 and verify the gid after boot.
**Consequences.** Mounted files "just work". Ids in the system range can collide with groups in the image, which is why the warning exists.

### ADR 6: Mounts are opt-in; the dotfiles folder is derived from the script path
**Context.** A mounted folder is writable from inside the VM, so any agent there can change it.
**Status.** Amended by ADR 17: `capsule init` writes `.:/capsule` in the Capsulefile, as a visible line you can delete. There is still no hidden default.
**Decision.** No mounts by default. `dotfiles:` is the path of a dotbot install script; its folder is mounted from the host (nothing is cloned or fetched) and the script runs when the VM is provisioned. No separate folder setting.
**Consequences.** Isolation by default, and dotfile edits on the host show up in the VM at once. 

### ADR 7: Tools come from mise, installed globally
**Context.** One declarative list is easier to review than per-tool installers.
**Decision.** `mise:` entries run as `mise use -g -y <tool>`, one at a time; a failure stops provisioning (ADR 19). herdr itself is installed this way.
**Consequences.** Per-project versions stay in each project's `mise.toml`. If the user's dotfiles symlink mise's config, the tool list is written into the dotfiles repo.

### ADR 8: Tailscale for access; the ACL is printed, never pushed
**Context.** Pushing a policy needs an API token and overwrites the whole tailnet policy.
**Decision.** Each VM joins with its own `tag:cust-<name>`; `capsule acl` prints a fragment generated from the existing VMs for the user to merge by hand.
**Consequences.** Safe by construction, one manual step.

### ADR 9: Failures are exceptions, not `sys.exit`
**Context.** Calling `sys.exit` deep in the code made flows untestable and cleanup awkward (for example "keep the half-built VM").
**Decision.** Everything user-facing raises `CapsuleError(message, hint)` through `die()`. Only `cli.main()` prints it and sets the exit status.
**Consequences.** Tests use `pytest.raises(CapsuleError)`; `boot()` and `rebuild()` can catch, clean up or roll back and re-raise. Messages should carry the fix in the hint.

### ADR 10: `capsule add` edits the config as text
**Status.** Withdrawn with `capsule add` in 0.2 (ADR 17).
**Context.** Round-tripping YAML loses the user's comments, and the starter file is mostly comments. A comment-preserving parser (ruamel.yaml) is a heavy dependency.
**Decision.** Insert a one-line flow entry under `vms:` with line-based logic, validate the result, and roll the file back if it no longer resolves.
**Consequences.** Layout and comments survive. It refuses an inline `vms: {...}` that already has entries and says what to add by hand.

### ADR 11: Warnings, not blocks, for resources
**Decision.** RAM over the host budget, ids in the system range, a missing Tailscale key: warn (and ask in an interactive session). Never refuse, because the user knows their machine.

### ADR 12: Test without Incus
**Decision.** Pure logic (config, cloud-init, add) is unit-tested directly. Flows that call `incus` run against a fake `incus` script put first on `PATH` (see `tests/conftest.py`); tests assert on the recorded calls.
**Consequences.** CI needs no virtualisation. What is not covered is Incus's real behaviour; the README's first-run checklist exists for that.

### ADR 13: No secrets management
**Decision.** capsule stores no secrets. The Tailscale key is read from a file or `$TS_AUTHKEY` and passed to the VM through a mode-0600 temporary file that is deleted afterwards. Agents log in inside each VM.

### ADR 14: The config file is versioned
**Context.** The config format will change, and silently misreading an old or newer file is worse than stopping.
**Decision.** An optional top-level `version:` key (missing means 1). `config.check_version` rejects non-integers, stops with "upgrade capsule" when the file is newer than `CONFIG_VERSION`, and upgrades older files in memory through the `MIGRATIONS` table. The file on disk is never rewritten.
**Consequences.** Format changes are explicit and testable. A breaking change means: bump `CONFIG_VERSION`, add a migration, test it, and mention it in the release notes.

### ADR 15: Host support is Debian 13+ and Ubuntu 24.04+ (apt), checked with a warning
**Context.** Only those releases package `incus` and `virtiofsd` in their own repositories; the VM image is Debian 13 whatever the host.
**Decision.** `host.host_os_problem()` reads `/etc/os-release`; derivatives (`ID_LIKE` debian/ubuntu) pass without a version check. `setup` and `doctor` warn on anything else and carry on.
**Consequences.** Other distributions are not blocked but not supported (setup is apt-only). Real hosts remain untested except Pop!_OS 24.04.

### ADR 16: Docker on the host is made to leave VM traffic alone, not refused
**Context.** When Docker enables IP forwarding it sets the iptables FORWARD policy to DROP, which silently cuts the Incus bridge off. Manual `DOCKER-USER` rules work but vanish when Docker restarts, and asking people to remove Docker is a big ask.
**Decision.** Rely on Docker's own `ip-forward-no-drop` option (Docker 28+), the fix both Docker's and Incus's docs name. `capsule setup` asks, merges `"ip-forward-no-drop": true` into `/etc/docker/daemon.json` (other keys kept, backup in `daemon.json.capsule-bak`, invalid JSON left alone) and restarts Docker; without a terminal it only prints the fix. `doctor` checks the file. Docker older than 28 gets a warning (upgrade, or enable forwarding by sysctl before Docker starts), never a block (ADR 11). The version is read with `dockerd --version`, which needs no daemon access.
**Consequences.** The option does not undo a DROP policy that is already in place, so `setup` also sets the FORWARD policy to ACCEPT, unless ufw is enabled (seen on Pop!_OS 24.04 with Docker 29). `up` probes for internet access before waiting for cloud-init. One persistent, self-explaining setting instead of iptables rules. The FORWARD policy stays ACCEPT, as on a host without Docker. `doctor` reads the config, not live iptables (that needs root), so a Docker not restarted since the edit is not detected.

### ADR 17: Vagrant's workflow, a Capsulefile per project, and state only in Incus
**Context.** The goal is a lightweight Vagrant. One central file listing VMs does not travel with the project, and its commands had to be learned. Vagrant keeps its link to the VM in `.vagrant/`.
**Decision.** Reuse Vagrant's command names and meaning wherever Incus can honour them. Each project has a `Capsulefile` (strict YAML, not a Ruby-like language), found by walking up; personal preferences go in `~/.config/capsule/config.yml`, like Vagrant's user-level Vagrantfile. The link to the VM is stored on the VM (`user.capsule.root`, `.machine`, `.provisioned`). There is no local state folder. The 0.1 format is not read.
**Consequences.** A local id could be edited from inside the VM through the synced folder and point `destroy` at another project; copies of a project would share a VM; and an index for `global-status` could go stale. None of these can happen here, and every git worktree gets its own VM. The costs: a moved folder needs a question (`Machine.adopt`), and Incus restores the keys with a snapshot, so `snapshot restore` writes them back.

### ADR 18: A Capsulefile is not trusted with the host
**Context.** The Capsulefile is in a folder the VM can write to, and agents run in the VM. An edited Capsulefile could ask for `~:/host` and get it on the next `reload`.
**Decision.** `user`, `dotfiles`, `tailscale` (which name host files) and `network_access` are refused in a Capsulefile. Folders whose real path is outside the project, and all forwarded ports, are listed and need a yes, or `--yes`. What was agreed is stored on the VM (`user.capsule.approved`), out of the VM's reach. The same entries in the personal config need no approval.
**Consequences.** One question on the first `up` of a project that forwards ports. `up` on a stopped VM applies the config, as `reload` does, so the check always runs before capsule starts a VM. A plain `incus start`, or Incus restarting VMs after a reboot, skips it (see the README's security section).

### ADR 19: Provisioning is repeatable
**Context.** cloud-init runs once, so adding a package meant a rebuild.
**Decision.** cloud-init sets up the user and base tools. `provision()` installs `packages`, dotfiles, `mise` and `run`, on the first `up` and then on request. Its commands run through `su -l`, so they have the user's groups (docker). Like Vagrant, it stops at the first step that fails: the command exits 1, the VM stays up, and a first `up` is not marked provisioned, so `up` or `provision` does it again. Ports are forwarded before it, so a failure does not close them. `rebuild` puts the old VM back.
**Consequences.** `run:` commands should be safe to repeat. Removing an entry uninstalls nothing.

### ADR 20: Ports are forwarded by systemd user sockets, not by Incus proxies
**Context.** Incus proxy devices support only NAT mode for VMs. That needs a fixed address on Incus 6.0 and does not cover the host's `127.0.0.1`. The 0.1 `open --forward` used a non-NAT proxy, which Incus refuses for a VM.
**Decision.** One transient unit per port, `capsule_<vm>_<port>`, made with `systemd-run --user` and `systemd-socket-proxyd`. `up` and `reload` recreate them; `halt` and `destroy` stop them.
**Consequences.** No root and no LAN exposure by default. A taken port fails when the unit is created, so it can be reported. Host ports below 1024 do not work, and forwards end with the login session.

### ADR 21: One firewalled network per project
**Context.** On the shared bridge `incusbr0` a VM could reach every other VM, services on the host and the local network, although the README said otherwise. The Tailscale policy does not cover that path. Agents run in the VMs.
**Decision.** Each project gets a bridge, `cap-<hash of its folder>`, and an Incus network ACL of the same name: out to public IPv4 addresses and the personal `network_access` entries, in from the host only. `Machine.connect` applies both on creation and on `reload`, so older VMs move over; networks no VM uses are deleted. A bridge per project is needed because Incus 6.0 filters only at the edge of a bridge. Private ranges are left out of the allowed ones, not rejected, because Incus applies reject rules before allow rules, which would defeat the exceptions.
**Consequences.** No sudo: `incus-admin` may manage networks. DNS, DHCP and ping to the gateway cannot be blocked. The host's public addresses are read when the rules are written, so they are only refreshed by `reload`. IPv6 is off on these networks. With ufw enabled, the user must allow the `cap+` interfaces. Exceptions apply to all VMs.

### ADR 22: SSH through `incus exec`, with one server per connection
**Context.** `ssh-config` only worked with Tailscale, but `scp`, `rsync` and editors need real SSH.
**Decision.** `ssh-config` prints a `Host` block whose `ProxyCommand` runs `sshd -i` in the VM through `incus exec`. All server options are on that command line (`-f /dev/null`). The accepted key is passed with `AuthorizedKeysCommand=/bin/echo <key>`. capsule creates one key pair, `~/.config/capsule/ssh_key`, the first time.
**Consequences.** Nothing listens in the VM and no key is kept in sync there. The VM only needs `openssh-server`, a base package whose service is masked before it is installed; `provision` installs it in older VMs. Whoever can use the block already controls the VM through Incus, so the key grants nothing new, and checking host keys would add nothing: Incus decides which VM answers. The block turns agent and X11 forwarding off on the client, because a VM's root could replace its sshd. The key is the only file capsule creates besides the personal config; losing it only means printing the block again. Works from the host only; other devices use Tailscale SSH.

## Development process

```mermaid
flowchart LR
    A["Open or pick an issue"] --> B["Branch from main"]
    B --> C["Change code + tests<br/>+ README / this file"]
    C --> D["uv run pytest<br/>uvx ruff check . && uvx ruff format ."]
    D --> E{"green?"}
    E -->|"no"| C
    E -->|"yes"| F["Pull request<br/>CI runs 3.9 and 3.13"]
    F --> G["Review and merge"]
    G --> H["Tag vX.Y.Z"]
```

### Conventions

- **Style:** `ruff format` (line length 120) and `ruff check` with the rules in `pyproject.toml` (pycodestyle, pyflakes, isort, pyupgrade, bugbear, simplify, comprehensions, pytest style). CI-equivalent locally: `uvx ruff check . && uvx ruff format --check .`.
- **Layout:** a function belongs to the lowest module that can host it. Commands are thin: parse arguments, call the lower layers, print. Business logic does not live in `commands/`.
- **Errors:** raise `die("what went wrong", "how to fix it")`. Never call `sys.exit` outside `cli.main()`. Never print a traceback for a user mistake.
- **Output:** use `step()`, `warn()`, `confirm()`, `ask()` from `ui`. Print results to stdout and problems to stderr. Interactive prompts only when `sys.stdin.isatty()`, so scripts never hang.
- **Typing:** annotate new functions; `Settings` and `Mount` live in `typedefs`.
- **Docs:** user-visible behaviour goes in README.md (keep its Mermaid diagrams valid), design choices in an ADR above.
- **Commits:** imperative subject line, one logical change each. Tests with the change.

### Recipes

**Add a command**

1. Write `cmd_<name>(args)` in the matching `commands/` module (or a new one).
2. Add the name to `COMMANDS` in `defaults.py`, register the subparser in `cli.build_parser()`, add a line to `HELP`. `test_every_command_name_is_a_subcommand_and_vice_versa` fails until all three agree.
3. If it needs no Incus, add it to `NO_INCUS_NEEDED` in `cli.py`; if it must not create the config file, to `NO_CONFIG_FILE`.
4. Add a test, and a row in the README command reference. Take machines from `target()` or `targets()`, never look VMs up by hand.

**Add a setting**

1. Add the key and its default to `DEFAULTS` in `defaults.py` (add it to `ADDITIVE` if lists should add up, and to `PERSONAL` if it names host files or describes the user).
2. Accept shorthands in `config.layer()` and validate in `config.resolve()`.
3. Use it where needed (`cloudinit.user_data`, `provision.provision`, `Machine.apply` if `reload` should change it). If it opens something on the host, add it to `machine.host_access()`.
4. Add it to `scaffold.capsulefile()` or `personal_config()` as a commented hint, to the README settings table, and to `tests/test_config.py`.

**Change what a VM gets at first boot**

Edit `cloudinit.user_data()` (apt packages, base tools, files). Anything the config lists belongs in `provision.provision()` instead, so that `capsule provision` can repeat it.

**Change the config format (rare)**

Prefer adding an optional setting, which needs no version change. For a breaking change: bump `CONFIG_VERSION` in `defaults.py`, add `{old_version: migrate_function}` to `MIGRATIONS` in `config.py` (it receives and returns the raw config dict without the `version` key), update `scaffold` and the README, and test the migration (see `test_older_formats_are_migrated_in_memory`).

### Testing

| Kind | Where | Notes |
|---|---|---|
| Config, projects, cloud-init, units | `tests/test_config.py`, `test_cloudinit.py`, `test_units.py` | Pure functions; the `cfg` fixture is a scratch personal config, `project` a scratch project folder |
| CLI wiring, host checks | `tests/test_cli.py` | Parser, command list and help stay in sync; errors become message, hint and exit status 1 |
| Whole commands | `tests/test_machine.py` | Runs command lines against a fake `incus` that keeps VMs in a JSON file, and fake systemd tools |

Two traps when testing: `cmd_ssh` ends with `os.execvp`, which would replace the test process (stop earlier, or monkeypatch `os.execvp`); and the first run writes a personal config, so always set `CAPSULE_CONFIG` when trying the CLI by hand (tests use a scratch home).

### Releasing

1. Update `version` in `pyproject.toml` and note the changes in the pull request description.
2. Merge, then tag `vX.Y.Z` on `main`.
3. `uv build` produces `dist/*.whl` and `dist/*.tar.gz`. Publish with `uv publish` once a package index is chosen; until then users install from git with `uv tool install git+<repository URL>`.

## Reporting problems

Include `capsule --help`'s version of the problem: your command, the message with its hint, your host OS and Incus version (`incus --version`), and the relevant part of `capsule config` (remove anything private).

## License

By contributing you agree that your work is released under the [MIT License](LICENSE).
