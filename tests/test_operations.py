import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "bin"), str(HERE)]
import update_operations as collector  # noqa: E402
from app import create_app  # noqa: E402
from operations import read_operations  # noqa: E402
from test_check import Repo  # noqa: E402

NOW = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)


def item(age=timedelta(), **changes):
    checked = {"checked_at": (NOW - age).isoformat()}
    trigger = {"name": "deploy", "repository": "me/alpha", "branch": "main", "folder": "", "disabled": False,
               "status": "SUCCESS", "built_at": "2026-12-27T15:12:48.123456789Z"}
    data = {
        "name": "アルファ",
        "run": {"project": "p", "region": "r", "service": "alpha", "url": "https://alpha.run.app",
                "domains": [{"name": "alpha.example.com", "ready": True, "reason": ""}],
                "commit": "a" * 40, "deployed_at": "2026-12-27T15:15:30Z", "problem": None},
        "build": {"triggers": [trigger]},
        "requests": {"days": 7, "total": 1176, "errors": 0},
        "monitoring": {"uptime": [], "alerts": []},
        "logs": {"retention": 30},
        "git": {"undeployed": 0, "note": ""},
    }
    for name, change in changes.items():
        data[name] = {**data[name], **change}
    return {k: v if k == "name" else {**checked, **v} for k, v in data.items()}


def read(tmp_path, *items, **state):
    path = tmp_path / "operations.json"
    path.write_text(json.dumps({
        "checked_at": NOW.isoformat(), "products": {str(i): v for i, v in enumerate(items)}, **state}))
    return read_operations(path, NOW)


def test_healthy_product_needs_no_attention(tmp_path):
    product = read(tmp_path, item())["products"][0]
    assert product["attention"] == []
    assert product["urls"] == ["https://alpha.example.com/"]


@pytest.mark.parametrize("change, expected", [
    ({"requests": {"errors": 2}}, "5xx"),
    ({"run": {"domains": [{"name": "x.example.com", "ready": False, "reason": "CertificatePending"}]}}, "x.example.com"),
    ({"run": {"problem": "本番が複数の版に分かれています"}}, "複数の版"),
])
def test_attention(tmp_path, change, expected):
    assert expected in read(tmp_path, item(**change))["products"][0]["attention"][0]


@pytest.mark.parametrize("changes, expected", [
    ([{"status": "FAILURE"}], "失敗"),
    ([{"disabled": True}], "止めて"),
    ([{}, {"name": "second"}], "重複"),
])
def test_attention_from_triggers(tmp_path, changes, expected):
    base = item()["build"]["triggers"][0]
    found = read(tmp_path, item(build={"triggers": [{**base, **c} for c in changes]}))
    assert expected in found["products"][0]["attention"][0]


def test_products_needing_attention_come_first(tmp_path):
    found = read(tmp_path, {**item(), "name": "a"}, {**item(requests={"errors": 1}), "name": "z"})
    assert [p["name"] for p in found["products"]] == ["z", "a"]


def test_old_answers_are_not_shown_as_current(tmp_path):
    lines = read(tmp_path, item(age=timedelta(hours=2)))["products"][0]["attention"]
    assert len(lines) == 6 and "確認が最後です" in lines[0]


def test_unread_section_is_unknown_not_zero(tmp_path):
    broken = item()
    broken["requests"] = {"checked_at": None, "error": "403"}
    product = read(tmp_path, broken)["products"][0]
    assert product["requests"] is None
    assert "アクセス数を確認できていません" in product["attention"]


@pytest.mark.parametrize("content", [None, "{", "[]", '{"products": {"a": {}}, "checked_at": null}'])
def test_page_without_usable_record(tmp_path, content):
    path = tmp_path / "operations.json"
    if content:
        path.write_text(content)
    page = client(tmp_path).get("/ops")
    assert page.status_code == 200 and "update_operations.py" in page.text


def client(tmp_path):
    (tmp_path / "repos").mkdir(exist_ok=True)
    return TestClient(create_app(
        tmp_path / "repos", "/r", ["testserver"], tmp_path / "vendor", tmp_path / "d.json",
        tmp_path / "operations.json"))


def test_page_shows_and_escapes(tmp_path):
    read(tmp_path, {**item(git={"undeployed": 3}), "name": "<b>x"}, problems=["q のサービスを読めません"])
    text = client(tmp_path).get("/ops").text
    assert "&lt;b&gt;x" in text and "mainに未デプロイ 3件" in text and "1,176件" in text
    assert "q のサービスを読めません" in text
    assert "/ops" in client(tmp_path).get("/").text


# --- Collector ---------------------------------------------------------------

REGISTRY = "asia-docker.pkg.dev/p/deploy/"


def test_one_project_with_two_services():
    """The shorter name must not match the longer one."""
    def trigger(name):
        args = ["run", "deploy", "--image", "asia-docker.pkg.dev/$PROJECT_ID/deploy/%s:$COMMIT_SHA" % name]
        return {"name": name, "build": {"projectId": "p", "steps": [{"args": args}]}}
    services = [{"image": REGISTRY + "bot:abc1234"}, {"image": REGISTRY + "bot-verification:abc1234"}]
    triggers = [trigger("bot-verification"), trigger("bot")]
    names = [[t["name"] for t in collector.triggers_of(s, services, triggers)] for s in services]
    assert names == [["bot"], ["bot-verification"]]


def test_alert_for_another_service_is_left_out():
    checks = [{"name": "projects/p/uptimeCheckConfigs/id1", "displayName": "top",
               "monitoredResource": {"labels": {"host": "a.example.com"}}}]
    policies = [{"displayName": "down", "conditions": [{"filter": 'check_id="id1"'}]}]
    a = {"service": "a", "url": "https://a.run.app", "domains": [{"name": "a.example.com"}]}
    b = {"service": "b", "url": "https://b.run.app", "domains": []}
    assert collector.monitoring_of(a, checks, policies) == {"uptime": ["top"], "alerts": ["down"]}
    assert collector.monitoring_of(b, checks, policies) == {"uptime": [], "alerts": []}


@pytest.mark.parametrize("remote", [
    "https://github.com/me/alpha.git", "git@github.com:me/alpha.git", "https://github.com/me/alpha\n"])
def test_repository_name(remote):
    assert collector.repository_name(remote) == "me/alpha"


def test_failure_keeps_the_last_answer(monkeypatch):
    before = {"p/r/a": {"run": {"project": "p", "commit": "old", "checked_at": "then"}}}
    def fail(*_):
        raise RuntimeError("503")
    monkeypatch.setattr(collector, "read_services", fail)
    problems = []
    run = collector.read_project("p", "t", before, problems)["p/r/a"]["run"]
    assert (run["commit"], run["checked_at"], run["error"], len(problems)) == ("old", "then", "503", 1)


def test_undeployed_counts_only_the_deployed_folder(tmp_path):
    repo = Repo(tmp_path / "alpha")
    first = repo.commit("1", files={"web/a": "1", "b": "1"})
    repo.commit("2", files={"b": "2"})
    head = repo.commit("3", files={"web/a": "2"})
    repo.git("update-ref", "refs/remotes/origin/main", head)
    assert collector.undeployed(tmp_path / "alpha", first) == 2
    assert collector.undeployed(tmp_path / "alpha", first[:7], "web") == 1
    assert collector.undeployed(tmp_path / "alpha", head) == 0


def test_missing_clone_is_not_zero(monkeypatch):
    monkeypatch.setattr(collector, "clones", dict)
    products = {"k": {"run": {"commit": "a" * 40}, "build": {"triggers": [{"repository": "me/x", "folder": ""}]}}}
    collector.compare(products, {})
    assert products["k"]["git"]["undeployed"] is None and "クローン" in products["k"]["git"]["note"]


def test_token_never_reaches_the_arguments(monkeypatch):
    seen = {}
    def fake(command, **options):
        seen.update(command=command, input=options["input"])
        return subprocess.CompletedProcess(command, 0, b"{}", b"")
    monkeypatch.setattr(subprocess, "run", fake)
    collector.get("https://example.com", "SECRET")
    assert "SECRET" not in " ".join(seen["command"]) and b"SECRET" in seen["input"]
