import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from check.design_docs import (  # noqa: E402
    Git, ManifestError, check, glob_regex, outdated_sources, parse_manifest)

MANIFEST = """
[[documents]]
path = "docs/screens.md"
assets = ["docs/img/**"]
sources = ["src/ui/**/*.py"]
"""


class Repo:
    def __init__(self, folder):
        self.folder = folder
        folder.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *arguments):
        return subprocess.run(
            ["git", "-c", "safe.directory=*", "-c", "user.name=t", "-c", "user.email=t@example.com",
             "-C", str(self.folder), *arguments],
            check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message="change", **files):
        for name, text in files.pop("files", {}).items():
            path = self.folder / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    repo = Repo(tmp_path / "r")
    repo.commit("init", files={
        "docs/design.toml": MANIFEST, "docs/screens.md": "# S", "docs/img/a.png": "1",
        "src/ui/home.py": "1", "src/ui/deep/x.py": "1", "src/core.py": "1"})
    repo.git("switch", "-q", "-c", "topic")
    return repo


def problems(repo):
    return check(repo.folder, "main", "HEAD")


def test_unrelated_change_passes(repo):
    repo.commit(files={"src/core.py": "2"})
    assert problems(repo) == []


def test_forgotten_document_fails(repo):
    repo.commit(files={"src/ui/home.py": "2", "src/ui/deep/x.py": "2"})
    [problem] = problems(repo)
    assert "docs/screens.md" in problem and "src/ui/home.py" in problem and "src/ui/deep/x.py" in problem


@pytest.mark.parametrize("name", ["docs/screens.md", "docs/img/a.png", "docs/img/new/b.png"])
def test_updating_document_or_image_passes_in_any_order(repo, name):
    repo.commit(files={name: "new"})
    repo.commit(files={"src/ui/home.py": "2"})
    assert problems(repo) == []


@pytest.mark.parametrize("line", [
    "Design-Docs: none（内部の整理だけ）", "Design-Docs: none (refactor)", "design-docs: none - typo"])
def test_reason_passes(repo, line):
    repo.commit(f"整理\n\n{line}\n\nCo-Authored-By: x <x@example.com>", files={"src/ui/home.py": "2"})
    assert problems(repo) == []


def test_reason_can_follow_in_an_empty_commit_but_not_cover_later_changes(repo):
    repo.commit(files={"src/ui/home.py": "2"})
    repo.commit("x\n\nDesign-Docs: none（整理）")
    assert problems(repo) == []
    repo.commit(files={"src/ui/deep/x.py": "2"})
    [problem] = problems(repo)
    assert "src/ui/deep/x.py" in problem and "src/ui/home.py" not in problem


@pytest.mark.parametrize("line", ["Design-Docs: none", "Design-Docs: none（）", "Design-Docs: none ()"])
def test_missing_reason_fails(repo, line):
    repo.commit(f"x\n\n{line}", files={"src/ui/home.py": "2"})
    assert any("理由がありません" in p for p in problems(repo))
    assert any("直っていません" in p for p in problems(repo))


def test_deleting_and_moving_sources_count_as_changes(repo):
    repo.commit(files={"src/ui/home.py": None, "src/moved.py": "1"})
    assert "src/ui/home.py" in problems(repo)[0]


def test_changes_merged_from_main_are_not_blamed_on_the_topic(repo):
    repo.commit(files={"src/core.py": "2"})
    repo.git("switch", "-q", "main")
    repo.commit(files={"src/ui/home.py": "2"})
    repo.git("switch", "-q", "topic")
    repo.git("merge", "-q", "--no-edit", "main")
    assert problems(repo) == []


def test_broken_manifest_entries_fail(repo):
    repo.commit(files={"docs/screens.md": None, "docs/design.toml": MANIFEST.replace("src/ui", "src/gone")})
    text = "\n".join(problems(repo))
    assert "docs/screens.md がありません" in text and "src/gone/**/*.py" in text


@pytest.mark.parametrize("text", [
    "", "documents = 1", "[[documents]]\npath='a'", "[[documents]]\npath='a'\nsources='b'",
    "[[documents]]\npath='../a'\nsources=['b']", "[[documents]]\npath='a'\nsources=['/b']", "[[",
    "[[documents]]\npath='a'\nsources=['b']\n[[documents]]\npath='a'\nsources=['c']"])
def test_invalid_manifest(text):
    with pytest.raises(ManifestError):
        parse_manifest(text)


def test_globs():
    assert glob_regex("a/**/*.py").match("a/x.py") and glob_regex("a/**/*.py").match("a/b/c/x.py")
    assert glob_regex("a/**").match("a/b/c") and not glob_regex("a/**").match("ab/c")
    assert not glob_regex("a/*.py").match("a/b/x.py")


def test_outdated_sources_on_main_history(repo):
    git = Git(repo.folder)
    entry = parse_manifest(MANIFEST)[0]
    # A pull request that changes the document first and the code second is in step.
    repo.commit(files={"docs/screens.md": "new"})
    repo.commit(files={"src/ui/home.py": "2"})
    repo.git("switch", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "--no-edit", "topic")
    merged = repo.git("rev-parse", "HEAD")
    assert outdated_sources(git, merged, entry) == []
    explained = repo.commit("x\n\nDesign-Docs: none（整理）", files={"src/ui/home.py": "3"})
    assert outdated_sources(git, explained, entry) == []
    forgotten = repo.commit(files={"src/ui/deep/x.py": "3"})
    assert outdated_sources(git, forgotten, entry) == ["src/ui/deep/x.py"]
    # The earlier commit keeps its own answer.
    assert outdated_sources(git, merged, entry) == []
