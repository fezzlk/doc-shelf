import os
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))
from app import collect, create_app  # noqa: E402


def write(path: Path, text: str = "x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "repos"
    write(root / "alpha/.git/HEAD")
    write(root / "alpha/.env", "SECRET=1")
    write(root / "alpha/output/docs/20261226075144_flow.html", "<title>画面 &amp; 遷移</title>")
    write(root / "alpha/output/docs/set/20260101000000_plan.md", "---\na: 1\n---\n# `計画` 書\n![](img/a.png)")
    write(root / "alpha/output/docs/set/img/a.png")
    write(root / "alpha/output/docs/notes.json", "{}")
    write(root / "alpha/docs/map.drawio", "<mxfile/>")
    write(root / "alpha/output/report/20260202020202_調査.md", "見出しなし")
    write(root / "alpha/output/idea/20260303030303_i.md", "# 案")
    write(root / "alpha/output/tmp/skip.md", "# 対象外")
    write(root / "alpha-worktree/.git", "gitdir: elsewhere")
    write(root / "alpha-worktree/docs/dup.md", "# 重複")
    (root / "alpha-link").symlink_to(root / "alpha")
    write(tmp_path / "outside.md", "# 外")
    (root / "alpha/docs/escape.md").symlink_to(tmp_path / "outside.md")
    (root / "alpha/docs/linked").symlink_to(root / "alpha/output/tmp")
    return root


@pytest.fixture
def client(root, tmp_path):
    app = create_app(root, "/home/me/repos", ["testserver"], tmp_path / "vendor", tmp_path / "state.json",
                     tmp_path / "operations.json")
    return TestClient(app)


def test_collects_only_original_documents(root):
    found = {(d.title, d.category, d.kind) for d in collect(root, "/r")}
    assert found == {
        ("画面 & 遷移", "design", "html"),
        ("計画 書", "design", "md"),
        ("map", "design", "drawio"),
        ("調査", "report", "md"),
        ("案", "idea", "md"),
    }


def test_date_comes_from_name_then_mtime(root):
    os.utime(root / "alpha/docs/map.drawio", (0, 0))
    dates = {d.title: d.date for d in collect(root, "/r")}
    assert dates["画面 & 遷移"] == "2026-12-26 07:51"
    assert dates["map"].startswith(("1970-01-01", "1969-12-31"))
    assert collect(root, "/r")[0].title == "画面 & 遷移"


def test_reflects_changes_without_registration(root, client):
    path = root / "alpha/output/docs/new.md"
    assert "追加した資料" not in client.get("/").text
    write(path, "# 追加した資料")
    titles = lambda: {d.title for d in collect(root, "/r")}  # noqa: E731
    assert "追加した資料" in titles()
    write(path, "# 直したあとの資料")
    assert "直したあとの資料" in titles() and "追加した資料" not in titles()
    path.unlink()
    assert "直したあとの資料" not in titles()


def test_opens_documents_and_their_images(client):
    page = client.get("/d/alpha/output/docs/set/20260101000000_plan.md")
    assert page.status_code == 200
    assert "<h1><code>計画</code> 書</h1>" in page.text
    assert "a: 1" not in page.text
    assert client.get("/d/alpha/output/docs/set/img/a.png").status_code == 200
    html = client.get("/d/alpha/output/docs/20261226075144_flow.html")
    assert html.headers["content-type"].startswith("text/html")
    assert "attachment" not in html.headers.get("content-disposition", "")
    assert "attachment" in client.get("/d/alpha/docs/map.drawio").headers["content-disposition"]


def test_markdown_does_not_run_embedded_html(root, client):
    write(root / "alpha/docs/x.md", "<script>alert(1)</script>\n\n```mermaid\nA-->B\n```")
    page = client.get("/d/alpha/docs/x.md").text
    assert "<script>alert" not in page
    assert '<pre class="mermaid">A--&gt;B' in page


@pytest.mark.parametrize("path", [
    "alpha/.env",
    "alpha/docs/%2e%2e/.env",
    "alpha/docs/..%2f.env",
    "alpha/output/docs/%2e%2e/tmp/skip.md",
    "alpha/output/docs/notes.json",
    "alpha/output/tmp/skip.md",
    "alpha/docs/escape.md",
    "alpha/docs/linked/skip.md",
    "alpha-link/docs/map.drawio",
    "alpha-worktree/docs/dup.md",
    "%2e%2e/outside.md",
    "/etc/passwd",
    "alpha/docs/missing.md",
    "alpha/docs",
])
def test_refuses_everything_else(client, path):
    assert client.get("/d/" + path).status_code == 404


def test_refuses_unknown_host(client):
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
