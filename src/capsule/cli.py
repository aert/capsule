"""Command-line interface: help text, argument parsing and the entry point."""

from __future__ import annotations

import argparse
import difflib
import os
import shutil
import sys
from importlib.metadata import version

from capsule.commands.access import cmd_port, cmd_ssh, cmd_ssh_config
from capsule.commands.completion import cmd_complete, cmd_completion
from capsule.commands.host import cmd_acl, cmd_doctor, cmd_setup
from capsule.commands.info import cmd_config, cmd_global_status, cmd_status, cmd_validate
from capsule.commands.lifecycle import (
    cmd_destroy,
    cmd_halt,
    cmd_init,
    cmd_provision,
    cmd_rebuild,
    cmd_reload,
    cmd_resume,
    cmd_suspend,
    cmd_up,
)
from capsule.commands.snapshots import cmd_delete, cmd_list, cmd_restore, cmd_save
from capsule.defaults import COMMANDS, RENAMED
from capsule.errors import CapsuleError, die
from capsule.incus import incus
from capsule.paths import config_path
from capsule.scaffold import ensure_config
from capsule.ui import confirm

HELP = """\
capsule: a lightweight Vagrant for Incus. One VM per project, described by its Capsulefile.

  capsule init [box]              write a Capsulefile in this folder [--minimal] [--force]
  capsule up [machine...]         create, start and provision the VM [--provision]
  capsule ssh [machine] [-c cmd]  open a shell in the VM, or run one command

  capsule halt [machine...]       stop the VM [--force]
  capsule reload [machine...]     restart it and apply Capsulefile changes [--provision]
  capsule provision [machine...]  install packages, mise tools and dotfiles, and run `run:` again
  capsule suspend | resume [machine...]
                                  pause the VM (it keeps its RAM) and continue
  capsule destroy [machine...]    delete the VM and its data [--force]
  capsule rebuild [machine]       start over from the Capsulefile; the old VM is kept as <vm>-prev

  capsule status [machine...]     this project's VMs
  capsule global-status           every capsule VM on this computer
  capsule snapshot save | restore | delete [machine] <name>
  capsule snapshot list [machine]
  capsule port [machine]          forwarded ports and the VM's address
  capsule ssh-config [machine]    OpenSSH settings for ssh, scp, rsync and editors
  capsule validate                check the Capsulefile
  capsule config [machine]        show the effective settings

  capsule setup                   one-time host setup (installs incus; uses sudo)
  capsule doctor                  check the host and the config, with a fix for every problem
  capsule acl                     print the Tailscale policy for your VMs
  capsule completion [bash|zsh]   tab completion: add  eval "$(capsule completion)"  to ~/.bashrc or ~/.zshrc

[machine] is a machine of this project's Capsulefile, or any VM name from `capsule global-status`.
Questions can be answered in advance with --yes (up, reload, rebuild, snapshot restore).
Personal defaults: {path}
"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        die(message, "see `capsule help`")


def build_parser() -> argparse.ArgumentParser:
    p = Parser(prog="capsule", add_help=False)
    sub = p.add_subparsers(dest="command", required=True, parser_class=Parser)

    def add(name, fn, *flags, args=(), parent=sub):
        """Register a subcommand. `args` holds (name, nargs) pairs, `flags` on/off options as "-f|--force"."""
        s = parent.add_parser(name, add_help=False)
        for arg, nargs in args:
            s.add_argument(arg, nargs=nargs)
        for f in flags:
            s.add_argument(*f.split("|"), action="store_true")
        s.set_defaults(fn=fn)
        return s

    several, one = [("names", "*")], [("name", "?")]
    yes, force = "-y|--yes", "-f|--force"
    add("init", cmd_init, force, "-m|--minimal", args=[("box", "?")])
    add("up", cmd_up, "--provision", yes, args=several)
    add("ssh", cmd_ssh, args=one).add_argument("-c", "--command", dest="command_line")
    add("halt", cmd_halt, force, args=several)
    add("reload", cmd_reload, "--provision", yes, args=several)
    add("provision", cmd_provision, args=several)
    add("suspend", cmd_suspend, args=several)
    add("resume", cmd_resume, args=several)
    add("destroy", cmd_destroy, force, args=several)
    add("rebuild", cmd_rebuild, yes, args=one)
    add("status", cmd_status, args=several)
    add("global-status", cmd_global_status)
    snapshot = sub.add_parser("snapshot", add_help=False)
    actions = snapshot.add_subparsers(dest="action", required=True, parser_class=Parser)
    words = [("words", "+")]
    add("save", cmd_save, force, args=words, parent=actions)
    add("restore", cmd_restore, yes, args=words, parent=actions)
    add("list", cmd_list, args=one, parent=actions)
    add("delete", cmd_delete, args=words, parent=actions)
    add("port", cmd_port, args=one)
    add("ssh-config", cmd_ssh_config, args=one)
    add("validate", cmd_validate)
    add("config", cmd_config, args=one)
    add("setup", cmd_setup)
    add("doctor", cmd_doctor)
    add("acl", cmd_acl)
    add("completion", cmd_completion).add_argument("shell", nargs="?", choices=["bash", "zsh"])
    add("_complete", cmd_complete).add_argument("what", choices=["commands", "vms"])
    return p


NO_CONFIG_FILE = ("acl", "completion", "_complete")  # do not create the config file on first run
NO_INCUS_NEEDED = ("init", "validate", "config", "setup", "acl", "doctor", "completion", "_complete")


def check_command(argv: list[str]) -> bool:
    """False when help or the version was printed and nothing else should run. Dies on an unknown command."""
    if not argv or argv[0] in ("-h", "--help", "help") or (argv[0] in COMMANDS and {"-h", "--help"} & set(argv[1:2])):
        print(HELP.format(path=config_path()))
        return False
    if argv[0] in ("-v", "--version"):
        print(f"capsule {version('capsule-vm')}")
        return False
    if argv[0] not in [*COMMANDS, "_complete"]:
        close = difflib.get_close_matches(argv[0], COMMANDS, 1)
        if argv[0] in RENAMED:
            hint = f"since 0.2 it is: capsule {RENAMED[argv[0]]}"
        else:
            hint = (
                f"did you mean `capsule {close[0]}`?" if close else "see `capsule help`; to open a VM: capsule ssh <vm>"
            )
        die(f"'{argv[0]}' is not a capsule command", hint)
    return True


def preflight(args: argparse.Namespace) -> int | None:
    """Checks that must pass before any command that talks to Incus. Returns an exit status to stop early."""
    if not shutil.which("incus"):
        if sys.stdin.isatty() and confirm("Incus is not installed. Run the one-time host setup now?", default=True):
            return cmd_setup(args)
        die("incus is not installed", "run `capsule setup`")
    if incus("list", "-f", "csv", "-c", "n", check=False, capture=True).returncode != 0:
        die(
            "cannot talk to incus",
            "are you in the incus-admin group? Log out and in again after `capsule setup`, or run `capsule doctor`",
        )
    return None


def run(argv: list[str]) -> int | None:
    """Parse and execute one command line. Raises CapsuleError for failures the user can fix."""
    if not check_command(argv):
        return 0
    if os.getuid() == 0:
        die(
            "do not run capsule as root or with sudo",
            "run it as your normal user; `capsule setup` calls sudo itself where needed",
        )
    args = build_parser().parse_args(argv)
    if args.command == "snapshot" and len(getattr(args, "words", [])) > 2:
        die("too many arguments", "use: capsule snapshot save|restore|delete [machine] <name>")
    if args.command not in NO_CONFIG_FILE:
        ensure_config()
    if args.command not in NO_INCUS_NEEDED:
        status = preflight(args)
        if status is not None:
            return status
    return args.fn(args)


def main() -> None:
    """Console-script entry point: run the command line and turn failures into a message and an exit status."""
    if hasattr(sys.stdout, "reconfigure"):  # keep our lines in order with those of incus when piped to a file
        sys.stdout.reconfigure(line_buffering=True)
    try:
        sys.exit(run(sys.argv[1:]) or 0)
    except CapsuleError as error:
        print(f"capsule: {error}", file=sys.stderr)
        if error.hint:
            print(f"  {error.hint}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
    except EOFError:
        sys.exit("capsule: aborted")
