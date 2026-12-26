#!/usr/bin/env python3
"""Keep design documents in step with the code they describe.

A repository lists its living design documents in docs/design.toml. A change
that touches the described code must also touch the document, or say why it
does not have to in a commit message:

    Design-Docs: none (reason)

Standard library only. Needs Python 3.11+ and git.
"""
import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache

MANIFEST = "docs/design.toml"
EXEMPTION = re.compile(r"^Design-Docs:[ \t]*none\b(.*)$", re.I | re.M)


class ManifestError(Exception):
    pass


@dataclass(frozen=True)
class Entry:
    path: str
    sources: tuple[str, ...]
    assets: tuple[str, ...] = ()

    def is_document(self, name: str) -> bool:
        return name == self.path or matches(name, self.assets)

    def is_source(self, name: str) -> bool:
        return matches(name, self.sources) and not self.is_document(name)


@lru_cache(maxsize=None)
def glob_regex(pattern: str) -> re.Pattern:
    """`*` stays inside one folder, `**` crosses folders."""
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:[^/]+/)*", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z", re.S)


def matches(name: str, patterns) -> bool:
    return any(glob_regex(pattern).match(name) for pattern in patterns)


def parse_manifest(text: str) -> list[Entry]:
    try:
        import tomllib
    except ModuleNotFoundError:
        raise ManifestError("Python 3.11 以上で実行してください。") from None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ManifestError(f"{MANIFEST} を読めません: {error}") from None
    documents = data.get("documents")
    if not isinstance(documents, list) or not documents:
        raise ManifestError(f"{MANIFEST} に [[documents]] がありません。")
    entries = []
    for number, item in enumerate(documents, 1):
        path, sources, assets = (item.get(k, d) for k, d in (("path", ""), ("sources", []), ("assets", [])))
        texts = [path, *sources, *assets] if isinstance(sources, list) and isinstance(assets, list) else [None]
        if not sources or not all(isinstance(t, str) and t for t in texts):
            raise ManifestError(f"{MANIFEST} の {number} 件目: path と sources（文字列の一覧）が必要です。")
        if any(t.startswith("/") or ".." in t.split("/") for t in texts):
            raise ManifestError(f"{MANIFEST} の {number} 件目: リポジトリ直下からの相対パスで書いてください。")
        entries.append(Entry(path, tuple(sources), tuple(assets)))
    if len({e.path for e in entries}) != len(entries):
        raise ManifestError(f"{MANIFEST} に同じ path が2回あります。")
    return entries


class Git:
    def __init__(self, folder: str):
        self.folder = str(folder)

    def run(self, *arguments: str) -> bytes:
        return subprocess.run(
            ["git", "-c", "safe.directory=*", "-c", "core.quotePath=false", "-C", self.folder, *arguments],
            check=True, capture_output=True,
        ).stdout

    def text(self, *arguments: str) -> str:
        return self.run(*arguments).decode("utf-8", errors="replace")

    def names(self, *arguments: str) -> list[str]:
        return [name for name in self.text(*arguments).split("\0") if name]

    def files(self, commit: str) -> list[str]:
        return self.names("ls-tree", "-r", "-z", "--name-only", commit)

    def read(self, commit: str, path: str) -> bytes | None:
        try:
            return self.run("cat-file", "blob", f"{commit}:{path}")
        except subprocess.CalledProcessError:
            return None

    def manifest(self, commit: str) -> list[Entry] | None:
        raw = self.read(commit, MANIFEST)
        return None if raw is None else parse_manifest(raw.decode("utf-8", errors="replace"))

    def changed(self, base: str, head: str) -> list[str]:
        # Without rename detection a moved file counts at both its old and new path.
        return self.names("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, head)


def exemption_reasons(message: str) -> list[str]:
    """Reasons given in a commit message; an empty string means none was written."""
    return [m.group(1).strip(" \t\r:：-()（）") for m in EXEMPTION.finditer(message)]


def unexplained(git: Git, base: str, head: str, entry: Entry) -> list[str]:
    """Source files changed between two commits with neither an update nor a reason.

    A reason covers its own commit and the earlier ones, so later code changes
    in the same pull request need their own answer.
    """
    changed = git.changed(base, head)
    sources = {name for name in changed if entry.is_source(name)}
    if not sources or any(entry.is_document(name) for name in changed):
        return []
    commits = git.text("rev-list", "--reverse", "--topo-order", f"{base}..{head}").split()
    remaining, explained = sources, False
    for commit in commits:
        parents = git.text("show", "-s", "--format=%P", commit).split()
        if any(exemption_reasons(git.text("show", "-s", "--format=%B", commit))):
            remaining, explained = set(), True
        elif explained and len(parents) == 1:
            remaining = remaining | (sources & set(git.changed(parents[0], commit)))
    return sorted(remaining)


def last_update(git: Git, commit: str, entry: Entry) -> str | None:
    """Newest first-parent step up to `commit` that touched the document."""
    specs = [f":(top,literal){entry.path}", *(f":(top,glob){asset}" for asset in entry.assets)]
    return git.text(
        "log", "-1", "--first-parent", "-m", "--format=%H", commit, "--", *specs).strip() or None


def outdated_sources(git: Git, commit: str, entry: Entry) -> list[str]:
    """Source files that changed after the document without an explanation."""
    updated = last_update(git, commit, entry)
    if not updated:
        return []
    found: set[str] = set()
    steps = git.text("rev-list", "--first-parent", "--parents", f"{updated}..{commit}").splitlines()
    for step in steps:
        step_commit, *parents = step.split()
        if parents:
            found.update(unexplained(git, parents[0], step_commit, entry))
    return sorted(found)


def check(folder: str, base: str, head: str) -> list[str]:
    git = Git(folder)
    head = git.text("rev-parse", "--verify", f"{head}^{{commit}}").strip()
    base = git.text("merge-base", base, head).strip()
    entries = git.manifest(head)
    if entries is None:
        return [f"{MANIFEST} がありません。"]
    problems = []
    files = git.files(head)
    known = set(files)
    for entry in entries:
        if entry.path not in known:
            problems.append(f"{MANIFEST}: {entry.path} がありません。")
        for pattern in entry.sources + entry.assets:
            if not any(glob_regex(pattern).match(name) for name in files):
                problems.append(f"{MANIFEST}: {entry.path} の「{pattern}」に当てはまるファイルがありません。")
        # A document added by this change was written for the current code.
        if git.read(base, entry.path) is None:
            continue
        changed = unexplained(git, base, head, entry)
        if changed:
            shown = "\n".join(f"    - {name}" for name in changed[:10])
            more = f"\n    ほか {len(changed) - 10} 件" if len(changed) > 10 else ""
            problems.append(f"{entry.path} が直っていません。説明しているコードが変わっています。\n{shown}{more}")
    messages = git.text("log", "--format=%B%x00", f"{base}..{head}").split("\0")
    if any(not reason for message in messages for reason in exemption_reasons(message)):
        problems.append("「Design-Docs: none」に理由がありません。「Design-Docs: none（理由）」と書いてください。")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="設計書の直し忘れを調べます。")
    parser.add_argument("--repo", default=".", help="リポジトリの場所")
    parser.add_argument("--base", default="origin/main", help="比べる元（既定: origin/main）")
    parser.add_argument("--head", default="HEAD", help="調べるコミット（既定: HEAD）")
    options = parser.parse_args()
    try:
        problems = check(options.repo, options.base, options.head)
    except ManifestError as error:
        problems = [str(error)]
    except subprocess.CalledProcessError as error:
        print(f"git を実行できません: {error.stderr.decode(errors='replace').strip()}", file=sys.stderr)
        return 2
    if not problems:
        print("設計書の直し忘れはありません。")
        return 0
    print("\n\n".join(problems))
    print(
        "\n直し方:\n"
        "  - 設計書の内容が変わるなら、同じPRで設計書（または画像）を直してコミットする\n"
        "  - 設計書に影響しないなら、コミットメッセージに次の1行を書く（空のコミットでもよい）\n"
        "      Design-Docs: none（理由）"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
