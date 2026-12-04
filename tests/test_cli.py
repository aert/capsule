import argparse

import pytest

from capsule import cli
from capsule.defaults import COMMANDS
from capsule.errors import CapsuleError, die


def subcommands() -> set[str]:
    parser = cli.build_parser()
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return set(action.choices)


def test_every_command_name_is_a_subcommand_and_vice_versa():
    assert subcommands() - {"_complete"} == set(COMMANDS) - {"help"}


def test_no_arguments_means_ls_and_a_vm_name_means_shell():
    assert cli.normalise_argv([]) == ["ls"]
    assert cli.normalise_argv(["acme"]) == ["shell", "acme"]
    assert cli.normalise_argv(["acme", "ls", "-la"]) == ["shell", "acme", "ls", "-la"]
    assert cli.normalise_argv(["new", "acme"]) == ["new", "acme"]


def test_help_prints_and_stops(capsys, cfg):
    assert cli.normalise_argv(["help"]) is None
    assert cli.normalise_argv(["new", "--help"]) is None
    assert "Everyday" in capsys.readouterr().out


def test_failures_become_a_message_hint_and_exit_status_one(monkeypatch, capsys):
    monkeypatch.setattr(cli, "run", lambda argv: die("it broke", "try again"))
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 1
    assert capsys.readouterr().err == "capsule: it broke\n  try again\n"


def test_capsule_error_carries_its_hint():
    with pytest.raises(CapsuleError) as error:
        die("message", "hint")
    assert (str(error.value), error.value.hint) == ("message", "hint")


def test_unknown_names_suggest_the_closest_command(cfg, fake_incus, monkeypatch, capsys):
    monkeypatch.setattr(cli.os, "getuid", lambda: 1000)
    monkeypatch.setattr("sys.argv", ["capsule", "lss"])
    fake_incus.list_json("[]")
    with pytest.raises(SystemExit):
        cli.main()
    assert "did you mean `capsule ls`" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "bad"),
    [
        ('ID=debian\nVERSION_ID="13"\n', False),
        ('ID=debian\nVERSION_ID="12"\n', True),
        ("ID=debian\n", False),
        ('ID=ubuntu\nVERSION_ID="24.04"\n', False),
        ('ID=ubuntu\nVERSION_ID="22.04"\n', True),
        ('ID=pop\nID_LIKE="ubuntu debian"\nVERSION_ID="24.04"\n', False),
        ('ID=linuxmint\nID_LIKE="ubuntu debian"\nVERSION_ID="22"\n', False),
        ('ID=fedora\nVERSION_ID="41"\n', True),
    ],
)
def test_host_os_problem(tmp_path, text, bad):
    from capsule.commands.host import host_os_problem

    f = tmp_path / "os-release"
    f.write_text(text)
    assert bool(host_os_problem(f)) is bad
    assert host_os_problem(tmp_path / "missing")


def test_with_no_drop_keeps_other_keys_and_is_idempotent():
    import json

    from capsule.commands.host import NO_DROP, with_no_drop

    assert json.loads(with_no_drop(None)) == {NO_DROP: True}
    assert json.loads(with_no_drop("  \n")) == {NO_DROP: True}
    merged = json.loads(with_no_drop('{"log-driver": "journald", "ip-forward-no-drop": false}'))
    assert merged == {"log-driver": "journald", NO_DROP: True}
    assert with_no_drop('{"ip-forward-no-drop": true}') is None
    with pytest.raises(ValueError, match="Expecting"):
        with_no_drop("{not json")
    with pytest.raises(ValueError, match="not a JSON object"):
        with_no_drop("[1, 2]")


def test_no_drop_problem(tmp_path):
    from capsule.commands.host import no_drop_problem

    f = tmp_path / "daemon.json"
    assert "not set" in no_drop_problem(f)  # missing file
    f.write_text('{"ip-forward-no-drop": true}')
    assert no_drop_problem(f) is None
    f.write_text("{oops")
    assert "not valid" in no_drop_problem(f)


@pytest.mark.parametrize(
    ("out", "version"),
    [("Docker version 29.1.2, build 890dcca\n", (29, 1)), ("Docker version 26.1.5+dfsg1, build a72d7cd\n", (26, 1))],
)
def test_docker_version(tmp_path, monkeypatch, out, version):
    import stat

    from capsule.commands.host import docker_version

    exe = tmp_path / "dockerd"
    exe.write_text(f"#!/bin/sh\nprintf '{out}'\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert docker_version() == version
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert docker_version() is None
