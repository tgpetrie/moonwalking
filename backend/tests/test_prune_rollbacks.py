"""The home-server cleanup of old rollback builds, run on throwaway folders."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy/homeserver"


def _find_bash():
    """Git's bash on Windows, where plain ``bash`` can be the WSL launcher."""
    if os.name != "nt":
        return shutil.which("bash")
    folders = Path(shutil.which("git") or "none").parents
    found = (folder / "bin/bash.exe" for folder in folders)
    return next((str(path) for path in found if path.exists()), None)


BASH = _find_bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")


class Site:
    """A copy of the scripts beside a frontend folder, in a path with a space."""

    def __init__(self, root):
        self.root = root
        self.frontend = root / "frontend"
        # Named one by one: a real server keeps its secrets in this folder.
        (root / "deploy/homeserver").mkdir(parents=True)
        for name in ("setup.sh", "prune_rollbacks.sh", "env.example"):
            shutil.copy(DEPLOY / name, root / "deploy/homeserver" / name)
        self.build("dist", day=99)

    def build(self, name, day):
        folder = self.frontend / name
        (folder / "assets").mkdir(parents=True)
        (folder / "index.html").write_text(name)
        (folder / "assets/app.js").write_text("//")
        os.utime(folder, (day * 86_400,) * 2)
        return folder

    def run(self, script, *args, **env):
        path = (self.root / "deploy/homeserver" / script).as_posix()
        return subprocess.run(
            [BASH, path, *args],
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, **env},
        )

    def prune(self, *args):
        return self.run("prune_rollbacks.sh", *args)

    def left(self):
        return {path.name for path in self.frontend.iterdir()}


@pytest.fixture
def site(tmp_path):
    return Site(tmp_path / "my server")


def test_only_the_two_newest_rollbacks_stay(site):
    # Made out of order, so neither the name nor the order on disk decides.
    for name, day in (("c1", 40), ("a2", 10), ("b3", 30), ("d4", 20)):
        site.build(f"dist-prev-{name}", day)
    done = site.prune()
    assert done.returncode == 0, done.stderr
    assert site.left() == {"dist", "dist-prev-c1", "dist-prev-b3"}
    assert (site.frontend / "dist/index.html").read_text() == "dist"
    assert (site.frontend / "dist-prev-b3/assets/app.js").exists()


def test_everything_else_is_left_alone(site):
    for day, name in enumerate(["dist-next", "dist-prev", "old-dist-prev-1", "src"]):
        site.build(name, day + 1)
    site.build("src/dist-prev-nested", 1)
    (site.frontend / "dist-prev-notes.txt").write_text("a file, not a build")
    keep = site.left()
    for day in range(10, 15):
        site.build(f"dist-prev-{day}", day)
    assert site.prune().returncode == 0
    assert site.left() == keep | {"dist-prev-13", "dist-prev-14"}
    assert (site.frontend / "src/dist-prev-nested/index.html").exists()


def test_a_dry_run_only_lists(site):
    for day in (1, 2, 3):
        site.build(f"dist-prev-{day}", day)
    before = site.left()
    done = site.prune("--dry-run")
    assert "would delete frontend/dist-prev-1\n" in done.stdout
    assert done.stdout.count("keeping") == 2
    assert site.left() == before


@pytest.mark.parametrize("count", [0, 1, 2])
def test_two_or_fewer_are_all_kept(site, count):
    for day in range(count):
        site.build(f"dist-prev-{day}", day + 1)
    done = site.prune()
    assert done.returncode == 0 and "nothing to delete" in done.stdout
    assert len(site.left()) == 1 + count


@pytest.mark.parametrize("damage", ["no folder", "no index", "empty index"])
def test_without_a_live_build_every_rollback_stays(site, damage):
    for day in (1, 2, 3, 4):
        site.build(f"dist-prev-{day}", day)
    index = site.frontend / "dist/index.html"
    if damage == "no folder":
        shutil.rmtree(site.frontend / "dist")
    elif damage == "no index":
        index.unlink()
    else:
        index.write_text("")
    before = site.left()
    done = site.prune()
    assert done.returncode == 0 and "keeping every rollback" in done.stdout
    assert site.left() == before


def test_builds_of_the_same_age_never_push_each_other_out(site):
    for name in "abc":
        site.build(f"dist-prev-{name}", 20)
    site.build("dist-prev-older", 10)
    assert site.prune().returncode == 0
    assert site.left() == {"dist", *(f"dist-prev-{name}" for name in "abc")}


def test_odd_names_are_taken_literally(site):
    site.build("precious", 1)
    for day, name in enumerate(["x precious", "$(rm -rf precious)", "a", "b"]):
        site.build(f"dist-prev-{name}", day + 1)
    assert site.prune().returncode == 0
    assert site.left() == {"dist", "precious", "dist-prev-a", "dist-prev-b"}


def test_an_unknown_option_deletes_nothing(site):
    for day in (1, 2, 3):
        site.build(f"dist-prev-{day}", day)
    before = site.left()
    for args in (["--force"], ["--dry-run", "now"], [""]):
        assert site.prune(*args).returncode == 2
    assert site.left() == before


def _link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("this computer does not allow links")


def test_links_and_what_they_point_at_are_left_alone(site):
    outside = site.root / "elsewhere"
    shutil.copytree(site.frontend / "dist", outside)
    _link(site.frontend / "dist-prev-link", outside)
    for day in (1, 2, 3):
        site.build(f"dist-prev-{day}", day)
    assert site.prune().returncode == 0
    assert site.left() == {"dist", "dist-prev-link", "dist-prev-2", "dist-prev-3"}
    assert (outside / "index.html").exists()


def test_the_folder_being_served_is_never_deleted(site):
    shutil.rmtree(site.frontend / "dist")
    live = site.build("dist-prev-live", 1)
    _link(site.frontend / "dist", live)
    for day in (2, 3, 4):
        site.build(f"dist-prev-{day}", day)
    assert site.prune().returncode == 0
    assert site.left() == {"dist", "dist-prev-live", "dist-prev-3", "dist-prev-4"}


def _setup(site, npm):
    """Run the real setup.sh, with stand-ins for pip, python and npm."""
    tools = {
        ".venv/bin/pip": "exit 0",
        ".venv/bin/python": "echo not-a-real-key",
        "fake/npm": npm,
    }
    for name, body in tools.items():
        path = site.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/usr/bin/env bash\n{body}\n", newline="\n")
        path.chmod(0o755)
    (site.frontend / "node_modules").mkdir()
    for day in (1, 2, 3):
        site.build(f"dist-prev-{day}", day)
    search = os.pathsep.join([str(site.root / "fake"), os.environ["PATH"]])
    return site.run("setup.sh", PATH=search)


GOOD_BUILD = "mkdir -p dist && echo built > dist/index.html"


def test_setup_cleans_up_after_a_good_build(site):
    done = _setup(site, GOOD_BUILD)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (site.frontend / "dist/index.html").read_text() == "built\n"
    left = {"dist", "node_modules", "dist-prev-2", "dist-prev-3"}
    assert site.left() == left


def test_setup_keeps_every_rollback_when_the_build_fails(site):
    done = _setup(site, "exit 1")
    assert done.returncode != 0
    assert {"dist-prev-1", "dist-prev-2", "dist-prev-3"} < site.left()


def test_setup_finishes_when_the_cleanup_fails(site):
    (site.root / "deploy/homeserver/prune_rollbacks.sh").write_text("exit 1\n")
    done = _setup(site, GOOD_BUILD)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "could not remove old rollback builds" in done.stdout
    assert (site.root / "deploy/homeserver/.env").exists()
