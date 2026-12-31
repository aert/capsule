"""Whole commands against the fake incus: checks what capsule asks Incus to do, not Incus itself."""

import json
import shutil
import subprocess

import pytest

from capsule.errors import CapsuleError


@pytest.fixture
def acme(project, capsule):
    """The project `acme`, initialised and up."""
    capsule("init", "--minimal")
    capsule("up")
    return project.root


def test_init_writes_only_a_valid_capsulefile(project, capsule):
    capsule("init", "images:debian/12/cloud")
    assert [p.name for p in project.root.iterdir()] == ["Capsulefile"]
    capsule("validate")
    assert "images:debian/12/cloud" in (project.root / "Capsulefile").read_text()
    with pytest.raises(CapsuleError, match="already exists"):
        capsule("init")
    capsule("init", "--force")


def test_up_creates_provisions_and_stamps_the_vm(project, capsule, fake_incus):
    root = project(
        "size: small\ndisk: 30GiB\nsynced_folders: ['.:/capsule']\npackages: [jq]\nmise: [node@22]\nrun: [make]\n"
    )
    capsule("up")
    vm = fake_incus.vms["acme"]
    assert (vm["config"]["limits.cpu"], vm["config"]["limits.memory"]) == ("2", "4GiB")
    assert vm["devices"]["root"]["size"] == "30GiB"
    assert fake_incus.folders("acme") == {"/capsule": str(root)}
    assert vm["config"]["user.capsule.root"] == str(root)
    assert vm["config"]["user.capsule.provisioned"] == "true"
    calls = "\n".join(fake_incus.calls)
    assert calls.index("apt-get install") < calls.index("mise use -g -y node@22") < calls.index("-c make")


def test_up_again_neither_recreates_nor_provisions(acme, capsule, fake_incus):
    fake_incus.forget_calls()
    capsule("up")
    capsule("halt")
    capsule("up")
    assert not any(c.startswith("init") or "mise use" in c or "cloud-init" in c for c in fake_incus.calls)
    assert fake_incus.vms["acme"]["status"] == "Running"


def test_a_failed_first_up_keeps_the_vm_and_says_how_to_retry(project, capsule, fake_incus, monkeypatch, capsys):
    project("run: [make]\n")
    monkeypatch.setattr("capsule.machine.wait_provision", lambda vm: (_ for _ in ()).throw(CapsuleError("boom")))
    with pytest.raises(CapsuleError):
        capsule("up")
    assert "`capsule up` tries again" in capsys.readouterr().err
    assert "user.capsule.provisioned" not in fake_incus.vms["acme"]["config"]


def test_unprovisioned_running_vm_is_provisioned_by_up(acme, capsule, fake_incus):
    config = fake_incus.vms["acme"]["config"]
    del config["user.capsule.provisioned"]
    fake_incus.edit("acme", config=config)
    (acme / "Capsulefile").write_text("run: [make]\n")
    capsule("up")
    assert any("-c make" in c for c in fake_incus.calls)
    assert fake_incus.vms["acme"]["config"]["user.capsule.provisioned"] == "true"


def test_reload_applies_changes(acme, capsule, fake_incus, capsys):
    (acme / "data").mkdir()
    (acme / "Capsulefile").write_text("size: large\ndisk: 60GiB\nsynced_folders: ['./data:/data:ro']\n")
    capsule("reload")
    vm = fake_incus.vms["acme"]
    assert vm["config"]["limits.cpu"] == "8"
    assert vm["devices"]["root"]["size"] == "60GiB"
    assert fake_incus.folders("acme") == {"/data": str(acme / "data")}
    (acme / "Capsulefile").write_text("disk: 10GiB\n")
    capsule("reload")
    assert "cannot shrink" in capsys.readouterr().err
    assert fake_incus.vms["acme"]["devices"]["root"]["size"] == "60GiB"


def test_provision_runs_again_on_demand(acme, capsule, fake_incus):
    (acme / "Capsulefile").write_text("run: [make]\n")
    for command in (["provision"], ["up", "--provision"], ["reload", "--provision"]):
        fake_incus.forget_calls()
        capsule(*command)
        assert any("-c make" in c for c in fake_incus.calls), command


@pytest.mark.parametrize(
    ("setting", "fails", "message"),
    [
        ("packages: [nope]", "apt-get install", "apt could not install"),
        ("mise: [nope]", "mise use", "could not install 'nope@latest'"),
        ("run: [make]", "-c make", "command failed in acme: make"),
    ],
)
def test_a_failed_step_stops_provisioning(project, capsule, fake_incus, monkeypatch, capsys, setting, fails, message):
    root = project("")
    text = {"run": [], **{setting.split(":")[0]: [setting.split("[")[1][:-1]]}}
    text["run"] = [*text["run"], "echo later"]
    (root / "Capsulefile").write_text(json.dumps({**text, "forwarded_ports": ["3000:3000"]}))
    monkeypatch.setenv("FAKE_FAIL", fails)
    with pytest.raises(CapsuleError, match=message):
        capsule("up", "--yes")
    out = capsys.readouterr()
    assert "is ready" not in out.out
    assert "`capsule up` tries again" in out.err
    assert not any("echo later" in c for c in fake_incus.calls)
    assert any("3000" in c for c in fake_incus.calls if c.startswith("systemd-run"))  # still reachable
    vm = fake_incus.vms["acme"]
    assert vm["status"] == "Running"
    assert "user.capsule.provisioned" not in vm["config"]
    monkeypatch.delenv("FAKE_FAIL")
    capsule("provision")  # finishes the interrupted first setup
    assert any("echo later" in c for c in fake_incus.calls)
    assert fake_incus.vms["acme"]["config"]["user.capsule.provisioned"] == "true"


@pytest.mark.parametrize("command", [["provision"], ["up", "--provision"], ["reload", "--provision"]])
def test_failed_provisioning_of_a_finished_vm(acme, capsule, fake_incus, monkeypatch, command):
    (acme / "Capsulefile").write_text("run: [make]\n")
    monkeypatch.setenv("FAKE_FAIL", "-c make")
    with pytest.raises(CapsuleError, match="command failed"):
        capsule(*command)
    assert fake_incus.vms["acme"]["status"] == "Running"
    assert fake_incus.vms["acme"]["config"]["user.capsule.provisioned"] == "true"


def test_failed_dotfiles_and_tailscale_stop_provisioning(project, capsule, cfg, home, fake_incus, monkeypatch):
    (home / "dots").mkdir()
    (home / "dots" / "install").touch()
    project("")
    cfg("dotfiles: ~/dots/install\ntailscale: null\n")
    monkeypatch.setenv("FAKE_FAIL", "./install")
    with pytest.raises(CapsuleError, match="dotfiles install command failed"):
        capsule("up")
    cfg("")
    monkeypatch.setenv("TS_AUTHKEY", "key")
    monkeypatch.setenv("FAKE_FAIL", "tailscale up")
    with pytest.raises(CapsuleError, match="could not join your tailnet"):
        capsule("up")
    assert any("rm -f /run/ts-authkey" in c for c in fake_incus.calls)


def test_a_failed_step_undoes_a_rebuild(acme, capsule, fake_incus, monkeypatch):
    (acme / "Capsulefile").write_text("run: [make]\n")
    monkeypatch.setenv("FAKE_FAIL", "-c make")
    with pytest.raises(CapsuleError, match="command failed"):
        capsule("rebuild", "-y")
    assert list(fake_incus.vms) == ["acme"]
    assert fake_incus.vms["acme"]["config"]["user.capsule.provisioned"] == "true"


def test_provision_adds_the_ssh_server_to_older_vms(acme, capsule, fake_incus, monkeypatch):
    fake_incus.forget_calls()
    capsule("provision")
    assert not any("openssh-server" in c for c in fake_incus.calls)
    monkeypatch.setenv("FAKE_FAIL", "test -x /usr/sbin/sshd")
    capsule("provision")
    assert any("mask -q ssh.service" in c and "install" in c and "openssh-server" in c for c in fake_incus.calls)


def test_multi_machine(project, capsule, fake_incus):
    project("machines:\n  web: {}\n  db: {size: small}\n")
    capsule("up", "db")
    assert list(fake_incus.vms) == ["acme-db"]
    capsule("up")
    assert set(fake_incus.vms) == {"acme-web", "acme-db"}
    with pytest.raises(CapsuleError, match="several machines"):
        capsule("ssh")
    capsule("halt", "web")
    assert fake_incus.vms["acme-db"]["status"] == "Running"


def test_same_folder_name_elsewhere_gets_its_own_vm(acme, capsule, fake_incus, tmp_path, monkeypatch):
    other = tmp_path / "other" / "acme"
    shutil.copytree(acme, other)  # a copied project must not share the VM
    monkeypatch.chdir(other)
    capsule("up")
    assert len(fake_incus.vms) == 2
    capsule("destroy", "-f")
    assert list(fake_incus.vms) == ["acme"]


def test_vm_names_work_from_any_folder_even_without_the_project(
    acme, capsule, fake_incus, tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(CapsuleError, match="no Capsulefile"):
        capsule("halt")
    capsule("reload", "acme")
    (acme / "Capsulefile").unlink()
    capsule("halt", "acme")
    with pytest.raises(CapsuleError, match="any more"):
        capsule("up", "acme")
    with pytest.raises(CapsuleError, match="no machine or VM") as error:
        capsule("halt", "acmee")
    assert "'acme'" in error.value.hint
    capsule("global-status")
    assert "acme" in capsys.readouterr().out
    capsule("destroy", "acme", "-f")
    assert fake_incus.vms == {}


def test_a_vm_not_made_by_capsule_is_never_touched(project, capsule, fake_incus):
    fake_incus.edit("acme")
    with pytest.raises(CapsuleError):
        capsule("destroy", "acme", "-f")
    project("size: small\n")
    capsule("up")
    assert fake_incus.vms["acme"]["status"] == "Stopped"
    assert len(fake_incus.vms) == 2


# Host access


def test_folders_outside_the_project_need_approval_once(project, capsule, fake_incus, home, answer):
    (home / "docs").mkdir()
    project("synced_folders: ['.:/capsule', '~/docs:/docs']\nforwarded_ports: [3000]\n")
    with pytest.raises(CapsuleError, match="confirmation needed") as error:
        capsule("up")
    assert "--yes" in error.value.hint
    assert fake_incus.vms == {}
    answer("n")
    with pytest.raises(CapsuleError, match="aborted"):
        capsule("up")
    assert fake_incus.vms == {}
    answer("y")
    capsule("up")
    approved = json.loads(fake_incus.vms["acme"]["config"]["user.capsule.approved"])
    assert approved == [f"folder {home / 'docs'} -> /docs", "port 127.0.0.1:3000 -> 3000"]
    answer()  # no more questions
    capsule("reload")


@pytest.mark.parametrize("trick", ["~:/host", "./link:/host", "../..:/host"])
def test_an_edited_capsulefile_cannot_silently_reach_out(acme, capsule, fake_incus, home, trick):
    (acme / "link").symlink_to(home)
    (acme / "Capsulefile").write_text(f"synced_folders: ['{trick}']\n")
    for command in ("reload", "up", "rebuild"):
        if command == "up":
            capsule("halt")
        with pytest.raises(CapsuleError, match="confirmation needed"):
            capsule(command)
    assert fake_incus.folders("acme") == {"/capsule": str(acme)}


def test_a_changed_port_is_not_opened_on_a_running_vm(acme, capsule, fake_incus):
    (acme / "Capsulefile").write_text("forwarded_ports: [3000]\n")
    fake_incus.forget_calls()
    capsule("up")
    assert not any(c.startswith("systemd-run") for c in fake_incus.calls)
    capsule("reload", "--yes")
    assert any("127.0.0.1:3000" in c and c.endswith("10.77.0.5:3000") for c in fake_incus.calls)


def test_your_own_config_needs_no_approval(project, capsule, fake_incus, cfg, home):
    (home / "docs").mkdir()
    cfg("tailscale: null\nsynced_folders: ['~/docs:/docs']\nforwarded_ports: [3000]\n")
    project("size: small\n")
    capsule("up")
    assert fake_incus.folders("acme") == {"/docs": str(home / "docs")}
    assert any(c.startswith("systemd-run") for c in fake_incus.calls)


def test_a_project_in_the_home_folder_itself_needs_approval(capsule, home, monkeypatch, fake_incus):
    monkeypatch.chdir(home)
    capsule("init", "-m")
    with pytest.raises(CapsuleError, match="confirmation needed"):
        capsule("up")


# Folders


def test_a_missing_folder_stops_before_creating_anything(project, capsule, fake_incus):
    project("synced_folders: ['./nowhere:/x']\n")
    with pytest.raises(CapsuleError, match="does not exist"):
        capsule("up")
    assert fake_incus.vms == {}


def test_missing_dotfiles_only_warn(project, capsule, fake_incus, cfg, capsys):
    cfg("tailscale: null\ndotfiles: ~/nowhere/install\n")
    project("size: small\n")
    capsule("up")
    assert "no dotfiles" in capsys.readouterr().err
    assert fake_incus.folders("acme") == {}


def test_a_moved_project_can_adopt_its_vm(acme, capsule, fake_incus, tmp_path, monkeypatch, answer):
    moved = tmp_path / "elsewhere" / "acme"
    moved.parent.mkdir()
    acme.rename(moved)
    monkeypatch.chdir(moved)
    capsule("halt", "acme")
    answer("y")
    capsule("up")
    assert list(fake_incus.vms) == ["acme"]
    assert fake_incus.folders("acme") == {"/capsule": str(moved)}


# Snapshots, rebuild, suspend


def test_snapshots(acme, capsule, fake_incus, capsys):
    capsule("snapshot", "save", "before")
    with pytest.raises(CapsuleError, match="already has"):
        capsule("snapshot", "save", "before")
    capsule("snapshot", "save", "acme", "before", "--force")
    capsys.readouterr()
    capsule("snapshot", "list")
    assert capsys.readouterr().out == "before\n"
    with pytest.raises(CapsuleError, match="no snapshot 'x'") as error:
        capsule("snapshot", "restore", "x", "-y")
    assert "before" in error.value.hint
    capsule("snapshot", "delete", "before")
    assert fake_incus.vms["acme"]["snapshots"] == []


def test_restore_keeps_the_vm_linked_to_where_the_project_is_now(acme, capsule, fake_incus):
    capsule("snapshot", "save", "s")
    vm = fake_incus.vms["acme"]
    vm["snapshots"][0]["config"]["user.capsule.root"] = "/old/place"
    fake_incus.edit("acme", snapshots=vm["snapshots"])
    capsule("snapshot", "restore", "s", "-y")
    assert fake_incus.vms["acme"]["config"]["user.capsule.root"] == str(acme)


def test_rebuild_keeps_the_old_vm_aside(acme, capsule, fake_incus):
    capsule("rebuild", "-y")
    assert set(fake_incus.vms) == {"acme", "acme-prev"}
    assert fake_incus.vms["acme-prev"]["status"] == "Stopped"
    with pytest.raises(CapsuleError, match="acme-prev already exists"):
        capsule("rebuild", "-y")
    capsule("destroy", "acme-prev", "-f")
    assert list(fake_incus.vms) == ["acme"]


def test_rebuild_keeps_the_name_of_a_moved_project(acme, capsule, fake_incus, monkeypatch, answer):
    moved = acme.rename(acme.parent / "renamed")
    monkeypatch.chdir(moved)
    answer("y")
    capsule("up")
    capsule("rebuild", "-y")
    assert set(fake_incus.vms) == {"acme", "acme-prev"}


def test_a_failed_rebuild_puts_the_old_vm_back(acme, capsule, fake_incus, monkeypatch, capsys):
    before = fake_incus.vms["acme"]["config"]
    monkeypatch.setattr("capsule.machine.wait_provision", lambda vm: (_ for _ in ()).throw(CapsuleError("boom")))
    with pytest.raises(CapsuleError, match="boom"):
        capsule("rebuild", "-y")
    assert list(fake_incus.vms) == ["acme"]
    assert fake_incus.vms["acme"]["config"] == before
    assert "was kept" not in capsys.readouterr().err


def test_halt_repeats_a_shutdown_request_the_vm_missed(acme, capsule, fake_incus):
    (fake_incus.dir / "lost-stops").write_text("2")
    capsule("halt")
    assert fake_incus.vms["acme"]["status"] == "Stopped"
    assert sum(c.startswith("stop acme") for c in fake_incus.calls) == 3


def test_halt_gives_up_and_suggests_force(acme, capsule, fake_incus):
    (fake_incus.dir / "lost-stops").write_text("99")
    with pytest.raises(CapsuleError, match="did not shut down") as error:
        capsule("halt")
    assert "--force" in error.value.hint
    capsule("halt", "--force")
    assert fake_incus.vms["acme"]["status"] == "Stopped"


def test_suspend_and_resume(acme, capsule, fake_incus):
    capsule("suspend")
    assert fake_incus.vms["acme"]["status"] == "Frozen"
    with pytest.raises(CapsuleError, match="suspended"):
        capsule("ssh")
    capsule("up")
    assert fake_incus.vms["acme"]["status"] == "Running"


def test_destroy_asks(acme, capsule, fake_incus, answer):
    with pytest.raises(CapsuleError, match="confirmation needed"):
        capsule("destroy")
    answer("n")
    capsule("destroy")
    assert "acme" in fake_incus.vms
    answer("y")
    capsule("destroy")
    assert fake_incus.vms == {}
    with pytest.raises(CapsuleError, match="not created"):
        capsule("destroy")


# Access and information


def test_ssh_opens_a_shell_in_the_project_folder(acme, capsule, monkeypatch):
    ran = []
    monkeypatch.setattr("os.execvp", lambda file, args: ran.append(args))
    capsule("ssh")
    capsule("ssh", "-c", "ls -la")
    assert ran[0][-2:] == ["--session-command", "cd /capsule 2>/dev/null; exec bash -l"]
    assert ran[1][-2:] == ["-c", "cd /capsule 2>/dev/null; ls -la"]
    (acme / "Capsulefile").write_text("shell: herdr\n")
    capsule("ssh", "acme")
    assert "exec herdr" in ran[2][-1]


def test_status_shows_the_bridge_address_and_leftovers(acme, capsule, capsys):
    capsys.readouterr()
    capsule("status")
    out = capsys.readouterr().out
    assert "10.77.0.5" in out  # not Docker's 172.17.0.1 inside the VM
    (acme / "Capsulefile").write_text("machines: {web: {}}\n")
    capsule("status")
    out = capsys.readouterr().out
    assert "not created" in out
    assert "acme is no longer in the Capsulefile" in out


def test_config_and_acl(acme, capsule, cfg, capsys):
    cfg("size: small\nuser: dev:1000:1000\n")
    capsule("config")
    assert "cpu: 2" in capsys.readouterr().out
    capsule("acl")
    assert "tag:cust-acme" in capsys.readouterr().out


def test_ssh_config_needs_no_tailscale(acme, capsule, home, capsys, tmp_path):
    capsys.readouterr()
    capsule("ssh-config")
    block = capsys.readouterr().out
    key = home / ".config" / "capsule" / "ssh_key"
    assert key.stat().st_mode & 0o777 == 0o600
    public = key.with_suffix(".pub").read_text().split()[1]
    assert public in block
    assert key.read_text().splitlines()[1] not in block  # the private half stays in its file
    capsule("ssh-config", "acme")
    assert capsys.readouterr().out == block  # the key is made once
    file = tmp_path / "ssh_config"
    file.write_text(block + "Host *\n  ForwardAgent yes\n")
    read = subprocess.run(["ssh", "-G", "-F", str(file), "acme"], capture_output=True, text=True, check=True).stdout
    assert f"identityfile {key}\n" in read
    assert "forwardagent no\n" in read
    assert "proxycommand incus exec acme --force-noninteractive -- sh -c " in read


def test_ssh_config_with_an_unreadable_key(acme, capsule, home):
    key = home / ".config" / "capsule" / "ssh_key"
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text("junk")
    key.chmod(0o600)
    with pytest.raises(CapsuleError, match="cannot read the SSH key"):
        capsule("ssh-config")


def test_an_incus_without_qemu_is_reported_before_downloading(project, capsule, fake_incus, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_DRIVER", "lxc")
    project("size: small\n")
    with pytest.raises(CapsuleError, match="QEMU is missing") as error:
        capsule("up")
    assert "capsule setup" in error.value.hint
    assert not any(c.startswith("init") for c in fake_incus.calls)
    assert capsule("doctor") == 1
    assert "QEMU is missing" in capsys.readouterr().out


def test_a_vm_without_internet_fails_early(project, capsule, fake_incus, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "/dev/tcp")
    monkeypatch.setattr("capsule.provision.time.sleep", lambda s: None)
    project("size: small\n")
    with pytest.raises(CapsuleError, match="cannot reach the internet") as error:
        capsule("up")
    assert "capsule setup" in error.value.hint
    assert not any("cloud-init status" in c for c in fake_incus.calls)
