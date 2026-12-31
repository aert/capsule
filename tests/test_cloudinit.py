import yaml

from capsule.cloudinit import user_data
from capsule.config import resolve


def test_cloud_init_has_user_gid_and_packages(cfg):
    cfg("user: dev:1500:1600\npackages: [btop]\n")
    data = user_data(resolve())
    assert data.startswith("#cloud-config")
    doc = yaml.safe_load(data)
    assert doc["users"][0]["uid"] == 1500
    assert "groupadd -g 1600 dev" in doc["bootcmd"][0]
    assert "btop" not in doc["packages"]  # `provision` installs those, so it can do it again later
    assert "docker.io" in doc["packages"]


def test_folder_parents_are_created_owned_by_the_user(cfg, tmp_path):
    cfg(f"user: dev:1000:1000\nsynced_folders: ['{tmp_path}:/home/dev/a/b/c']\n")
    runcmd = yaml.safe_load(user_data(resolve()))["runcmd"]
    assert "install -d -o dev -g dev /home/dev/a" in runcmd
    assert "install -d -o dev -g dev /home/dev/a/b" in runcmd
    assert not any(command.endswith("/home/dev/a/b/c") for command in runcmd)  # the mount point itself is left to Incus


def test_tools_come_from_mise_not_curl_installers(cfg):
    runcmd = yaml.safe_load(user_data(resolve()))["runcmd"]
    assert not any("herdr.dev" in command for command in runcmd)


def test_the_ssh_server_is_masked_before_it_is_installed(cfg):
    data = yaml.safe_load(user_data(resolve()))
    assert "openssh-server" in data["packages"]
    assert any("systemctl mask ssh.service ssh.socket" in c for c in data["bootcmd"])
