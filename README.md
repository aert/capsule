# capsule

**A lightweight Vagrant for Incus: one VM per project, described by a `Capsulefile`.**

![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)
![Platform: Linux](https://img.shields.io/badge/platform-Linux-lightgrey.svg)

`capsule` gives each project its own isolated [Incus](https://linuxcontainers.org/incus/) virtual machine on a Linux machine you own. If you know `vagrant up`, `vagrant ssh` and `vagrant destroy`, you know capsule. You can also reach the VMs from your other devices over [Tailscale](https://tailscale.com), and run AI coding agents inside a VM instead of on your host.

```console
$ cd ~/code/acme
$ capsule init           # writes a Capsulefile
$ capsule up             # builds and starts the VM
$ capsule ssh            # opens a shell in it, in /capsule (this folder)
```

> **Status: early (0.2).** Tried end to end on one real host (Pop!_OS 24.04); Tailscale is the main part not verified yet. See [Project status](#project-status). Issues and pull requests are welcome.

## Contents

- [Why capsule](#why-capsule) · [Features](#features) · [How it works](#how-it-works)
- [Requirements](#requirements) · [Installation](#installation) · [Quick start](#quick-start)
- [Usage](#usage): [the Capsulefile](#the-capsulefile) · [everyday commands](#everyday-commands) · [folders](#synced-folders) · [ports](#ports-and-networking) · [snapshots and rebuilds](#snapshots-and-rebuilds) · [AI agents](#working-with-ai-agents)
- [Coming from Vagrant](#coming-from-vagrant) · [Coming from capsule 0.1](#coming-from-capsule-01)
- [Configuration](#configuration) · [Command reference](#command-reference) · [Troubleshooting](#troubleshooting)
- [Security model](#security-model-and-limitations) · [Updating and uninstalling](#updating-and-uninstalling)
- [Project status](#project-status) · [Contributing](#contributing) · [License](#license)

## Why capsule

When you juggle several customer projects on one machine, shared ports, shared tooling and shared credentials get messy, and an AI agent with a shell on your host can touch everything. Containers share a kernel, Docker-only setups hand out `docker.sock`, and Vagrant brings Ruby, plugins, a provider and prebuilt boxes to look after.

capsule keeps Vagrant's workflow and drops the rest: a small YAML file in the project, KVM through Incus, and an ordinary cloud image provisioned on the spot. Each VM has its own kernel and network stack. Two projects can both run a dev server on port 3000. VMs of different projects cannot reach each other.

## Features

- **Vagrant's commands:** `init`, `up`, `ssh`, `halt`, `reload`, `provision`, `suspend`, `destroy`, `status`, `global-status`, `snapshot`. They act on the nearest `Capsulefile`, from any subfolder.
- **One committed file per project:** size, disk, synced folders, forwarded ports, apt packages, [mise](https://mise.jdx.dev) tools and shell commands. Strict validation, with "did you mean" hints.
- **Nothing else in your project:** there is no `.vagrant/` equivalent. Incus remembers which VM belongs to which folder.
- **Your own preferences stay yours:** dotfiles, tools, user and Tailscale live in a personal config that applies to every VM.
- **A Capsulefile cannot quietly reach out:** a folder outside the project or a new port has to be approved by you first.
- **Isolated by default:** a project's VMs reach each other and the internet, but not other projects, your computer or your local network, unless you list an exception.
- **Several machines** per project (`machines:`), and a separate VM per git worktree.
- **A safety net:** snapshots, `rebuild` that keeps the old VM, and `doctor`, which prints the fix for every problem.

## How it works

```mermaid
flowchart LR
    subgraph host["Linux host"]
        file["~/code/acme<br/>Capsulefile"]
        mine["~/.config/capsule/config.yml<br/>your preferences"]
        cap["capsule"]
        subgraph incus["Incus (KVM)"]
            vm1["VM acme"]
            vm2["VM globex"]
        end
    end
    subgraph tailnet["Your tailnet (optional)"]
        dev["Your other devices"]
    end
    file --> cap
    mine --> cap
    cap -->|"creates and manages"| vm1
    cap --> vm2
    file -.->|"folder synced to /capsule"| vm1
    dev -->|"ssh, http"| vm1
```

`capsule` is a thin layer over the `incus` command line. The life of a VM:

```mermaid
flowchart LR
    A["capsule init"] --> B["capsule up"]
    B --> C["capsule ssh"]
    C -->|"edit the Capsulefile"| D["capsule reload<br/>or provision"]
    D --> C
    C -->|"done for today"| E["capsule halt"]
    E --> B
    C -->|"before risky work"| F["capsule snapshot save"]
    F --> C
    C -->|"project done"| G["capsule destroy"]
```

## Requirements

- A Linux host with hardware virtualisation (`kvm-ok` passes; enable VT-x/AMD-V in the firmware). Supported hosts: Debian 13+ and Ubuntu 24.04+, and derivatives (Pop!_OS, Mint, ...), all through apt. Developed on Pop!_OS 24.04; the other hosts are untested. `capsule setup` and `capsule doctor` warn on anything else but do not refuse. `sudo` must be installed (Debian's installer skips it when you set a root password).
- [uv](https://docs.astral.sh/uv/), which installs capsule and its one dependency (PyYAML) in an isolated environment. Python 3.9 or newer.
- Docker on the host is fine from Docker 28 on, once `capsule setup` has set `ip-forward-no-drop` (see below). Older Docker cuts the VMs off the network: upgrade it. Docker inside VMs always works.
- A Tailscale account, with Tailscale on the host and on the devices you connect from. Optional: capsule works without it, VMs are then reachable only from the host, with `capsule ssh` or [`ssh`](#ssh-scp-and-editors).
- systemd on the host, for `forwarded_ports`.
- About 40 GB of free disk per VM (the default; `disk:` changes it) and RAM for the VMs you run at once.
- Your user's uid and gid become the VM user's, so files in synced folders keep your ownership (virtiofs does not remap ids). Nothing to configure unless you want a different name.

## Installation

```bash
git clone <repository URL> && cd capsule
uv tool install .                # puts `capsule` on your PATH; later: uv tool upgrade capsule-vm
```

Once published you will be able to install straight from git: `uv tool install git+<repository URL>`.

**Set up the host (once).** `capsule setup` checks KVM, installs `incus`, `virtiofsd` and QEMU, adds you to the `incus-admin` group, and creates the storage pool `default` and the bridge `incusbr0` (10.77.0.0/24). It uses sudo and is safe to re-run. Then **log out and in** so the group applies, and check that `incus list` works without sudo. If Docker is installed, setup offers to add `"ip-forward-no-drop": true` to `/etc/docker/daemon.json` (keeping your other settings, with a backup in `daemon.json.capsule-bak`) and restart Docker. Without it Docker sets the iptables FORWARD policy to DROP, which cuts the VMs off. Restarting Docker stops running containers unless `live-restore` is on. Run non-interactively, setup only prints the fix.

**Connect Tailscale (once, optional but recommended).** Without it, `capsule up` still creates VMs but does not put them on your tailnet.

```mermaid
sequenceDiagram
    actor You
    participant C as capsule
    participant TS as Tailscale admin console
    You->>C: capsule acl
    C-->>You: policy fragment for your VMs
    You->>TS: merge it into the tailnet policy (by hand)
    You->>TS: create an OAuth client allowed to apply tag:cust-*
    You->>C: save the secret in ~/.config/capsule/tailscale-key (mode 600)
    Note over C,TS: capsule up now joins each VM as tag:cust-NAME
```

1. **ACL.** `capsule acl` prints a policy fragment for your existing VMs and the current project. Merge it into your tailnet policy by hand; never paste it over your policy. It lets your own devices reach every VM (`acls`), lets members log in to them with Tailscale SSH as the VM user (`ssh`; OpenSSH is disabled in the VMs), lets you apply each `tag:cust-<name>` (`tagOwners`, not needed with an OAuth client allowed to apply `tag:cust-*`), and gives no rule that lets a `tag:cust-*` node reach anything, so VMs cannot reach each other or your devices *over Tailscale* (each project's own network blocks the local route: see [What a VM can reach](#what-a-vm-can-reach)). Add `tcp:<port>` destinations if you restrict ports, and run `capsule acl` again when you add VMs. capsule only prints the policy: pushing it would need an API token and overwrite your whole policy.
2. **Key.** Each VM joins with its own tag, so use an **OAuth client** allowed to apply `tag:cust-*` (a plain auth key can only apply the tags it was created with). Save its secret to `~/.config/capsule/tailscale-key` (mode 600) or export `$TS_AUTHKEY`.

**Optional: tab completion.** Add `eval "$(capsule completion)"` to `~/.bashrc`, or to `~/.zshrc` after `compinit` (`capsule completion zsh` forces the shell).

## Quick start

```bash
capsule doctor           # checks the host and config, and prints the fix for every problem
cd ~/code/acme
capsule init             # writes a commented Capsulefile; edit it if you like
capsule up               # builds the VM, a few minutes the first time
capsule ssh              # you are in /capsule, which is ~/code/acme
```

The first command that needs it also writes your personal config to `~/.config/capsule/config.yml` (see [Configuration](#configuration)).

## Usage

### The Capsulefile

`capsule init` creates one file and nothing else:

```
acme/
├── Capsulefile      # commit it
└── ... your project
```

```yaml
version: 2
box: images:debian/13/cloud
size: medium                  # or cpu: and ram:
synced_folders:
  - .:/capsule                # delete the line to share nothing
forwarded_ports:
  - 3000:3000                 # host:vm
packages: [postgresql-client]
mise: [node@22]
run:
  - cd /capsule && npm ci
```

Every command looks for the nearest Capsulefile in the current folder and above it. The VM is named after the folder (`acme`); if another VM already has that name, a short suffix is added.

**Several machines.** Each entry starts from the settings above it. `up`, `halt`, `reload`, `provision`, `suspend`, `resume`, `destroy` and `status` act on all of them unless you name some; `ssh`, `port`, `snapshot` and `rebuild` need a name.

```yaml
size: small
machines:
  web: {forwarded_ports: [3000:3000]}
  db: {packages: [postgresql]}
```

### Everyday commands

```bash
capsule up                  # create the VM if needed, start it, apply Capsulefile changes
capsule ssh                 # a login shell in the project folder (or your `shell:`, such as herdr)
capsule ssh -c "npm test"   # one command; its exit status is passed on
capsule reload              # restart with the current Capsulefile: size, disk, folders, ports
capsule provision           # install packages, mise tools and dotfiles, and run `run:` again
capsule halt                # stop
capsule status              # this project's VMs
capsule global-status       # every VM; the names work from any folder: capsule ssh acme
capsule destroy             # delete the VM and its data (asks; -f skips)
```

What the first `up` does:

```mermaid
sequenceDiagram
    actor You
    participant C as capsule
    participant I as Incus
    participant V as VM
    You->>C: capsule up
    C->>C: merge and validate the settings
    C->>You: ask about folders outside the project, and ports
    C->>I: create the VM (size, disk, cloud-init, folders)
    I->>V: start
    V->>V: cloud-init: your user, docker, node, mise, Claude Code, Tailscale
    C->>V: packages, dotfiles, mise tools, run: commands
    C->>V: join Tailscale, if you have a key
    C-->>You: ready, ports forwarded
```

Provisioning runs once. Later `up`s only start the VM, unless you add `--provision` (also on `reload`). Since `run:` commands can run again, write them so that repeating them is safe.

Provisioning stops at the first step that fails (a package, dotfiles, a tool, a `run:` command or joining Tailscale), and the command exits with status 1. The VM stays up, so you can look inside with `capsule ssh`; fix the cause, then `capsule provision`. If a command may fail without harm, write `command || true`. If the first `up` fails or you interrupt it, the VM is kept and the next `up` provisions it again from the start; if cloud-init itself failed, `capsule destroy` and start over.

`suspend` pauses the VM but keeps its RAM in use. Use `halt` to free it.

**What is inside a VM**

| Part | Installed by | Repeated by `provision` |
|---|---|---|
| User, docker, node, devcontainers CLI, mise, Claude Code, Tailscale, OpenSSH server (service off) | cloud-init, at first boot | no |
| `packages:` | apt | yes |
| Dotfiles | your dotbot folder, synced from the host, and its install script | yes |
| `mise:` tools | `mise use -g`, global for the VM user. A project's own `mise.toml` overrides them | yes |
| `run:` commands | a login shell of the VM user, last | yes |

### Synced folders

`synced_folders` entries are `host:vm[:ro]`. Relative host paths start at the Capsulefile. They are live (virtiofs) and **writable from the VM** unless you add `:ro`.

**Access outside the project is approved by you.** The Capsulefile is itself in a synced folder, so something running in the VM can edit it. Before capsule shares a folder outside the project or forwards a port that a Capsulefile asks for, it lists them and asks. Your answer is remembered on the VM, so you are only asked again when something is added. Links are followed first, so a link inside the project does not hide its target. In scripts, `--yes` accepts. Folders and ports in your personal config are not asked about.

**Moving a project.** The VM is tied to the folder's path. If you move or rename the folder, the next `capsule up` in a terminal offers to link the old VM to it. A copy of a project gets its own VM.

**Dotfiles.** `dotfiles`, in your personal config, is the host path of your dotbot install script, for example `~/dotfiles/install` (arguments may follow). Its folder is synced into the VM and the script runs from inside it, so editing your dotfiles on the host changes the VM at once. If the folder or script does not exist, capsule warns and skips it. If your dotfiles manage mise's global config through a symlink, `mise use -g` in a VM writes into your dotfiles repo.

### SSH, scp and editors

`capsule ssh` needs no setup. For tools that speak SSH (`scp`, `rsync`, `sshfs`, VS Code Remote, JetBrains Gateway), add the VM to your SSH config once, **above** any `Host *` block, then use its name:

```bash
capsule ssh-config >> ~/.ssh/config
ssh acme
scp report.pdf acme:
rsync -a data/ acme:data/       # needs rsync on both sides: packages: [rsync]
ssh -L 3000:localhost:3000 acme # reaches servers that listen on 127.0.0.1 in the VM
```

This works from this computer only, without Tailscale. Each connection goes through `incus exec` and starts its own SSH server in the VM, so no port is open. capsule creates one key for all your VMs, `~/.config/capsule/ssh_key`; its private half never enters a VM. The block still works after `reload` and `rebuild`. Delete it when you destroy the VM. The VM must be running. One made before this feature needs `capsule provision` once, which installs the SSH server.

Unlike `capsule ssh`, `ssh acme` starts in the home folder, and `ssh acme <command>` does not load the login profile, so mise tools need `ssh acme "bash -lc '<command>'"`. Your ssh-agent is not forwarded. Editors that connect over SSH trust the server to some degree: with VS Code Remote, a compromised VM may be able to run code on your computer.

### Ports and networking

Servers in the VM must listen on `0.0.0.0`, not `127.0.0.1`.

| Need | How |
|---|---|
| `localhost:3000` on the host | `forwarded_ports: [3000:3000]`, then `capsule reload`. `capsule port` lists them |
| From the host without forwarding | the VM's address, shown by `capsule status` |
| From your other devices | `http://acme:3000` over Tailscale, or `ssh -L 3000:localhost:3000 acme` |
| On the host's LAN | `forwarded_ports: ["0.0.0.0:3000:3000"]`. Avoid it: everyone on the network can connect |
| HTTPS or a public URL | in the VM: `tailscale serve --bg 3000`, or `tailscale funnel 3000` (needs the `funnel` attribute in the ACL) |

Forwards listen on `127.0.0.1` unless you give an address, and use systemd user sockets. They need no root, so host ports below 1024 do not work. They last as long as your login session: after a reboot or a full logout, `capsule up` opens them again. A port that is already in use only gives a warning.

#### What a VM can reach

Each project gets its own network, with firewall rules on it:

| From a VM to | |
|---|---|
| The internet (public IPv4 addresses) | yes |
| Other machines of the same project | yes; by name too, for example `acme-db` |
| VMs of other projects | no |
| Your computer, your local network, other private addresses, your tailnet through your computer | no, except DNS, DHCP and ping to the VM's gateway |

Your computer can always connect to a VM; other devices only through Tailscale or a forwarded port. If VMs need something private, list it in your **personal** config, then `capsule reload`:

```yaml
network_access:
  - 192.168.1.20          # a NAS, all ports
  - 10.0.0.0/24:443       # one port of a range
  - host:5432             # this computer; the service must listen on all addresses
```

An exception applies to all your VMs. In the VM, this computer is the default gateway (`ip route`). A Capsulefile cannot add exceptions.

### Snapshots and rebuilds

```bash
capsule snapshot save before-upgrade
capsule snapshot list
capsule snapshot restore before-upgrade    # asks first
capsule snapshot delete before-upgrade
capsule rebuild                            # start over from the Capsulefile
```

In a project with several machines, put the machine first: `capsule snapshot save web before-upgrade`. Snapshots cover the VM's disk and settings, not synced folders (use git for those). They live on the same disk as the VM, so they are not backups: `incus export acme acme.tar.gz` makes one.

`rebuild` creates a fresh VM and keeps the old one, stopped, as `acme-prev`. If it fails, including a provisioning step, the new VM is deleted and the old one is put back. You need it to change `box` or `user`, or to shrink the disk; `reload` and `provision` handle everything else. Removing a package or a tool from the file does not uninstall it.

**Capacity.** Each VM has a fixed RAM ceiling (8 GiB for `medium`). capsule warns when running VMs would exceed host RAM minus 4 GiB; nothing blocks.

### Working with AI agents

Claude Code is preinstalled in every VM. Log in once per VM (`claude`), and run agents there, never on the host.

```mermaid
flowchart LR
    A["capsule snapshot save pre-ai"] --> B["capsule ssh<br/>run the agent"]
    B --> C{"went wrong?"}
    C -->|"yes"| D["capsule snapshot restore pre-ai"]
    C -->|"no"| E["review and commit<br/>(changes are in the synced folder)"]
```

- **Worktrees.** Each git worktree is its own folder, so `capsule up` in it creates a separate VM.
- **Git credentials.** Use per-repo deploy keys or fine-grained tokens created inside the VM. Do not forward your ssh-agent into it.
- **Read approval questions.** If capsule asks for access you did not add, something in the VM edited the Capsulefile.

## Coming from Vagrant

| Vagrant | capsule |
|---|---|
| `Vagrantfile` (Ruby) | `Capsulefile` (YAML) |
| `~/.vagrant.d/Vagrantfile` | `~/.config/capsule/config.yml` |
| `.vagrant/` | nothing: the link is stored on the Incus VM |
| `/vagrant` | `/capsule` |
| `config.vm.box` | `box:`, any [Incus image](https://images.linuxcontainers.org) that is a cloud variant of Debian or a derivative |
| `config.vm.synced_folder`, `network "forwarded_port"` | `synced_folders:`, `forwarded_ports:` |
| `config.vm.provision "shell"` | `run:`, as the VM user (who has sudo) |
| `config.vm.define` | `machines:` |
| `vagrant ssh` with a key | `incus exec`, without a key. `ssh-config` gives `ssh` and `scp` the same route, with a key capsule creates |
| `suspend` saves RAM to disk | `suspend` keeps it in RAM |
| `box`, `plugin`, `cloud`, `package`, `--provider` | not available |

## Coming from capsule 0.1

Version 0.2 is a clean break. `~/.config/capsule.yml` is no longer read or changed: copy what you need from `defaults:` to the top level of `~/.config/capsule/config.yml`, and give each entry of `vms:` a Capsulefile in its project folder. `mounts` is now `synced_folders` and `image` is `box`. `capsule ssh` opens a login shell; add `shell: herdr` to your personal config to keep herdr. VMs made with 0.1 appear in `global-status` and accept `ssh`, `halt` and `destroy` by name, but cannot be linked to a Capsulefile. An old command, such as `capsule new`, tells you its new name.

## Configuration

The same settings can go in two files:

- **`Capsulefile`**, in the project and committed: what the project needs.
- **`~/.config/capsule/config.yml`**, yours: what you want in every VM. The first run writes it with your user and a few tools.

```yaml
# ~/.config/capsule/config.yml
version: 2
user: you:1000:1000
packages: [neovim, tig, btop]
mise: [lazygit@latest, herdr@latest]
shell: herdr
dotfiles: ~/dotfiles/install
# tailscale: null
```

```mermaid
flowchart LR
    A["Built-in<br/>defaults"] --> B["config.yml<br/>yours"]
    B --> C["Capsulefile"]
    C --> D["machines.NAME:<br/>in the Capsulefile"]
    D --> E["Effective settings<br/>capsule config"]
```

### Settings reference

| Setting | Default | Meaning |
|---|---|---|
| `version` | `2` | Config format version, in either file. A newer format makes capsule stop and tell you to upgrade |
| `box` | `images:debian/13/cloud` | Incus image the VM is created from |
| `size` | `medium` | Preset for CPU and RAM: `small` 2 CPU/4 GiB, `medium` 4/8 GiB, `large` 8/16 GiB. An explicit `cpu` or `ram` in the same place wins |
| `cpu`, `ram` (alias `memory`) | 4, `8GiB` | Fixed ceilings. A bare number for `ram` means GiB |
| `disk` | `40GiB` | Root disk size |
| `synced_folders` | none (`init` writes `.:/capsule`) | Folders shared with the VM: `src`, `src:dest[:ro]` or `{source, path, readonly}` |
| `forwarded_ports` | none | `3000`, `host:guest`, `address:host:guest` or `{guest, host, host_ip}` |
| `packages` | `[]` | Extra apt packages, added to the built-in ones (git, docker.io, build-essential, curl, jq, nodejs, npm) |
| `mise` | `[]` | Tools installed globally with `mise use -g`, as `tool@version` (bare name means `latest`) |
| `run` | `[]` | Shell commands run as the VM user, last, each time the VM is provisioned |
| `shell` | login shell | What `capsule ssh` runs, for example `herdr`. If it is missing in the VM, bash opens instead |
| `machines` | one, `default` | Capsulefile only: machine names mapped to their own settings |
| `network_access` | none | **Personal config only.** Private addresses VMs may reach: `address[/bits][:port]` or `host[:port]` |
| `user` | you (`name:uid:gid`) | **Personal config only.** `dev`, `dev:1500` and `dev:1500:1500` also work |
| `dotfiles` | none | **Personal config only.** Host path of your dotbot install script |
| `tailscale` | `key_file` + `tag` | **Personal config only**, except that a Capsulefile may say `tailscale: null`. `{name}` in the tag is the VM name |

**Rules that keep it predictable**

- **Layers:** `user` and `tailscale` merge key by key. `packages`, `mise`, `run`, `synced_folders`, `forwarded_ports` and `network_access` add up; a later layer replaces an earlier entry for the same mise tool, VM path or host port. Everything else is replaced.
- **Typos are errors:** `cpuu: 2` fails with "did you mean cpu?".
- **Paths:** `~` and `$VARS` in host paths mean your host; in a VM path, `~` is the VM user's home.
- **When changes apply:** `reload` for size, disk, folders and ports; `provision` for packages, tools, dotfiles and `run`; `rebuild` for `box` and `user`. A disk can only grow.

### Environment variables

| Variable | Effect |
|---|---|
| `XDG_CONFIG_HOME` | Where your config and Tailscale key live: `$XDG_CONFIG_HOME/capsule/` (default `~/.config/capsule/`) |
| `CAPSULE_CONFIG` | Full path of your personal config, overriding the above |
| `TS_AUTHKEY` | Tailscale key to use instead of the key file |

## Command reference

| Command | What it does |
|---|---|
| `capsule init [box]` | Write a Capsulefile here. `-m/--minimal` leaves out the comments, `-f/--force` replaces an existing one |
| `capsule up [machine...]` | Create, start and provision. `--provision` provisions again, `-y/--yes` approves host access |
| `capsule ssh [machine] [-c cmd]` | Open a shell, or run one command |
| `capsule halt [machine...]` | Stop. `-f/--force` pulls the plug |
| `capsule reload [machine...]` | Restart and apply the Capsulefile. `--provision`, `-y/--yes` |
| `capsule provision [machine...]` | Provision a running VM again |
| `capsule suspend\|resume [machine...]` | Pause and continue |
| `capsule destroy [machine...]` | Delete the VM and its data. `-f/--force` does not ask |
| `capsule rebuild [machine]` | Start over, keeping the old VM as `<vm>-prev`. `-y/--yes` |
| `capsule status [machine...]` / `global-status` | This project's VMs / every VM |
| `capsule snapshot save\|restore\|delete [machine] <name>` | Snapshots. `save -f` replaces, `restore -y` does not ask |
| `capsule snapshot list [machine]` | List snapshots |
| `capsule port [machine]` | Forwarded ports and the VM's address |
| `capsule ssh-config [machine]` | Settings for `~/.ssh/config`, so `ssh`, `scp`, `rsync` and editors reach the VM. Needs no Tailscale |
| `capsule validate` / `config [machine]` | Check the Capsulefile / show the effective settings |
| `capsule setup` / `doctor` | One-time host setup / check host and config |
| `capsule acl` | Print the Tailscale policy for your VMs |
| `capsule completion [bash\|zsh]` | Print a tab-completion script |

`[machine]` is a machine of the current Capsulefile or any name from `capsule global-status`. `capsule <command> --help` prints the command list.

## Troubleshooting

Start with `capsule doctor`.

| Symptom | Likely cause and fix |
|---|---|
| "do not run capsule as root" | Run it as your normal user. It calls sudo itself where needed (`capsule setup`) |
| "cannot talk to incus" | You are not in the `incus-admin` group yet: log out and in after `capsule setup` |
| `up` fails at "provisioning failed" | cloud-init failed. Read the log: `incus exec <vm> -- cat /var/log/cloud-init-output.log`. Usually no network (next rows) or a download that failed. Then `capsule destroy` and `capsule up` |
| "QEMU is missing" | Ubuntu's and Debian's `incus` packages do not install QEMU. Run `capsule setup` again: it adds it and restarts Incus |
| "confirmation needed" in a script | The Capsulefile asks for a folder outside the project or a port. Check it, then pass `--yes` |
| `localhost:3000` refuses the connection | The server must listen on `0.0.0.0` in the VM. After a logout or reboot, run `capsule up` again. `capsule port` lists the forwards |
| `up` offers no link after moving a project | It only asks in a terminal, and when the old folder is gone and has the same name or parent folder |
| "cannot reach the internet" | The VM is up but cut off, usually by a firewall policy Docker set. Run `capsule setup`, then `capsule destroy` and `capsule up` |
| A VM cannot reach a NAS, a database on your computer or another VM | VMs are isolated. Add it to `network_access` in your personal config and `capsule reload` |
| A mise tool "could not be installed" | The name is not in mise's registry (`mise registry <name>`) or the download failed. Use a backend such as `github:owner/repo@latest`; the VM works without it |
| VM has no network or no IPv4 in `status` | Docker on the host sets the iptables FORWARD policy to DROP. Run `capsule setup` (it sets `ip-forward-no-drop` in `/etc/docker/daemon.json` and restarts Docker); `capsule doctor` checks it. Docker older than 28 lacks that option: upgrade it |
| Synced files show the wrong owner or group, or `nobody` | The VM user's uid/gid differs from yours, or the gid collides with a system group in the image (host ids below 1000). Set `user` to `name:1000:1000` in your config and `capsule rebuild` |
| `ssh acme` fails on this computer | The VM is stopped (`capsule up`), or its block is missing from `~/.ssh/config` or below a `Host *` block: `capsule ssh-config` prints it |
| `ssh acme` fails from another device | The VM is stopped or not on the tailnet. Check `tailscale status` in the VM and the ACL `ssh` rule. `capsule ssh` needs no Tailscale |
| "did not shut down within 3 minutes" | Something in the VM blocks the shutdown. Try again, or `capsule halt --force`, which is like pulling the plug |
| "could not install" or "command failed" | A provisioning step failed; its own output is just above. Fix the cause, then `capsule provision` |
| "not on your tailnet" | No Tailscale key. Add it (see [Installation](#installation)), then `capsule provision` |
| "config format version N, but this capsule understands up to M" | The config was written by a newer capsule: `uv tool upgrade capsule-vm` |

## Security model and limitations

Designed for one person's own machine, not a multi-tenant system. What it does and does not isolate:

| Isolated | Not isolated |
|---|---|
| Ports and services: each VM has its own network stack | **A synced folder is writable from the VM** (unless `:ro`), including the project, its Capsulefile and your dotbot folder. Code in it that you run on the host, such as git hooks, build scripts or dotfiles, runs with your rights. Snapshots do not protect it, so use git |
| Kernel and processes: VMs, not containers | **Claude Code credentials live inside each VM.** Compromise of a VM exposes its login |
| Over Tailscale, VMs cannot reach each other or your devices, if the ACL is applied as `capsule acl` prints it | Machines of one project can reach each other, and every VM can reach the internet |
| Local network: a VM cannot reach other projects, your computer or your local network (see [What a VM can reach](#what-a-vm-can-reach)) | The host's root user can read all VM disks and memory (acceptable on your own machine) |
| | Installers for mise, Claude Code and Tailscale are curl-piped, and mise tools are downloaded from their upstream releases, without a checksum |

**Approvals.** capsule asks before a Capsulefile gets a folder outside the project or a port (see [Synced folders](#synced-folders)), checked on `up` from stopped, `reload` and `rebuild`. The check does not run if you start a VM with `incus start` or Incus restarts it after a reboot: if the source of a synced *subfolder* was replaced by a link in the meantime, Incus follows it. Sharing only `.` avoids this. A Capsulefile cannot set `user`, `dotfiles`, `network_access` or a Tailscale key. Its `run:` commands execute in the VM, never on the host.

**Other limitations.** RAM and disk are fixed per VM (full disks, no copy-on-write on the default `dir` pool). With Docker on the host, `ip-forward-no-drop` leaves the FORWARD policy at ACCEPT, as on a host without Docker: the host routes between its interfaces (Docker still blocks unpublished container ports with its own rules). If the host sleeps or loses power, every VM is unreachable (handle sleep in your host's power settings; sessions survive reconnects). capsule manages no secrets: the Tailscale key comes from a file or `$TS_AUTHKEY`, and you log in to Claude Code inside each VM.

## Updating and uninstalling

- **Update capsule:** `uv tool upgrade capsule-vm` (or `uv tool install --reinstall .` from a clone). Existing VMs are not affected.
- **Remove one VM:** `capsule destroy acme`, then remove its node in the Tailscale admin console.
- **Remove capsule:** `uv tool uninstall capsule-vm`. Your config (`~/.config/capsule/`), Capsulefiles and your VMs stay until you delete them.
- **Undo the host setup:** `sudo gpasswd -d "$USER" incus-admin`, then reboot. To remove Incus entirely: delete the VMs first (`capsule destroy ...`), then `sudo apt remove incus`.

## Project status

Early (0.2). Tried end to end with real VMs on Pop!_OS 24.04, Incus 6.0 and Docker 29: `setup`, provisioning with the starter tools and a dotfiles folder, synced folders and their ownership, the approval question, `ssh`, OpenSSH through `ssh-config` (`ssh`, `scp`, `sftp`, `rsync`, `-L`), `forwarded_ports`, `reload` with a new size and disk, `snapshot`, `suspend`, `rebuild`, several machines, moving a project, and the isolation between projects. **Not verified:** Tailscale, other hosts, and a real dotbot repository. The path to check a host:

1. Install, `capsule setup`, log out and in, `capsule doctor`.
2. In an empty folder: `capsule init`, uncomment `forwarded_ports`, `capsule up`. Likely failure points: cloud-init (a package or installer URL), the gid created with `bootcmd`, the dotbot run, a mise tool.
3. `capsule ssh`: you should be in `/capsule`, Ctrl-C and job control should work, and `docker run hello-world`, `mise --version`, `devcontainer --version` and `claude --version` too. A file you create there should appear on the host with your ownership.
4. Run `python3 -m http.server 3000` in the VM and open `localhost:3000` on the host.
5. `capsule halt`, `up`, `reload` with a larger `size` and `disk`, `snapshot save` and `restore`, `suspend` and `resume`, `rebuild`, `destroy`.
6. Tailscale, if you use it: the key in `~/.config/capsule/tailscale-key` (`chmod 600`), the output of `capsule acl` merged, then `ssh` to the VM from another device.

With Docker on the host: after `capsule setup` and a reboot, VMs still get an IPv4 address and reach the internet, and `docker run --rm alpine ping -c1 1.1.1.1` works on the host.

**Also not verified:** `capsule setup` on Debian 13 and Ubuntu 24.04+ hosts (only their package names were checked: `incus`, `virtiofsd` and `cpu-checker` exist in their repositories), VS Code Remote and JetBrains through `ssh-config`, and that `herdr machine add <vm>` (one window across all VMs, over Tailscale SSH) works. **Possible hardening:** pin or checksum the downloaded installers.

## Contributing

Issues and pull requests are welcome. The architecture, the decision records, the conventions, how to add a command or a setting, and the release process are in [CONTRIBUTING.md](CONTRIBUTING.md).

```bash
git clone <repository URL> && cd capsule
uv sync && uv run pytest     # tests need no Incus
```

## License

MIT, see [LICENSE](LICENSE).
