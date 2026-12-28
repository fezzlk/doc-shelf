import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))
from app import collect, create_app  # noqa: E402
from living import read_deployments  # noqa: E402
from test_check import MANIFEST, Repo  # noqa: E402


class World:
    def __init__(self, tmp_path):
        self.root = tmp_path / "repos"
        self.root.mkdir()
        self.state = tmp_path / "deployments.json"
        self.repo = Repo(self.root / "alpha")
        self.client = TestClient(create_app(
            self.root, "/r", ["testserver"], tmp_path / "vendor", self.state,
            tmp_path / "operations.json"))

    def publish(self, message="change", **files):
        """Commit on main and pretend it was pushed."""
        commit = self.repo.commit(message, **files)
        self.repo.git("update-ref", "refs/remotes/origin/main", commit)
        return commit

    def deploy(self, commit, age=timedelta()):
        checked = (datetime.now(timezone.utc) - age).isoformat()
        self.state.write_text(json.dumps({"repositories": {"alpha": {
            "commit": commit, "deployed_at": "2026-12-25T10:43:47.854727+00:00", "checked_at": checked}}}))

    def documents(self, problems=None):
        found = collect(self.root, "/r", read_deployments(self.state), problems)
        return {d.path: d for d in found}

    @property
    def screens(self):
        return self.documents()["/r/alpha/docs/screens.md"]


@pytest.fixture
def world(tmp_path):
    world = World(tmp_path)
    world.first = world.publish(files={
        "docs/design.toml": MANIFEST, "docs/screens.md": "# 版1\n![](img/a.png)", "docs/img/a.png": "old",
        "docs/other.md": "# 対応表にない", "src/ui/home.py": "1", ".env": "SECRET"})
    world.deploy(world.first)
    return world


def test_production_version_is_shown_while_main_moves_on(world):
    second = world.publish(files={"docs/screens.md": "# 版2", "docs/img/a.png": "new", "src/ui/home.py": "2"})
    doc = world.screens
    assert (doc.title, doc.version["production"], doc.version["outdated"]) == ("版1", True, [])
    page = world.client.get(doc.url)
    assert "版1" in page.text and "本番の版" in page.text
    assert world.client.get(doc.url.replace("screens.md", "img/a.png")).content == b"old"
    assert second in doc.version["main"]
    assert "版2" in world.client.get(doc.version["main"]).text
    world.deploy(second)
    assert world.screens.title == "版2" and world.screens.version["main"] is None


def test_registered_document_is_listed_once_and_others_stay(world):
    assert sorted(world.documents()) == ["/r/alpha/docs/other.md", "/r/alpha/docs/screens.md"]
    assert world.documents()["/r/alpha/docs/other.md"].version is None


def test_forgotten_update_is_marked(world):
    second = world.publish(files={"src/ui/home.py": "2"})
    assert world.screens.version["outdated"] == []
    world.deploy(second)
    assert world.screens.version["outdated"] == ["src/ui/home.py"]


def test_release_branch(world):
    second = world.publish(files={"docs/screens.md": "# 版2", "src/ui/home.py": "2"})
    world.repo.git("switch", "-q", "-c", "release", world.first)
    world.repo.git("merge", "-q", "--no-ff", "--no-edit", second)
    world.deploy(world.repo.git("rev-parse", "HEAD"))
    assert world.screens.title == "版2" and world.screens.version["outdated"] == []
    world.deploy(world.repo.commit("直接修正", files={"src/ui/home.py": "3"}))
    assert world.screens.version["outdated"] == ["src/ui/home.py"]


def test_document_not_deployed_yet(world):
    world.repo.git("switch", "-q", "--orphan", "old")
    old = world.repo.commit(files={"x": "1"})
    world.repo.git("switch", "-q", "main")
    world.deploy(old)
    assert not world.screens.version["production"] and "まだこの設計書がありません" in world.screens.version["note"]
    assert world.client.get(world.screens.url).status_code == 200


def test_unconfirmed_production_is_never_shown_as_current(world):
    world.deploy(world.first, age=timedelta(hours=3))
    assert "確認できていません" in world.screens.version["note"]
    assert not world.screens.version["confirmed"]
    world.deploy("0" * 40)
    assert not world.screens.version["production"] and "特定できません" in world.screens.version["note"]
    world.state.write_text("broken")
    assert "対象に入っていません" in world.screens.version["note"]


def test_only_registered_files_at_known_commits_are_served(world):
    second = world.publish(files={"docs/screens.md": "# 版2"})
    third = world.publish(files={"docs/screens.md": "# 版3"})
    get = lambda commit, path: world.client.get(f"/v/alpha/{commit}/{path}").status_code  # noqa: E731
    assert get(world.first, "docs/screens.md") == get(third, "docs/screens.md") == 200
    assert get(second, "docs/screens.md") == 404
    for path in (".env", "docs/other.md", "docs/design.toml", "src/ui/home.py", "docs/%2e%2e/.env", "docs"):
        assert get(world.first, path) == 404
    for commit in ("HEAD", "main", "--help", world.first[:7]):
        assert get(commit, "docs/screens.md") == 404
    assert world.client.get(f"/v/nothing/{third}/docs/screens.md").status_code == 404


def test_broken_manifest_is_reported_and_files_stay_listed(world):
    world.publish(files={"docs/design.toml": "[["})
    problems = []
    assert "/r/alpha/docs/screens.md" in world.documents(problems)
    assert len(problems) == 1 and problems[0].startswith("alpha: ")
    assert world.client.get("/").status_code == 200
