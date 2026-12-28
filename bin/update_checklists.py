#!/usr/bin/env python3
"""Judge the checklist items that settings and public pages can answer, once a day.

Runs on the host after update_operations.py, whose list of products it uses.
Only reads: public pages, Google Cloud, GitHub and local clones. Never prints or
records the value of a variable or of a found secret. Works with Python 3.8+.
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from check_site import DONE, MISSING, OUT_OF_SCOPE, judge_site
from common import HERE, STATE_DIR, now, read_state, run, write_state
from update_operations import STATE as OPERATIONS
from update_operations import Disabled, get

STATE = STATE_DIR / "checklists.json"
UNKNOWN = "unknown"
TRIAL = re.compile(r"-(verification|staging)$")
SECRETS = {
    "Google APIキー": r"AIza[0-9A-Za-z_-]{35}",
    "GitHub トークン": r"gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,}",
    "AI の APIキー": r"sk-(proj-|ant-)?[A-Za-z0-9_-]{40,}",
    "AWS キー": r"AKIA[0-9A-Z]{16}",
    "Slack トークン": r"xox[abprs]-[A-Za-z0-9-]{20,}",
    "秘密鍵": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "Google クライアントシークレット": r"GOCSPX-[A-Za-z0-9_-]{28}",
    "Tailscale キー": r"tskey-[a-z]+-[A-Za-z0-9-]{20,}",
    "Linear キー": r"lin_api_[A-Za-z0-9]{40}",
}
NAMED = r"(SECRET|TOKENS?|PASSWORD|_KEY|CREDENTIALS?)"
IN_ENV = r"""^[+ ]?\s*(export )?[A-Z_]*%s\s*=\s*["']?[A-Za-z0-9+/=_-]{16,}""" % NAMED
TESTS = re.compile(r"pytest|unittest|vitest|jest|playwright test|(npm|pnpm|yarn)( run)? test|(flutter|go|cargo) test")


class GitHubError(RuntimeError):
    pass


def github(path, token):
    data = get("https://api.github.com/repos/" + path, token)
    if isinstance(data, dict) and "documentation_url" in data and "message" in data:
        raise GitHubError(data["message"])
    return data


# --- Security -------------------------------------------------------------------

def secrets_in(log):
    """{(kind, file)} from "git log -p". The found text itself goes nowhere."""
    found, path = set(), ""
    for line in log.splitlines():
        if line.startswith("+++ "):
            path = line[6:]
        elif line.startswith("+"):
            found |= {(kind, path) for kind, pattern in SECRETS.items() if re.search(pattern, line)}
            name = path.rsplit("/", 1)[-1]
            if name.startswith(".env") and not re.search(r"example|sample|template", name) and re.search(IN_ENV, line):
                found.add(("環境変数の値", path))
    return found


def secret_history(folder, repository, token):
    pattern = "|".join(SECRETS.values())
    base = ("git", "-C", folder, "log", "--remotes", "-p", "-U0", "--no-color", "--no-textconv", "--format=")
    log = run(*base, "-E", "-G", pattern) + run(*base, "--", ".env*", "**/.env*")
    words = ["%s（%s）" % found for found in sorted(secrets_in(log))]
    try:
        alerts = github(repository + "/secret-scanning/alerts?state=open&per_page=100&hide_secret=true", token)
        if alerts:
            words.append("GitHub の警告 %d件（%s）" % (
                len(alerts), "、".join(sorted({a["secret_type_display_name"] for a in alerts}))))
    except GitHubError:  # Not turned on. The history was read anyway.
        pass
    return (MISSING, "見つかったもの: " + "、".join(words)) if words else (DONE, "履歴に見つからない")


def variables(service):
    names = [e["name"] for c in service["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])
             if "valueFrom" not in e and re.search(NAMED + "$", e["name"])]
    return (MISSING, "直接書かれている: " + "、".join(names)) if names else (DONE, "名前から秘密と分かる変数は、直接書かれていない")


def account(service, policy):
    email = service["spec"]["template"]["spec"].get("serviceAccountName", "")
    roles = [b["role"] for b in policy.get("bindings", [])
             if b["role"] in ("roles/owner", "roles/editor") and "serviceAccount:" + email in b["members"]]
    shared = re.match(r"\d+-compute@", email)
    if not roles and not shared:
        return DONE, email.split("@")[0]
    return MISSING, "、".join((["共用の初期アカウントのまま"] if shared else [])
                             + (["強い権限がある（%s）" % "、".join(roles)] if roles else []))


def database_rules(project, token):
    base = "https://firebaserules.googleapis.com/v1/"
    try:
        releases = get(base + "projects/%s/releases" % project, token, project=project).get("releases", [])
    except Disabled:
        releases = []
    names = {r["rulesetName"] for r in releases if "/releases/cloud.firestore" in r["name"]}
    if not names:
        return DONE, "外向けの規則がなく、拒否される"
    for name in names:
        for file in get(base + name, token, project=project)["source"]["files"]:
            allowed = re.findall(r"\ballow\b[^;]*;", re.sub(r"//.*", "", file["content"]))
            if any(not re.search(r":\s*if\s+false\s*;$", rule) for rule in allowed):
                return MISSING, "規則で許している操作がある"
    return DONE, "規則ですべて拒否"


def weaknesses(repository, token):
    try:
        alerts = github(repository + "/dependabot/alerts?state=open&per_page=100", token)
    except GitHubError as error:
        if "disabled" in str(error):
            return UNKNOWN, "GitHub の Dependabot alerts が無効で、調べられない"
        raise
    grave = [a for a in alerts if a["security_advisory"]["severity"] in ("high", "critical")]
    return (MISSING, "重大なもの %d件" % len(grave)) if grave else (DONE, "重大なものなし")


# --- Development and operation ----------------------------------------------------

def runs_for_changes(workflow):
    """For pull requests, or for pushes that are not limited to some branches."""
    head = re.split(r"^jobs:", workflow, flags=re.M)[0]
    push = re.search(r"^  push:(.*(?:\n(?:    .*|\s*))*)", head, re.M)
    limited = push and re.search(r"^    (branches|tags):", push.group(1), re.M) and not re.search(r"\*\*", push.group(1))
    return bool(re.search(r"\bpull_request\b", head) or (push and not limited)
                or re.search(r"^on:.*\bpush\b", head, re.M))


def test_workflows(folder):
    git = ("git", "-C", folder)
    files = run(*git, "ls-tree", "-r", "--name-only", "origin/main", ".github/workflows").split()
    texts = [run(*git, "show", "origin/main:" + f) for f in files if f.endswith((".yml", ".yaml"))]
    return [t for t in texts if runs_for_changes(t) and TESTS.search(t)]


def tests(folder, repository, token):
    if not test_workflows(folder):
        return MISSING, "PR で動くテストがない"
    checks = github(repository + "/commits/main/check-runs?per_page=100&filter=latest", token)["check_runs"]
    checks = [c for c in checks if c["app"]["slug"] == "github-actions"]
    bad = sorted({c["name"] for c in checks if c["conclusion"] not in (None, "success", "neutral", "skipped")})
    if bad:
        return MISSING, "main の直近が成功していない: " + "、".join(bad)
    if not checks or any(c["conclusion"] is None for c in checks):
        return UNKNOWN, "main の直近の結果がまだない"
    return DONE, "PR で動き、main の直近は成功"


def protection(repository, token):
    try:
        rules = github(repository + "/rules/branches/main", token)
    except GitHubError as error:
        if "Upgrade" in str(error):
            return MISSING, "非公開のリポジトリは、無料プランでは設定できない"
        raise
    required = [c["context"] for r in rules if r["type"] == "required_status_checks"
                for c in r["parameters"]["required_status_checks"]]
    branch = github(repository + "/branches/main", token)
    required += branch.get("protection", {}).get("required_status_checks", {}).get("contexts", [])
    if any(re.search(r"test|^ci|build|check|e2e", name, re.I) for name in required):
        return DONE, "必須: " + "、".join(sorted(set(required)))
    return MISSING, "テストが必須になっていない" + ("（必須は %s だけ）" % "、".join(sorted(set(required))) if required else "")


def design(folder):
    files = run("git", "-C", folder, "ls-tree", "-r", "--name-only", "origin/main").splitlines()
    found = [f for f in files if f == "docs/design.toml" or f.endswith("/docs/design.toml")]
    return (DONE, found[0]) if found else (MISSING, "docs/design.toml がない")


def single_trigger(triggers):
    names = [t["name"] for t in triggers]
    if len(names) > 1 or any("rmgpgab-" in n for n in names):
        return MISSING, "、".join(names)
    return DONE, names[0] if names else "トリガーなし"


def idle_cost(service):
    template = service["spec"]["template"]
    notes = {k.rsplit("/", 1)[1]: v for m in (service["metadata"], template["metadata"])
             for k, v in m.get("annotations", {}).items()}
    wrong = [words for words, bad in (
        ("最小台数が%s" % notes.get("minScale"), notes.get("minScale", "0") != "0"),
        ("CPUが常時", notes.get("cpu-throttling") == "false"),
        ("起動時のCPU増強", notes.get("startup-cpu-boost") == "true"),
        ("アクセスの固定", notes.get("sessionAffinity") == "true"),
        ("最長%s秒" % template["spec"].get("timeoutSeconds"), template["spec"].get("timeoutSeconds", 300) > 300),
    ) if bad]
    return (MISSING, "共通ルールと違う: " + "、".join(wrong)) if wrong else (DONE, "共通ルールどおり")


def old_images(image, token):
    match = re.match(r"([\w-]+)-docker\.pkg\.dev/([^/]+)/([^/]+)/", image)
    if not match:
        return UNKNOWN, "保存場所を読めない"
    found = get("https://artifactregistry.googleapis.com/v1/projects/%s/locations/%s/repositories/%s" % (
        match.group(2), match.group(1), match.group(3)), token)
    size = "今は %.1fGB" % (int(found.get("sizeBytes", 0)) / 1e9)
    active = found.get("cleanupPolicies") and not found.get("cleanupPolicyDryRun")
    return (DONE, "自動で消える。" + size) if active else (MISSING, "自動で消えない。" + size)


# --- One product --------------------------------------------------------------------

def judge(item, setting, folder, tokens, previous):
    """Answers of one product. What cannot be read keeps its last answer and time."""
    google, hub = tokens
    place = item["run"]
    triggers = item.get("build", {}).get("triggers") or []
    repository = next((t["repository"] for t in triggers if t["repository"]), None)
    found = {}

    def add(names, answer):
        try:
            answers = answer()
        except Exception as error:
            print("確認できません:", place["service"], names, error, file=sys.stderr)
            answers = {name: previous.get(name) or {"state": UNKNOWN, "words": "読めませんでした", "checked_at": None}
                       for name in names}
            found.update(answers)
            return
        for name, (state, words) in (answers if isinstance(answers, dict) else {names[0]: answers}).items():
            found[name] = {"state": state, "words": words, "checked_at": now()}

    definitions = json.loads((HERE / "checklists.json").read_text("utf-8"))
    site = [i["id"] for i in definitions[0]["items"]]
    automatic = [i["id"] for i in definitions[0]["items"] if i["how"] == "auto"]
    ready = [d["name"] for d in place["domains"] if d["ready"]]
    domain = setting.get("domain") if setting.get("domain") in ready else next(iter(ready), None)
    address = "https://%s/" % domain if domain else place["url"]

    def website():
        answer = judge_site(address)
        return {name: (OUT_OF_SCOPE, answer) for name in site} if isinstance(answer, str) else answer

    add(automatic, website)

    if repository:
        add(["S08"], lambda: weaknesses(repository, hub))
        add(["O04"], lambda: protection(repository, hub))
    if repository and folder:
        add(["S01"], lambda: secret_history(folder, repository, hub))
        add(["O03"], lambda: tests(folder, repository, hub))
        add(["O05"], lambda: design(folder))
    else:
        for name in ("S01", "O03", "O05"):
            add([name], lambda: (UNKNOWN, "手元にクローンがない"))
    if place.get("project"):
        try:
            service = get("https://run.googleapis.com/v1/projects/%s/locations/%s/services/%s" % (
                place["project"], place["region"], place["service"]), google)
        except Exception as error:
            service = error  # Each item below reports it.
        add(["S02"], lambda: variables(service))
        add(["S03"], lambda: account(service, get(
            "https://cloudresourcemanager.googleapis.com/v1/projects/%s:getIamPolicy" % place["project"], google,
            {"options": {"requestedPolicyVersion": 3}})))
        if (item.get("backup") or {}).get("databases"):
            add(["S06"], lambda: database_rules(place["project"], google))
        add(["O08"], lambda: single_trigger(triggers))
        add(["O09"], lambda: idle_cost(service))
        add(["O10"], lambda: old_images(place["image"], google))
    return found


def main():
    operations, before = read_state(OPERATIONS), read_state(STATE).get("products", {})
    folders = {r["repository"].lower(): r["folder"] for r in reversed(operations.get("repositories", []))
               if r["repository"]}
    tokens = run("gcloud", "auth", "print-access-token").strip(), run("gh", "auth", "token").strip()
    items = operations["products"]
    keys = [k for k in items if not (TRIAL.search(k) and TRIAL.sub("", k) in items)]

    def one(key):
        triggers = items[key].get("build", {}).get("triggers") or []
        repository = next((t["repository"] for t in triggers if t["repository"]), None)
        place = items[key]["run"]
        setting = operations.get("settings", {}).get("%s/%s" % (place.get("project", "pages"), place["service"]), {})
        return judge(items[key], setting, folders.get((repository or "").lower()), tokens, before.get(key, {}))

    with ThreadPoolExecutor(4) as pool:
        products = dict(zip(keys, pool.map(one, keys)))
    write_state(STATE, {"checked_at": now(), "products": products})
    print("%d件を調べました" % len(products))
    return 0


if __name__ == "__main__":
    sys.exit(main())
