import json
import plistlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "bin"), str(HERE)]
import local_products  # noqa: E402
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
        "run": {"project": "p", "region": "r", "service": "alpha", "url": "https://alpha.run.app",
                "domains": [{"name": "alpha.example.com", "ready": True, "reason": ""}],
                "commit": "a" * 40, "deployed_at": "2026-12-27T15:15:30Z", "problem": None, "max_instances": 1},
        "build": {"triggers": [trigger]},
        "usage": {"hours": {"2026-12-27T01": {"ブラウザ": 1170}, "2026-12-27T02": {"ブラウザ": 4, "LINE": 2}}, "errors": []},
        "monitoring": {"checks": 1, "stop": ["down"], "errors": ["5xx"]},
        "backup": {"databases": [{"name": "(default)", "backups": [{"day": "SUNDAY", "days": 28}]}]},
        "logs": {"retention": 30},
        "git": {"undeployed": 0, "note": ""},
    }
    for name, change in changes.items():
        data[name] = {**data[name], **change}
    return {k: {**checked, **v} for k, v in data.items()}


def read(tmp_path, products, **state):
    if "run" in products:
        products = {"p/r/alpha": products}
    path = tmp_path / "operations.json"
    path.write_text(json.dumps({"checked_at": NOW.isoformat(), "products": products, **state}))
    return read_operations(path, NOW)


def setup_of(tmp_path, *args, **state):
    found = read(tmp_path, *args, **state)
    return dict(zip(found["items"], found["products"][0]["setup"]))


def test_everything_is_set_up(tmp_path):
    trial = item(run={"service": "alpha-verification"})
    found = setup_of(tmp_path, {"p/r/alpha": item(), "p/r/alpha-verification": trial})
    assert {state for state, _ in found.values()} == {"done"}
    assert found["バックアップ"][1] == "毎週日曜・28日分を保存"


@pytest.mark.parametrize("name, change, state, words", [
    ("ドメイン", {"run": {"domains": []}}, "missing", "run.app"),
    ("ドメイン", {"run": {"domains": [{"name": "x.example.com", "ready": False, "reason": ""}]}}, "missing", "x.example.com"),
    ("自動デプロイ", {"build": {"triggers": []}}, "missing", "なし"),
    ("自動デプロイ", {"git": {"undeployed": 3}}, "done", "main に未デプロイ 3件"),
    ("自動デプロイ", {"run": {"problem": "本番が複数の版に分かれています"}}, "done", "複数の版"),
    ("停止の通知", {"monitoring": {"stop": []}}, "missing", "なし"),
    ("エラーの通知", {"monitoring": {"errors": []}}, "missing", "なし"),
    ("バックアップ", {"backup": {"databases": []}}, "none", "データベースなし"),
    ("検証環境", {}, "missing", "なし"),
    ("費用の上限", {"run": {"max_instances": 100}}, "missing", "最大100台"),
    ("費用の上限", {"run": {"max_instances": None}}, "missing", "指定なし"),
])
def test_setup(tmp_path, name, change, state, words):
    found = setup_of(tmp_path, item(**change))[name]
    assert found[0] == state and words in found[1]


@pytest.mark.parametrize("changes, state, words", [
    ([{"status": "FAILURE"}], "done", "失敗"),
    ([{"disabled": True}], "missing", "止めて"),
    ([{}, {"name": "second"}], "done", "重複"),
])
def test_deployment_from_triggers(tmp_path, changes, state, words):
    base = item()["build"]["triggers"][0]
    found = setup_of(tmp_path, item(build={"triggers": [{**base, **c} for c in changes]}))["自動デプロイ"]
    assert found[0] == state and words in found[1]


def test_one_of_several_databases_without_a_copy(tmp_path):
    copy = [{"day": None, "days": 7}]
    several = item(backup={"databases": [{"name": "main", "backups": copy}, {"name": "test", "backups": []}]})
    state, words = setup_of(tmp_path, several)["バックアップ"]
    assert state == "missing" and "test" in words
    named = setup_of(tmp_path, several, settings={"p/alpha": {"database": "main"}})
    assert named["バックアップ"] == ("done", "毎日・7日分を保存")
    gone = setup_of(tmp_path, several, settings={"p/alpha": {"database": "other"}})
    assert gone["バックアップ"][0] == "missing"


def test_verification_joins_its_product(tmp_path):
    error = {"time": "2026-12-27T01:00:00Z", "status": 502, "method": "POST", "path": "/x"}
    trial = item(run={"service": "alpha-staging", "url": "https://staging.run.app"},
                 usage={"hours": {"2026-12-27T01": {"ブラウザ": 50, "エラー": 1}}, "errors": [error]})
    found = read(tmp_path, {"p/r/alpha": item(), "p/r/alpha-staging": trial})["products"]
    assert len(found) == 1 and ["検証", "https://staging.run.app"] in found[0]["links"]
    assert found[0]["use"] == {"ブラウザ": 1174, "LINE": 2}  # Trying it out is not use.
    assert found[0]["error_count"] == 1 and found[0]["errors"][0]["where"] == "検証環境"
    assert len(read(tmp_path, {"p/r/alpha-staging": trial})["products"]) == 1  # Alone, it is not hidden.


def test_old_answers_are_not_shown_as_current(tmp_path):
    product = read(tmp_path, item(age=timedelta(hours=2)))["products"][0]
    assert {state for state, _ in product["setup"]} == {"unknown"}
    assert "30日分" in product["setup"][2][1] and "確認が最後です" in product["setup"][2][1]
    assert product["use"] is None and product["errors"] is None and product["use_note"]


def test_unread_section_is_unknown_not_zero(tmp_path):
    broken = item()
    broken["usage"] = broken["monitoring"] = {"checked_at": None, "error": "403"}
    product = read(tmp_path, broken)["products"][0]
    assert product["use"] is None and "まだ確認できていません" in product["use_note"]
    assert [state for state, _ in product["setup"]][3:5] == ["unknown", "unknown"]


def test_repositories_and_jobs(tmp_path):
    def repository(name, touched):
        return {"folder": f"/r/{name}", "repository": f"me/{name}", "touched": touched}
    def job(product, state="ok"):
        return {"product": product, "name": "仕事", "when": "毎日9:00", "state": state}
    found = read(
        tmp_path, item(),
        repositories=[repository("alpha", "2026-12-20T00:00:00Z"), repository("new", "2026-12-28T00:00:00+09:00"),
                      repository("tool", "2026-12-01T00:00:00Z"), repository("notes", None)],
        jobs=[job("tool", "failed"), job("alpha"), job("notes"), job("elsewhere")],
        settings={"notes": {"hide": True}})["products"]
    assert [p["name"] for p in found] == ["alpha", "new", "tool", "elsewhere"]
    alpha, new, tool, elsewhere = found
    assert alpha["folder"] == "/r/alpha" and alpha["jobs"] and alpha["stage"] == "公開中"
    assert new["stage"] == "未公開" and new["setup"] is None
    assert tool["stage"] == "Macの仕組み" and tool["jobs"] == [["仕事", "毎日9:00・前回は失敗", "missing"]]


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
    read(tmp_path, item(), problems=["q のサービスを読めません"],
         settings={"p/alpha": {"name": "</script><b>x"}})
    text = client(tmp_path).get("/ops").text
    assert "</script><b>x" not in text and "\\u003cb\\u003ex" in text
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
    assert collector.monitoring_of(a, checks, policies) == {"checks": 1, "stop": ["down"], "errors": []}
    assert collector.monitoring_of(b, checks, policies) == {"checks": 0, "stop": [], "errors": []}


def test_check_without_an_alert_tells_nobody():
    checks = [{"name": "projects/p/uptimeCheckConfigs/id1", "monitoredResource": {"labels": {"host": "a.run.app"}}}]
    a = {"service": "a", "url": "https://a.run.app", "domains": []}
    for policies in [], [{"displayName": "down", "enabled": False, "conditions": [{"filter": 'check_id="id1"'}]}]:
        assert collector.monitoring_of(a, checks, policies) == {"checks": 1, "stop": [], "errors": []}


def entry(time, status=200, agent="Mozilla/5.0 (iPhone)", url="https://a.run.app/"):
    return {"timestamp": time, "resource": {"labels": {"service_name": "a", "location": "r"}},
            "httpRequest": {"status": status, "userAgent": agent, "requestUrl": url, "requestMethod": "GET",
                            "remoteIp": "192.0.2.1"}}


def test_usage_keeps_nothing_about_the_visitor():
    agents = ["Mozilla/5.0 (iPhone)", "LineBotWebhook/2.0", "Claude-User", "curl/8", "Mozilla/5.0 (compatible; Googlebot/2.1)"]
    entries = [entry("2026-12-27T01:00:00.123456789Z", agent=a) for a in agents]
    entries.append(entry("2026-12-27T01:10:00Z", 404))
    entries.append(entry("2026-12-27T01:20:00Z", 500, url="https://a.run.app/users/U1234567890abcdef1234/edit?token=SECRET"))
    found = collector.add_usage(None, entries, NOW)
    assert found["hours"] == {"2026-12-27T01": {"ブラウザ": 1, "LINE": 1, "Claude": 1, "エラー": 1}}
    assert found["errors"][0]["path"] == "/users/…/edit"
    text = json.dumps(found)
    assert not any(secret in text for secret in ("SECRET", "192.0.2.1", "iPhone", "U1234567890"))


def test_usage_drops_what_is_older_than_a_week():
    old = {"hours": {"2026-12-01T01": {"ブラウザ": 9}, "2026-12-27T01": {"ブラウザ": 1}},
           "errors": [{"time": "2026-12-01T01:00:00Z"}]}
    found = collector.add_usage(old, [entry("2026-12-27T01:30:00Z")], NOW)
    assert found["hours"] == {"2026-12-27T01": {"ブラウザ": 2}} and found["errors"] == []


def test_a_request_is_never_counted_twice(monkeypatch):
    """One service is up to date, and the other one makes us read the whole week again."""
    recent = datetime.now(timezone.utc) - timedelta(hours=3)
    before = {("a", "r"): {"through": recent.isoformat(), "hours": {}}, ("b", "r"): None}
    times = [(recent + timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ") for m in (-5, 5)]
    monkeypatch.setattr(collector, "get", lambda *_: {"entries": [entry(t) for t in times]})
    services = [{"service": name, "region": "r"} for name in "ab"]
    found = collector.read_usage("p", services, "t", before)
    assert sum(h["ブラウザ"] for h in found[("a", "r")]["hours"].values()) == 1
    assert found[("b", "r")]["hours"] == {}


def test_busy_answer_is_tried_again(monkeypatch):
    answers = ['{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}', '{"ok": 1}']
    monkeypatch.setattr(collector, "run", lambda *_, **__: answers.pop(0))
    monkeypatch.setattr(collector.time, "sleep", lambda _: None)
    assert collector.get("https://example.com") == {"ok": 1}


@pytest.mark.parametrize("plist, words", [
    ({"StartInterval": 900}, "15分ごと"), ({"StartInterval": 14400}, "4時間ごと"), ({"KeepAlive": True}, "常時"),
    ({"StartCalendarInterval": {"Hour": 7, "Minute": 0}, "StartInterval": 900}, "毎日7:00、15分ごと"),
    ({"StartCalendarInterval": [{"Weekday": 5, "Hour": 21}]}, "金曜21:00"), ({}, "ログイン時"),
])
def test_schedule(plist, words):
    assert local_products.schedule(plist) == words


def test_jobs_of_other_programs_are_left_out(tmp_path, monkeypatch):
    def save(label, program):
        (tmp_path / (label + ".plist")).write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": [program]}))
    save("mine", str(local_products.REPOS / "alpha/run.sh"))
    save("named", "/bin/x")
    save("other", "/bin/y")
    (tmp_path / "broken.plist").write_text("x")
    printed = "\tstate = not running\n\tlast exit code = 1\n"
    monkeypatch.setattr(local_products, "run", lambda *_: printed)
    jobs = local_products.read_jobs({"named": {"product": "beta", "name": "名前"}}, tmp_path)
    assert [(j["product"], j["name"], j["state"]) for j in jobs] == [
        ("alpha", "mine", "failed"), ("beta", "名前", "failed")]


@pytest.mark.parametrize("remote", [
    "https://github.com/me/alpha.git", "git@github.com:me/alpha.git", "https://github.com/me/alpha\n"])
def test_repository_name(remote):
    assert local_products.repository_name(remote) == "me/alpha"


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


def test_missing_clone_is_not_zero():
    products = {"k": {"run": {"commit": "a" * 40}, "build": {"triggers": [{"repository": "me/x", "folder": ""}]}}}
    collector.compare(products, {}, {})
    assert products["k"]["git"]["undeployed"] is None and "クローン" in products["k"]["git"]["note"]


def test_token_never_reaches_the_arguments(monkeypatch):
    seen = {}
    def fake(command, **options):
        seen.update(command=command, input=options["input"])
        return subprocess.CompletedProcess(command, 0, b"{}", b"")
    monkeypatch.setattr(subprocess, "run", fake)
    collector.get("https://example.com", "SECRET")
    assert "SECRET" not in " ".join(seen["command"]) and b"SECRET" in seen["input"]
