"""Design documents that are versioned with their code (docs/design.toml).

They are read from Git at the deployed commit and at main, never copied.
"""
import json
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from check.design_docs import (
    Entry, Git, ManifestError, last_update, outdated_sources, unexplained)

CONFIRMED_FOR = timedelta(hours=1)


@dataclass(frozen=True)
class Deployment:
    commit: str | None
    deployed_at: str | None
    checked_at: datetime | None
    fresh: bool


@dataclass(frozen=True)
class Living:
    entry: Entry
    shown: str  # Commit whose document is opened first.
    production: bool
    confirmed: bool
    note: str
    deployed_at: str | None
    other: str | None  # Main, when its document differs from production.
    outdated: tuple[str, ...]
    updated: datetime | None


def local_time(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M")


def main_commit(repo: Path) -> str | None:
    """origin/main without starting a git process for every repository."""
    ref = "refs/remotes/origin/main"
    try:
        return (repo / ".git" / ref).read_text().strip()
    except OSError:
        pass
    try:
        for line in (repo / ".git/packed-refs").read_text().splitlines():
            commit, _, name = line.partition(" ")
            if name == ref:
                return commit
    except OSError:
        pass
    return None


def read_deployments(path: Path, now: datetime | None = None) -> dict[str, Deployment]:
    now = now or datetime.now(timezone.utc)
    try:
        data = json.loads(path.read_text("utf-8"))
        result = {}
        for name, item in data["repositories"].items():
            checked = datetime.fromisoformat(item["checked_at"]) if item.get("checked_at") else None
            result[name] = Deployment(
                item.get("commit"), item.get("deployed_at"), checked,
                fresh=checked is not None and now - checked < CONFIRMED_FOR)
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


# Everything below is keyed by full commit IDs, so cached answers stay true.

@lru_cache(maxsize=512)
def entries_at(repo: str, commit: str) -> tuple[Entry, ...]:
    return tuple(Git(repo).manifest(commit) or ())


@lru_cache(maxsize=512)
def has_commit(repo: str, commit: str) -> bool:
    try:
        Git(repo).run("cat-file", "-e", f"{commit}^{{commit}}")
        return True
    except subprocess.CalledProcessError:
        # Not cached: the next fetch may bring it.
        raise LookupError(commit) from None


@lru_cache(maxsize=512)
def updated_at(repo: str, commit: str, entry: Entry) -> datetime | None:
    git = Git(repo)
    found = last_update(git, commit, entry)
    return datetime.fromisoformat(git.text("show", "-s", "--format=%cI", found).strip()) if found else None


@lru_cache(maxsize=512)
def document_differs(repo: str, one: str, other: str, entry: Entry) -> bool:
    return any(entry.is_document(name) for name in Git(repo).changed(one, other))


@lru_cache(maxsize=512)
def outdated_at(repo: str, commit: str, main: str, entry: Entry) -> tuple[str, ...]:
    """A deployed commit may sit on a release branch, so follow main up to the
    fork and treat the rest as one change."""
    git = Git(repo)
    try:
        fork = git.text("merge-base", commit, main).strip()
    except subprocess.CalledProcessError:
        fork = commit
    if fork != commit and any(entry.is_document(name) for name in git.changed(fork, commit)):
        return ()
    extra = unexplained(git, fork, commit, entry) if fork != commit else []
    return tuple(sorted({*outdated_sources(git, fork, entry), *extra}))


@lru_cache(maxsize=1024)
def read_file(repo: str, commit: str, path: str) -> bytes | None:
    return Git(repo).read(commit, path)


def deployed_commit(repo: Path, deployment: Deployment | None) -> str | None:
    if not deployment or not deployment.commit:
        return None
    try:
        has_commit(str(repo), deployment.commit)
        return deployment.commit
    except LookupError:
        return None


def living_documents(repo: Path, deployment: Deployment | None) -> list[Living]:
    main = main_commit(repo)
    if not main:
        return []
    name = str(repo)
    production = deployed_commit(repo, deployment)
    result = []
    for entry in entries_at(name, main):
        if read_file(name, main, entry.path) is None:
            raise ManifestError(f"{entry.path} が main にありません。")
        in_production = bool(production) and read_file(name, production, entry.path) is not None
        if not deployment:
            note = "本番の確認対象に入っていません"
        elif not production:
            note = "本番の版を特定できません"
        elif not in_production:
            note = "本番の版にはまだこの設計書がありません"
        else:
            note = ""
        if deployment and not deployment.fresh:
            when = f"最後に確認: {local_time(deployment.checked_at)}" if deployment.checked_at else "未確認"
            note = f"{note}。{when}" if note else f"今の本番を確認できていません。{when}"
        shown = production if in_production else main
        result.append(Living(
            entry=entry,
            shown=shown,
            production=in_production,
            confirmed=bool(deployment and deployment.fresh),
            note=note,
            deployed_at=deployment.deployed_at if in_production else None,
            other=main if in_production and document_differs(name, production, main, entry) else None,
            outdated=outdated_at(name, shown, main, entry),
            updated=updated_at(name, shown, entry),
        ))
    return result


def readable(repo: Path, deployment: Deployment | None, commit: str, path: str) -> bytes | None:
    """A registered document or its asset, at main or at the deployed commit only."""
    main = main_commit(repo)
    production = deployed_commit(repo, deployment)
    if not main or commit not in {main, production}:
        return None
    entries = entries_at(str(repo), main) + entries_at(str(repo), commit)
    if not any(entry.is_document(path) for entry in entries):
        return None
    return read_file(str(repo), commit, path)
