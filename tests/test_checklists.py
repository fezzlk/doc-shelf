import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "bin"), str(HERE)]
import check_site  # noqa: E402
import record_check  # noqa: E402
import update_checklists as checker  # noqa: E402
from test_check import Repo  # noqa: E402
from test_operations import NOW, item, read  # noqa: E402

KEY = "p/r/alpha"


def shown(tmp_path, product, answers=None, reviews=None, **state):
    checked = {"checked_at": NOW.isoformat()}
    (tmp_path / "checklists.json").write_text(json.dumps(
        {"products": {KEY: {k: {**checked, **v} for k, v in (answers or {}).items()}}}))
    (tmp_path / "reviews.json").write_text(json.dumps({KEY: reviews or {}}))
    parts = read(tmp_path, product, **state)["products"][0]["checks"]
    return {title: (state, words) for part in parts for title, state, words in part["items"]}


def review(state, about=None):
    return {"state": state, "words": "見た", "by": "me", "date": "2026-12-28", "about": about}


def test_nothing_checked_is_unknown(tmp_path):
    parts = read(tmp_path, item())["products"][0]["checks"]
    assert [len(part["items"]) for part in parts] == [23, 9, 10]
    assert {state for part in parts for _, state, _ in part["items"]} == {"unknown"}


def test_answers_and_records(tmp_path):
    old = (NOW - timedelta(days=3)).isoformat()
    found = shown(tmp_path, item(), {
        "W01": {"state": "done", "words": "名前"}, "W02": {"state": "done", "words": "x", "checked_at": old},
    }, {"O01": review("done")})
    assert found["ページの名前"] == ("done", "名前")
    assert found["ファビコン"][0] == "unknown" and "確認が最後" in found["ファビコン"][1]
    assert found["README"] == ("done", "見た（12/28 meが確認）")


def test_condition_is_shown_until_somebody_looks(tmp_path):
    before = shown(tmp_path, item())["利用規約"]
    after = shown(tmp_path, item(), reviews={"W15": review("missing")})["利用規約"]
    assert before[0] == "unknown" and "入口" in before[1] and "リンク" in before[1]
    assert after == ("missing", "見た（12/28 meが確認）")


def test_record_about_an_answer_ends_with_it(tmp_path):
    records = {"S01": review("done", "見つかったもの: a")}
    same = shown(tmp_path, item(), {"S01": {"state": "missing", "words": "見つかったもの: a"}}, records)
    more = shown(tmp_path, item(), {"S01": {"state": "missing", "words": "見つかったもの: a、b"}}, records)
    assert same["秘密情報がGitにない"][0] == "done" and more["秘密情報がGitにない"][0] == "missing"


def test_out_of_scope(tmp_path):
    found = shown(tmp_path, item(backup={"databases": []}), settings={"p/alpha": {"private": True}})
    assert found["データを戻す練習"][0] == found["説明文"][0] == "none"
    assert found["ページの名前"][0] == found["実行アカウント"][0] == "unknown"


# --- Judging a site ---------------------------------------------------------------

GOOD = """<!doctype html><html lang="ja"><head><title>早い &amp; 楽</title><meta name="viewport" content="width=device-width">
<meta name="description" content="説明"><meta property="og:title" content="a"><meta property="og:description" content="b">
<meta property="og:image" content="/og.png"><link rel="icon" href="/i.png"><link rel="apple-touch-icon" href="/i.png">
<link rel="canonical" href="https://a.example.com/"><script src="/a/index-CzCjKpok.js"></script></head>""" + "あ" * 600
HEADERS = {"strict-transport-security": "max-age=1", "x-content-type-options": "nosniff", "x-frame-options": "DENY",
           "content-encoding": "br", "cache-control": "public, max-age=31536000"}


def site(home, missing=404, final=None):
    def read_page(url, follow=True):
        path = "/" + url.split("/", 3)[3]
        def page(status, kind, body, **more):
            return check_site.Page(status, final or url, {**HEADERS, "content-type": kind, **more}, body.encode())
        if not follow:
            return page(301, "text/html", "", location="https://a.example.com/")
        if path == "/":
            return page(200, "text/html; charset=utf-8", home)
        if missing == 200:  # An app that answers everything with its own page.
            return page(200, "text/html", home)
        kinds = {".png": "image/png", ".js": "text/javascript", ".txt": "text/plain", ".xml": "application/xml"}
        kind = kinds.get(Path(path).suffix)
        return page(200, kind, "<x>" * 600) if kind else page(404, "text/html", "ない")
    return check_site.judge_site("https://a.example.com/", read_page)


def test_good_site():
    found = site(GOOD)
    assert {name for name, (state, _) in found.items() if state != "done"} == set()
    assert found["W01"][1] == "早い & 楽"


def test_answer_200_is_not_enough():
    found = site(GOOD.replace('lang="ja"', 'lang="en"').replace("<title>早い &amp; 楽", "<title>frontend"), 200)
    for name in ("W01", "W02", "W03", "W04", "W08", "W09", "W10", "W18"):
        assert found[name][0] == "missing", name


def test_login_page_of_another_site_is_not_judged():
    assert "accounts.example.org" in site(GOOD, final="https://accounts.example.org/signin")


def test_judged_items_are_the_automatic_ones():
    parts = json.loads((HERE.parent / "checklists.json").read_text("utf-8"))
    assert set(site(GOOD)) == {i["id"] for i in parts[0]["items"] if i["how"] == "auto"}


# --- Judging settings ---------------------------------------------------------------

def test_found_secrets_are_never_repeated():
    value = "GOCSPX-" + "a1B2" * 7
    log = "\n".join([
        "+++ b/.env", "+GOOGLE_CLIENT_SECRET=" + value, "+LINE_CHANNEL_SECRET='0123456789abcdef0123'", "+DEBUG_TOKEN=",
        "+++ b/.env.example", "+API_KEY=0123456789abcdef0123", "+++ b/app.py", "-" + value])
    found = checker.secrets_in(log)
    assert found == {("Google クライアントシークレット", ".env"), ("環境変数の値", ".env")}
    assert value not in json.dumps(sorted(found))


def service(env=(), annotations=None, email="a-run@p.iam.gserviceaccount.com", timeout=300):
    return {"metadata": {"annotations": {}}, "spec": {"template": {
        "metadata": {"annotations": annotations or {}},
        "spec": {"serviceAccountName": email, "timeoutSeconds": timeout, "containers": [{"env": list(env)}]}}}}


def test_variables_show_names_only():
    state, words = checker.variables(service([
        {"name": "API_TOKEN", "value": "hidden"}, {"name": "B_SECRET", "valueFrom": {}}, {"name": "TOKEN_URL", "value": "x"}]))
    assert state == "missing" and words.endswith("API_TOKEN") and "hidden" not in words


def test_account():
    strong = {"bindings": [{"role": "roles/editor", "members": ["serviceAccount:1-compute@developer.gserviceaccount.com"]}]}
    assert checker.account(service(), strong)[0] == "done"
    assert checker.account(service(email="1-compute@developer.gserviceaccount.com"), strong)[0] == "missing"


@pytest.mark.parametrize("rule, state", [
    ("allow read, write: if false;", "done"), ("allow read: if true;", "missing"), ("allow read;", "missing"),
    ("allow write: if request.auth != null;", "missing"), ("// allow read;\nallow read: if false;", "done")])
def test_database_rules(monkeypatch, rule, state):
    def get(url, *_, **__):
        if url.endswith("/releases"):
            return {"releases": [{"name": "projects/p/releases/cloud.firestore", "rulesetName": "projects/p/rulesets/1"}]}
        return {"source": {"files": [{"content": rule}]}}
    monkeypatch.setattr(checker, "get", get)
    assert checker.database_rules("p", "t")[0] == state


@pytest.mark.parametrize("head, expected", [
    ("on: [push]\n", True), ("on:\n  pull_request:\n  push:\n    branches: [main]\n", True), ("on:\n  push:\n", True),
    ("on:\n  push:\n    branches:\n      - main\n  workflow_dispatch:\n", False),
    ("on:\n  push:\n    branches: ['**']\n", True), ("on:\n  schedule:\n    - cron: '0 0 * * *'\n", False)])
def test_workflow_for_changes(head, expected):
    assert checker.runs_for_changes(head + "jobs:\n  a:\n    steps:\n      - run: pytest\n") is expected


def test_required_check_must_be_a_test(monkeypatch):
    def answers(contexts):
        return lambda path, _: [] if "rules" in path else {
            "protection": {"required_status_checks": {"contexts": contexts}}}
    monkeypatch.setattr(checker, "github", answers(["design-docs"]))
    assert checker.protection("me/a", "t")[0] == "missing"
    monkeypatch.setattr(checker, "github", answers(["design-docs", "test (3.14)"]))
    assert checker.protection("me/a", "t")[0] == "done"


def test_idle_cost():
    assert checker.idle_cost(service())[0] == "done"
    state, words = checker.idle_cost(service(annotations={"run.googleapis.com/startup-cpu-boost": "true"}, timeout=3600))
    assert state == "missing" and "増強" in words and "3600" in words


def test_design_reads_main(tmp_path):
    repo = Repo(tmp_path / "alpha")
    head = repo.commit("1", files={"docs/design.toml": "x"})
    repo.git("update-ref", "refs/remotes/origin/main", head)
    assert checker.design(str(tmp_path / "alpha"))[0] == "done"


def test_failure_keeps_the_last_answer(monkeypatch):
    def fail(*_, **__):
        raise RuntimeError("503")
    for name in ("judge_site", "get", "github"):
        monkeypatch.setattr(checker, name, fail)
    before = {"O10": {"state": "done", "words": "前の答え", "checked_at": "then"}}
    product = item()
    product["run"]["image"] = "asia-docker.pkg.dev/p/r/a:1"
    found = checker.judge(product, {}, None, ("t", "t"), before)
    assert found["O10"]["words"] == "前の答え" and found["O10"]["checked_at"] == "then"
    assert found["W01"]["state"] == found["S03"]["state"] == "unknown"


def test_record(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(record_check, "STATE_DIR", tmp_path)
    shown(tmp_path, item(), {"S01": {"state": "missing", "words": "見つかった"}}, settings={"p/alpha": {"name": "アルファ"}})
    assert record_check.main(["アルファ", "S01", "done", "偽の値", "--by", "me"]) == 0
    assert record_check.main(["alpha", "O01", "done", "ある", "--by", "me"]) == 0
    saved = json.loads((tmp_path / "reviews.json").read_text())[KEY]
    assert saved["S01"]["about"] == "見つかった" and saved["O01"]["about"] is None
    assert "条件" not in capsys.readouterr().out
    assert record_check.main(["alpha", "W15", "missing", "リンクがない", "--by", "me"]) == 0
    assert "入口" in capsys.readouterr().out
    assert "絞れません" in record_check.main(["beta", "O01", "done", "ある", "--by", "me"])
    assert "項目" in record_check.main(["alpha", "X99", "done", "ある", "--by", "me"])
