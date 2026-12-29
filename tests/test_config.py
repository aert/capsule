import pytest

from capsule.config import resolve
from capsule.errors import CapsuleError
from capsule.project import find_project, load_project


def test_defaults_without_any_file(cfg):
    c = resolve()
    assert (c["cpu"], c["memory"], c["disk"]) == (4, "8GiB", "40GiB")
    assert c["synced_folders"] == c["forwarded_ports"] == []
    assert c["dotfiles"] is None


def test_layers_personal_then_capsulefile_then_machine(cfg, project):
    cfg("size: large\npackages: [htop]\nmise: [lazygit@latest, node]\n")
    root = project("size: small\npackages: tmux\nmachines:\n  web: {ram: 6, mise: {lazygit: '0.44.1'}}\n  db:\n")
    p = load_project(root)
    web, db = p.settings("web"), p.settings("db")
    assert (web["cpu"], web["memory"]) == (2, "6GiB")  # an explicit ram beats the inherited size
    assert (db["cpu"], db["memory"]) == (2, "4GiB")
    assert web["packages"] == ["htop", "tmux"]
    assert web["mise"] == ["lazygit@0.44.1", "node@latest"]  # a later entry wins; a bare name means latest


def test_typos_are_errors_with_a_suggestion(cfg, project):
    project("cpuu: 2\n")
    with pytest.raises(CapsuleError, match="Did you mean 'cpu'"):
        find_project()
    project("machines: {web: {sise: small}}\n")
    with pytest.raises(CapsuleError, match=r"machines\.web: unknown setting"):
        find_project()


@pytest.mark.parametrize("text", ["a: [unclosed\n", "just words\n", "machines: []\n", "machines: {Web_1: {}}\n"])
def test_malformed_capsulefiles_are_friendly_errors(cfg, project, text):
    project(text)
    with pytest.raises(CapsuleError):
        find_project()


@pytest.mark.parametrize("line", ["user: root", "dotfiles: ~/.ssh/config", "tailscale: {key_file: ~/.ssh/id_rsa}"])
def test_a_capsulefile_may_not_contain_personal_settings(cfg, project, line):
    project(line + "\n")
    with pytest.raises(CapsuleError, match="personal setting") as error:
        find_project()
    assert str(cfg.path) in error.value.hint


def test_a_capsulefile_can_opt_out_of_tailscale(cfg, project):
    project("tailscale: null\n")
    assert find_project().settings("default")["tailscale"] is None


def test_user_shorthand(cfg):
    cfg("user: 'dev:1500'\n")
    assert resolve()["user"] == {"name": "dev", "uid": 1500, "gid": 1500}
    cfg("user: 'dev:1500:1600'\n")
    assert resolve()["user"] == {"name": "dev", "uid": 1500, "gid": 1600}


def test_folder_forms(cfg, project, home):
    cfg("user: dev:1000:1000\n")
    root = project("synced_folders: ['.:/capsule', './data:/data:ro', ~/docs, {source: ~/docs, path: ~/d}]\n")
    folders = {f["path"]: (f["source"], f["readonly"]) for f in find_project().settings("default")["synced_folders"]}
    assert folders == {
        "/capsule": (str(root), False),
        "/data": (str(root / "data"), True),
        "/home/dev/docs": (str(home / "docs"), False),
        "/home/dev/d": (str(home / "docs"), False),
    }


def test_a_later_layer_replaces_a_folder_at_the_same_path(cfg, project, home):
    cfg("synced_folders: ['~/a:/mnt', '~/b:/other']\n")
    project("synced_folders: ['.:/mnt']\n")
    c = find_project().settings("default")
    assert [f["path"] for f in c["synced_folders"]] == ["/mnt", "/other"]
    assert c["synced_folders"][0]["source"] == str(project.root)


def test_personal_folders_must_be_absolute(cfg):
    cfg("synced_folders: [docs]\n")
    with pytest.raises(CapsuleError, match="absolute"):
        resolve()


def test_port_forms_need_no_quotes(cfg, project):
    project("forwarded_ports:\n  - 3000\n  - 8080:22\n  - 0.0.0.0:9000:90\n  - {guest: 5432, host: 15432}\n")
    ports = find_project().settings("default")["forwarded_ports"]
    assert [(p["host_ip"], p["host"], p["guest"]) for p in ports] == [
        ("127.0.0.1", 3000, 3000),
        ("127.0.0.1", 8080, 22),  # YAML 1.1 would read this as a base-60 number
        ("0.0.0.0", 9000, 90),
        ("127.0.0.1", 15432, 5432),
    ]


@pytest.mark.parametrize("port", ["web", "70000", "1:2:3:4", "localhost:80:80", "{host: 80}"])
def test_bad_ports(cfg, project, port):
    project(f"forwarded_ports: [{port}]\n")
    with pytest.raises(CapsuleError, match=r"forwarded_ports\[0\]"):
        find_project()


@pytest.mark.parametrize("line", ["box: --vm", "cpu: true", "packages: ['a; reboot']", "shell: 3", "memory: lots"])
def test_bad_values(cfg, line):
    cfg(line + "\n")
    with pytest.raises(CapsuleError):
        resolve()


def test_dotfiles_folder_comes_from_the_script_path(cfg, tmp_path):
    script = tmp_path / "dots" / "install"
    cfg(f"user: dev:1000:1000\ndotfiles: '{script} -c my.yaml'\n")
    c = resolve()
    assert c["dotfiles"]["install"] == "./install -c my.yaml"
    assert c["synced_folders"][-1]["optional"]
    assert c["synced_folders"][-1]["source"] == c["dotfiles"]["source"] == str(tmp_path / "dots")


def test_dotfiles_not_mounted_twice_when_inside_another_folder(cfg, tmp_path):
    cfg(f"synced_folders: ['{tmp_path / 'code'}']\ndotfiles: '{tmp_path / 'code' / 'dots' / 'install'}'\n")
    assert len(resolve()["synced_folders"]) == 1


def test_dotfiles_must_be_a_path(cfg):
    cfg("dotfiles: {source: x}\n")
    with pytest.raises(CapsuleError, match="dotbot install script"):
        resolve()


def test_format_version_is_optional_and_checked(cfg):
    for ok in ("size: small\n", "version: 2\nsize: small\n"):
        cfg(ok)
        assert resolve()["cpu"] == 2
    cfg("version: 3\n")
    with pytest.raises(CapsuleError, match="up to 2") as error:
        resolve()
    assert "uv tool upgrade" in error.value.hint
    cfg("version: 1\ndefaults: {}\n")
    with pytest.raises(CapsuleError, match=r"capsule 0\.1 format"):
        resolve()
    for bad in ("version: '2'\n", "version: 0\n", "version: true\n"):
        cfg(bad)
        with pytest.raises(CapsuleError, match="'version'"):
            resolve()


def test_older_formats_are_migrated_in_memory(cfg, monkeypatch):
    from capsule import config

    monkeypatch.setattr(config, "CONFIG_VERSION", 3)
    monkeypatch.setitem(config.MIGRATIONS, 2, lambda raw: {**raw, "size": "large"})
    cfg("version: 2\n")
    assert resolve()["cpu"] == 8
    assert "size" not in cfg.path.read_text()  # the file on disk is untouched


def test_first_run_writes_a_valid_personal_config_and_mentions_the_old_one(home, capsys):
    from capsule.paths import config_path
    from capsule.scaffold import ensure_config

    (home / ".config").mkdir()
    (home / ".config" / "capsule.yml").write_text("version: 1\n")
    ensure_config()
    assert config_path() == home / ".config" / "capsule" / "config.yml"
    assert "no longer read" in capsys.readouterr().err
    c = resolve()
    assert c["mise"][:2] == ["lazygit@latest", "herdr@latest"]
    assert "neovim" in c["packages"]


def test_projects_are_found_from_subfolders(cfg, project, monkeypatch):
    assert find_project() is None
    root = project("size: small\n")
    (root / "src" / "deep").mkdir(parents=True)
    monkeypatch.chdir(root / "src" / "deep")
    assert find_project().root == root


@pytest.mark.parametrize(
    ("folder", "machine", "taken", "name"),
    [
        ("My App!", "default", set(), "my-app"),
        ("acme", "web", set(), "acme-web"),
        ("2024", "default", set(), "vm-2024"),
        ("été", "default", set(), "t"),
        ("---", "default", set(), "capsule"),
    ],
)
def test_vm_names_come_from_the_folder(cfg, tmp_path, folder, machine, taken, name):
    root = tmp_path / folder
    root.mkdir()
    (root / "Capsulefile").write_text("")
    p = load_project(root)
    assert p.instance_name(machine, taken) == name
    other = p.instance_name(machine, {name})
    assert other.startswith(name + "-")
    assert other == p.instance_name(machine, {name})
