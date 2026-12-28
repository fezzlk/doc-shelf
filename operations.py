"""What bin/update_operations.py recorded, prepared for the page.

An answer older than an hour is shown as unconfirmed, never as current.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from living import CONFIRMED_FOR, local_time

DONE, MISSING, OUT_OF_SCOPE, UNKNOWN = "done", "missing", "none", "unknown"
SETUP = ["ドメイン", "自動デプロイ", "ログ", "停止の通知", "エラーの通知", "バックアップ", "検証環境", "費用の上限"]
MAX_INSTANCES = 10  # More than this is not a limit on the cost.
FAILED = {"FAILURE", "INTERNAL_ERROR", "TIMEOUT", "EXPIRED"}
DAYS = {"SUNDAY": "日", "MONDAY": "月", "TUESDAY": "火", "WEDNESDAY": "水",
        "THURSDAY": "木", "FRIDAY": "金", "SATURDAY": "土"}
JOBS = {"ok": (DONE, ""), "failed": (MISSING, "・前回は失敗"), "unloaded": (MISSING, "・登録されていない")}
CHECKED_FOR = timedelta(hours=49)  # The checklists are judged once a day.
CHECKLISTS = json.loads((Path(__file__).parent / "checklists.json").read_text("utf-8"))
TRIAL = re.compile(r"-(verification|staging)$")


def parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def shown(value: str | None) -> str:
    return local_time(parse(value)) if value else ""


def log_link(run: dict) -> str:
    query = (f'resource.type="cloud_run_revision"\nresource.labels.service_name="{run["service"]}"\n'
             f'resource.labels.location="{run["region"]}"')
    return f"https://console.cloud.google.com/logs/query;query={quote(query, safe='')}?project={quote(run['project'])}"


def unconfirmed(section: dict | None, now: datetime) -> str:
    """Why this section cannot be shown as current, or nothing."""
    checked = parse((section or {}).get("checked_at"))
    if checked is None:
        return "まだ確認できていません"
    return f"{local_time(checked)} の確認が最後です" if now - checked >= CONFIRMED_FOR else ""


# --- The setup of a product: each answer is (state, words) --------------------

def domain(run: dict) -> tuple[str, str]:
    ready = [d["name"] for d in run["domains"] if d["ready"]]
    waiting = [f"{d['name']} が有効になっていません" for d in run["domains"] if not d["ready"]]
    if ready or waiting:
        return DONE if ready else MISSING, "、".join(ready + waiting)
    return MISSING, "run.app のまま" if run.get("project") else "github.io のまま"


def deployment(run: dict, triggers: list[dict], git: dict) -> tuple[str, str]:
    active = [t for t in triggers if not t["disabled"]]
    if not active:
        return MISSING, "止めてあります" if triggers else "なし"
    words = [f"{active[0]['branch']} に入ると自動で本番へ"]
    if run.get("deployed_at"):
        words.append(f"今の版は {shown(run['deployed_at'])}")
    words += [f"直近のビルドは失敗（{shown(t['built_at'])}）" for t in active if t["status"] in FAILED]
    if len(active) > 1:
        words.append("トリガーが重複: " + "、".join(t["name"] for t in active))
    if git.get("undeployed"):
        words.append(f"main に未デプロイ {git['undeployed']}件")
    if run.get("problem"):
        words.append(run["problem"])
    return DONE, "。".join(words)


def backup(databases: list[dict], wanted: str | None) -> tuple[str, str]:
    """Without a named production database, one copy missing means not done."""
    if not databases:
        return OUT_OF_SCOPE, "データベースなし"
    if wanted:
        databases = [d for d in databases if d["name"] == wanted]
        if not databases:
            return MISSING, f"{wanted} が見つかりません"
    without = [d["name"] for d in databases if not d["backups"]]
    if without:
        names = f"（{'、'.join(without)}）" if len(databases) > 1 else ""
        return MISSING, f"Firestore の自動バックアップなし{names}"
    plans = [f"{'毎週' + DAYS[b['day']] + '曜' if b['day'] else '毎日'}・{b['days']}日分を保存"
             for b in databases[0]["backups"]]
    return DONE, "、".join(plans)


def limit(count: int | None) -> tuple[str, str]:
    if not count:
        return MISSING, "上限の指定なし"
    return DONE if count <= MAX_INSTANCES else MISSING, f"最大{count}台"


def notice(names: list[str]) -> tuple[str, str]:
    return (DONE, "、".join(names)) if names else (MISSING, "なし")


def setup(item: dict, trial: dict | None, setting: dict, now: datetime) -> list[tuple[str, str]]:
    run = item["run"]

    def judge(section, answer):
        late = unconfirmed(item.get(section), now)
        try:
            state, words = answer()
        except KeyError:  # Never read since the product was found.
            return UNKNOWN, late or "まだ確認できていません"
        return (UNKNOWN, f"{late}（{words}）") if late else (state, words)

    def try_out():
        if not trial:
            return MISSING, "なし"
        triggers = trial.get("build", {}).get("triggers") or []
        return DONE, f"{triggers[0]['branch']} ブランチから自動" if triggers else trial["run"]["service"]

    first = [judge("run", lambda: domain(run)),
             judge("build", lambda: deployment(run, item["build"]["triggers"], item.get("git", {})))]
    if not run.get("project"):  # GitHub Pages has no server.
        return first + [(OUT_OF_SCOPE, "GitHub Pages では取れない"), (MISSING, "なし"), (OUT_OF_SCOPE, "サーバーなし"),
                        (OUT_OF_SCOPE, "データベースなし"), (MISSING, "なし"), (OUT_OF_SCOPE, "無料")]
    return first + [
        judge("logs", lambda: (DONE, f"{item['logs']['retention']}日分を保存")),
        judge("monitoring", lambda: notice(item["monitoring"]["stop"])),
        judge("monitoring", lambda: notice(item["monitoring"]["errors"])),
        judge("backup", lambda: backup(item["backup"]["databases"], setting.get("database"))),
        judge("run", try_out),
        judge("run", lambda: limit(run["max_instances"])),
    ]


# --- Checklists: an automatic answer, or what somebody saw ---------------------

def check(needs: str | None, rule: str | None, item: dict, setting: dict, answer: dict | None, review: dict | None,
          now: datetime) -> tuple[str, str]:
    if needs in {"server", "database"} and not item["run"].get("project"):
        return OUT_OF_SCOPE, "サーバーなし"
    if needs == "database" and item.get("backup", {}).get("databases") == []:
        return OUT_OF_SCOPE, "データベースなし"
    if needs == "visitors" and setting.get("private"):
        return OUT_OF_SCOPE, "自分専用"
    checked = parse((answer or {}).get("checked_at"))
    fresh = checked is not None and now - checked < CHECKED_FOR
    if fresh and answer["state"] == OUT_OF_SCOPE:
        return OUT_OF_SCOPE, answer["words"]
    # A record about an automatic answer counts only for that answer.
    if review and (review["about"] is None or fresh and review["about"] == answer["words"]):
        day = review["date"][5:].replace("-", "/")
        return review["state"], f"{review['words']}（{day} {review['by']}が確認）"
    if answer is None or checked is None:
        return UNKNOWN, (answer or {}).get("words") or (f"まだ調べていません。済みの条件: {rule}" if rule else "まだ調べていません")
    if not fresh:
        return UNKNOWN, f"{local_time(checked)} の確認が最後です（{answer['words']}）"
    return answer["state"], answer["words"]


def checklists(item: dict, setting: dict, answers: dict, reviews: dict, now: datetime) -> list[dict]:
    return [{"title": part["title"], "items": [
        [i["title"], *check(i.get("needs"), i.get("rule"), item, setting,
                          answers.get(i["id"]), reviews.get(i["id"]), now)]
        for i in part["items"]]} for part in CHECKLISTS]


# --- Products ------------------------------------------------------------------

def use_of(item: dict, trial: dict | None, now: datetime) -> dict:
    """Use of the real one, and errors of both."""
    late = unconfirmed(item.get("usage"), now)
    if late:
        return {"use": None, "errors": None, "error_count": 0, "use_note": late}
    use, count = {}, 0
    for hour in item["usage"]["hours"].values():
        for kind, number in hour.items():
            if kind == "エラー":
                count += number
            else:
                use[kind] = use.get(kind, 0) + number
    errors, note = [{**e, "where": ""} for e in item["usage"]["errors"]], ""
    if trial:
        late = unconfirmed(trial.get("usage"), now)
        if late:
            note = f"検証環境のエラーは {late}"
        else:
            count += sum(hour.get("エラー", 0) for hour in trial["usage"]["hours"].values())
            errors += [{**e, "where": "検証環境"} for e in trial["usage"]["errors"]]
    errors.sort(key=lambda e: e["time"], reverse=True)
    return {"use": use, "error_count": count, "use_note": note,
            "errors": [{**e, "time": shown(e["time"])} for e in errors]}


def service(item: dict, trial: dict | None, setting: dict, folders: dict, checks: list, now: datetime) -> dict:
    run = item["run"]
    triggers = item.get("build", {}).get("triggers") or []
    repository = next((t["repository"] for t in triggers if t["repository"]), None)
    local = folders.get((repository or "").lower(), {})
    ready = [d["name"] for d in run["domains"] if d["ready"]]
    name = setting.get("domain") if setting.get("domain") in ready else next(iter(ready), None)
    links = [["本番", f"https://{name}/" if name else run["url"]]]
    if trial:
        links.append(["検証", trial["run"]["url"]])
    if repository:
        links.append(["GitHub", f"https://github.com/{repository}"])
    log = None
    if run.get("project"):
        log = log_link(run)
        links += [["Cloud", f"https://console.cloud.google.com/run/detail/{run['region']}/{run['service']}"
                            f"?project={run['project']}"], ["ログ", log]]
    touched = [parse(t) for t in (run.get("deployed_at"), local.get("touched")) if t]
    return {
        "name": setting.get("name", run["service"]), "stage": setting.get("stage", "公開中"),
        "touched": max(touched, default=None), "links": links + setting.get("links", []),
        "folder": local.get("folder"), "setup": setup(item, trial, setting, now), "jobs": [], "log": log, "checks": checks,
        **(use_of(item, trial, now) if run.get("project") else
           {"use": None, "errors": None, "error_count": 0, "use_note": ""}),
    }


def local_product(name: str, repository: dict, setting: dict) -> dict:
    """Something that is only on this Mac so far."""
    github = repository.get("repository")
    return {
        "name": setting.get("name", name), "stage": setting.get("stage", "未公開"),
        "touched": parse(repository.get("touched")), "folder": repository.get("folder"),
        "links": setting.get("links", []) + ([["GitHub", f"https://github.com/{github}"]] if github else []),
        "setup": None, "use": None, "errors": None, "error_count": 0, "use_note": "", "jobs": [], "log": None, "checks": [],
    }


def products_of(data: dict, answers: dict, reviews: dict, now: datetime) -> list[dict]:
    items, settings = data["products"], data.get("settings", {})
    repositories = data.get("repositories", [])
    folders = {r["repository"].lower(): r for r in reversed(repositories) if r["repository"]}
    trials = {key: TRIAL.sub("", key) for key in items if TRIAL.search(key) and TRIAL.sub("", key) in items}
    trial_of = {parent: items[key] for key, parent in trials.items()}
    found, tied = {}, set()
    for key, item in items.items():
        run = item["run"]
        for trigger in item.get("build", {}).get("triggers") or []:
            tied.add((trigger["repository"] or "").lower())
        if key in trials:
            continue
        setting = settings.get(f"{run.get('project', 'pages')}/{run['service']}", {})
        checks = checklists(item, setting, answers.get(key, {}), reviews.get(key, {}), now)
        product = service(item, trial_of.get(key), setting, folders, checks, now)
        if not setting.get("hide"):
            found[key] = product
    by_folder = {}
    for repository in repositories:
        name = Path(repository["folder"]).name
        if (repository["repository"] or "").lower() in tied:
            by_folder[name] = next((p for p in found.values() if p["folder"] == repository["folder"]), None)
        elif settings.get(name, {}).get("hide"):
            by_folder[name] = None
        else:
            by_folder[name] = found[name] = local_product(name, repository, settings.get(name, {}))
    for job in data.get("jobs", []):
        name = job["product"]
        if name not in by_folder:
            by_folder[name] = found[name] = local_product(name, {}, settings.get(name, {}))
        product = by_folder[name]
        if product is None:
            continue
        state, words = JOBS[job["state"]]
        product["jobs"].append([job["name"], job["when"] + words, state])
        if product["setup"] is None and "stage" not in settings.get(name, {}):
            product["stage"] = "Macの仕組み"
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    result = sorted(found.values(), key=lambda p: p["touched"] or oldest, reverse=True)
    return [{**p, "touched": local_time(p["touched"])[:10] if p["touched"] else ""} for p in result]


def read_other(path: Path) -> dict:
    """Without a file nothing was checked yet. A broken one is an error to show."""
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}


def read_operations(path: Path, now: datetime | None = None) -> dict:
    """The most recently touched first. "problem" says why there is nothing to show."""
    now = now or datetime.now(timezone.utc)
    empty = {"products": [], "items": SETUP, "checked": "", "old": False, "unread": []}
    try:
        data = json.loads(path.read_text("utf-8"))
        answers = read_other(path.with_name("checklists.json")).get("products", {})
        products = products_of(data, answers, read_other(path.with_name("reviews.json")), now)
        checked = parse(data["checked_at"])
        return {"products": products, "items": SETUP, "checked": local_time(checked),
                "old": now - checked >= CONFIRMED_FOR, "unread": data.get("problems", []), "problem": ""}
    except FileNotFoundError:
        return {**empty, "problem": "まだ記録がありません。"}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {**empty, "problem": "記録を読めません。"}
