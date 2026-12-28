#!/usr/bin/env python3
"""Record every product: where it is, how far it is set up, and how it is used.

Runs on the host like update_deployments.py. Finds the Cloud Run services of
every Google Cloud project the signed-in account can see, so a new product needs
no registration. Repositories and scheduled jobs of this Mac come from
local_products.py. Only reads. Works with Python 3.8+.

Each product is made of sections. A section that cannot be read keeps its last
confirmed value and time, plus the error.
"""
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from common import HERE, STATE_DIR, fetch, now, read_state, run, serving_commit, write_state
from local_products import read_jobs, read_repositories, repository_name

CONFIG = Path(os.environ.get("OPERATIONS_CONFIG", str(HERE / "operations.config.json")))
STATE = STATE_DIR / "operations.json"
DAYS = 7
ERRORS = 50  # Newest ones kept with their place.


class Disabled(Exception):
    """The project does not use this API, so there is nothing to show."""


def get(url, token=None, body=None, project=None):
    """The token goes through stdin so that it never shows in the process list.

    Some APIs look at the project of the sign-in unless "project" names another.
    """
    header = 'header = "Authorization: Bearer %s"\n' % token if token else ""
    if project:
        header += 'header = "X-Goog-User-Project: %s"\n' % project
    send = ("--json", json.dumps(body)) if body else ()
    for wait in (5, 20, None):
        data = json.loads(run(
            "curl", "--silent", "--show-error", "--max-time", "60", "-K", "-", *send, url, stdin=header))
        error = data.get("error") if isinstance(data, dict) else None
        if not error:
            return data
        if any(d.get("reason") == "SERVICE_DISABLED" for d in error.get("details", [])):
            raise Disabled()
        if error.get("code") not in (429, 503) or wait is None:
            raise RuntimeError("%s %s" % (error.get("code"), error.get("status")))
        time.sleep(wait)


def get_all(url, key, token):
    """Every page: a missing page would look like a missing product."""
    items, page = [], ""
    while True:
        data = get(url + (("&" if "?" in url else "?") + "pageToken=" + quote(page) if page else ""), token)
        items += data.get(key, [])
        page = data.get("nextPageToken") or data.get("metadata", {}).get("continue")
        if not page:
            return items


# --- Pure functions over API answers -----------------------------------------

def image_path(image):
    """An image without its tag or digest."""
    return re.sub(r"(@sha256:[0-9a-f]+|:[^/:]*)$", "", image)


def builds_image(build, image):
    """Whether this build made or deployed the image a service runs."""
    values = dict(build.get("substitutions", {}), PROJECT_ID=build.get("projectId", ""))
    texts = list(build.get("images") or [])
    for step in build.get("steps", []):
        texts += step.get("args", [])
    wanted = re.compile(re.escape(image_path(image)) + r"(?![\w./-])")
    for text in texts:
        text = re.sub(r"\$\{?([A-Z_][A-Z0-9_]*)\}?", lambda m: values.get(m.group(1), m.group(0)), text)
        if wanted.search(text):
            return True
    return False


def triggers_of(service, services, triggers):
    """Triggers deploying a service. A project may hold several services."""
    found = [t for t in triggers if t["build"] and builds_image(t["build"], service["image"])]
    if not found and len(services) == 1:
        found = triggers
    return [{key: value for key, value in t.items() if key != "build"} for t in found]


def domain(mapping):
    conditions = {c["type"]: c for c in mapping["status"].get("conditions", [])}
    ready = conditions.get("Ready", {})
    return {
        "name": mapping["metadata"]["name"],
        "ready": ready.get("status") == "True",
        "reason": ready.get("reason") or "",
    }


def monitoring_of(service, checks, policies):
    """Who would tell us: about an outage, and about errors."""
    hosts = {urlsplit(service["url"]).hostname} | {d["name"] for d in service["domains"]}
    ids = {c["name"].rsplit("/", 1)[1]: c for c in checks}
    own = {i for i, c in ids.items() if not c.get("disabled")
           and c.get("monitoredResource", {}).get("labels", {}).get("host") in hosts}
    stop, errors = [], []
    for policy in policies:
        if not policy.get("enabled", True):
            continue
        text = json.dumps(policy.get("conditions", []))
        watched = {i for i in ids if i in text}
        named = set(re.findall(r'service_name\s*=\s*\\"([^"\\]+)', text))
        if watched & own:
            stop.append(policy["displayName"])
        elif not watched and (not named or service["service"] in named):
            errors.append(policy["displayName"])
    return {"checks": len(own), "stop": stop, "errors": errors}


MACHINE = re.compile(
    r"bot\b|spider|crawl|curl|python|Go-http|node|axios|okhttp|Headless|scan|censys|monitor|preview|facebookexternalhit",
    re.I)


def visitor(agent):
    """What kind of person's use this is, or None for a machine."""
    if agent.startswith("LineBotWebhook"):
        return "LINE"
    if agent.startswith("Claude-User"):
        return "Claude"
    if agent.startswith("Mozilla") and not MACHINE.search(agent):
        return "ブラウザ"
    return None


def safe_path(url):
    """Where an error happened, without the query or anything that looks like an ID."""
    path = urlsplit(url).path or "/"
    return re.sub(r"/(?=[^/]*\d)[\w.~%-]{16,}(?=/|$)", "/…", path)[:120]


def add_usage(old, entries, end):
    """Add new requests to hourly counts. Keeps no address and no user agent."""
    first = (end - timedelta(days=DAYS)).strftime("%Y-%m-%dT%H")
    hours = {h: dict(c) for h, c in (old or {}).get("hours", {}).items() if h >= first}
    errors = [e for e in (old or {}).get("errors", []) if e["time"][:13] >= first]
    for entry in entries:
        request, hour = entry["httpRequest"], entry["timestamp"][:13]
        status = request.get("status", 0)
        if status >= 500:
            kind = "エラー"
            errors.append({"time": entry["timestamp"][:19] + "Z", "status": status,
                           "method": request.get("requestMethod", ""),
                           "path": safe_path(request.get("requestUrl", ""))})
        else:
            kind = visitor(request.get("userAgent", "")) if status < 400 else None
        if kind:
            counts = hours.setdefault(hour, {})
            counts[kind] = counts.get(kind, 0) + 1
    errors.sort(key=lambda e: e["time"], reverse=True)
    return {"days": DAYS, "through": end.isoformat(), "hours": hours, "errors": errors[:ERRORS]}


def moment(value):
    """A Google timestamp, which may have nanoseconds, for Python 3.8."""
    head, _, rest = value.rstrip("Z").partition(".")
    return datetime.fromisoformat("%s.%s+00:00" % (head, (rest + "000000")[:6]))


# --- Reading -----------------------------------------------------------------

def read_services(project, token):
    base = "https://run.googleapis.com/v1/projects/%s/locations/-/" % project
    try:
        items = get_all(base + "services", "items", token)
    except Disabled:
        return []
    mappings = get_all(base + "domainmappings", "items", token) if items else []
    services = []
    for item in items:
        name = item["metadata"]["name"]
        region = item["metadata"]["labels"]["cloud.googleapis.com/location"]
        service = {
            "project": project, "region": region, "service": name,
            "url": item["status"].get("url", ""),
            "image": item["spec"]["template"]["spec"]["containers"][0]["image"],
            "domains": [domain(m) for m in mappings
                        if m["spec"]["routeName"] == name
                        and m["metadata"]["labels"]["cloud.googleapis.com/location"] == region],
            "commit": None, "deployed_at": None, "problem": None,
            "max_instances": int(item["spec"]["template"]["metadata"].get("annotations", {}).get(
                "autoscaling.knative.dev/maxScale", 0)) or None,
        }
        try:
            service["commit"], _ = serving_commit(item)
        except RuntimeError as error:
            service["problem"] = str(error)
        revision = item["status"].get("latestReadyRevisionName")
        if revision and not service["problem"]:
            found = get("https://run.googleapis.com/v2/projects/%s/locations/%s/services/%s/revisions/%s" % (
                project, region, name, revision), token)
            service["deployed_at"] = found["createTime"]
        services.append(service)
    return services


def read_triggers(project, regions, token):
    result = []
    for region in ["global"] + sorted(regions):
        base = "https://cloudbuild.googleapis.com/v1/projects/%s/locations/%s/" % (project, region)
        try:
            triggers = get_all(base + "triggers", "triggers", token)
        except Disabled:
            return []
        for trigger in triggers:
            event = trigger.get("repositoryEventConfig") or {}
            source = trigger.get("github") or {}
            if event.get("repository"):
                remote = get("https://cloudbuild.googleapis.com/v2/" + event["repository"], token)["remoteUri"]
                repository = repository_name(remote)
            else:
                repository = "%s/%s" % (source["owner"], source["name"]) if source.get("name") else None
            query = urlencode({"pageSize": 1, "filter": 'trigger_id="%s"' % trigger["id"]})
            builds = get(base + "builds?" + query, token).get("builds", [])
            build = builds[0] if builds else None
            branch = ((event or source).get("push") or {}).get("branch", "")
            folder = os.path.dirname(trigger.get("filename", ""))
            result.append({
                "name": trigger["name"], "repository": repository,
                "branch": re.sub(r"^\^|\$$", "", branch), "folder": folder,
                "disabled": bool(trigger.get("disabled")),
                "status": build["status"] if build else None,
                "built_at": build["createTime"] if build else None,
                "build": build,
            })
    return result


def read_usage(project, services, token, before):
    """Requests since the last time, for every service of a project at once."""
    # The newest entries may still be on their way.
    end = datetime.now(timezone.utc) - timedelta(minutes=2)
    oldest = end - timedelta(days=DAYS)
    since = {key: max(datetime.fromisoformat(old["through"]), oldest) if (old or {}).get("through") else oldest
             for key, old in before.items()}
    stamp = "%Y-%m-%dT%H:%M:%S.%fZ"
    machines = " OR ".join('httpRequest.userAgent:"%s"' % agent
                           for agent in ("Google-Cloud-Scheduler", "GoogleStackdriverMonitoring"))
    body = {
        "resourceNames": ["projects/" + project], "pageSize": 1000,
        "filter": 'resource.type="cloud_run_revision" AND logName="projects/%s/logs/run.googleapis.com%%2Frequests"'
                  ' AND timestamp>="%s" AND timestamp<"%s" AND (httpRequest.status>=500 OR NOT (%s))' % (
                      project, min(since.values()).strftime(stamp), end.strftime(stamp), machines)}
    entries = []
    while True:
        data = get("https://logging.googleapis.com/v2/entries:list", token, body)
        entries += data.get("entries", [])
        if not data.get("nextPageToken"):
            break
        body["pageToken"] = data["nextPageToken"]
    result = {}
    for service in services:
        key = (service["service"], service["region"])
        own = [e for e in entries
               if (e["resource"]["labels"]["service_name"], e["resource"]["labels"]["location"]) == key
               and moment(e["timestamp"]) >= since[key]]
        result[key] = add_usage(before[key], own, end)
    return result


def read_databases(project, token):
    base = "https://firestore.googleapis.com/v1/"
    try:
        databases = get(base + "projects/%s/databases" % project, token).get("databases", [])
    except Disabled:
        return []
    result = []
    for database in databases:
        schedules = get(base + database["name"] + "/backupSchedules", token).get("backupSchedules", [])
        result.append({"name": database["name"].rsplit("/", 1)[1], "backups": [
            {"day": (s.get("weeklyRecurrence") or {}).get("day"),
             "days": int(float(s["retention"].rstrip("s")) // 86400)} for s in schedules]})
    return result


def read_monitoring(project, token):
    base = "https://monitoring.googleapis.com/v3/projects/%s/" % project
    try:
        return (get_all(base + "uptimeCheckConfigs", "uptimeCheckConfigs", token),
                get_all(base + "alertPolicies", "alertPolicies", token))
    except Disabled:
        return [], []


def read_retention(project, token):
    url = "https://logging.googleapis.com/v2/projects/%s/locations/global/buckets/_Default" % project
    return {"retention": get(url, token)["retentionDays"]}


def section(value):
    return dict(value, checked_at=now())


def kept(previous, name, error):
    print("確認できません:", name, error, file=sys.stderr)
    old = {k: v for k, v in (previous or {}).get(name, {}).items() if k != "error"}
    return dict(old, checked_at=old.get("checked_at"), error=str(error) or type(error).__name__)


def read_project(project, token, before, problems):
    """Products of one project, keyed by project/region/service."""
    old = {key: p for key, p in before.items() if p.get("run", {}).get("project") == project}
    try:
        services = read_services(project, token)
    except Exception as error:
        problems.append("%s のサービスを読めません" % project)
        return {key: dict(p, run=kept(p, "run", error)) for key, p in old.items()}
    if not services:
        return {}
    products = {"%s/%s/%s" % (s["project"], s["region"], s["service"]): {"run": section(s)} for s in services}

    def add(name, read, pick):
        try:
            answer = read()
            values = {key: section(pick(p["run"], answer)) for key, p in products.items()}
        except Exception as error:
            values = {key: kept(old.get(key), name, error) for key in products}
        for key, value in values.items():
            products[key][name] = value

    add("build", lambda: read_triggers(project, {s["region"] for s in services}, token),
        lambda s, triggers: {"triggers": triggers_of(s, services, triggers)})
    usage = {(s["service"], s["region"]): old.get("%s/%s/%s" % (project, s["region"], s["service"]), {}).get("usage")
             for s in services}
    add("usage", lambda: read_usage(project, services, token, usage),
        lambda s, found: found[(s["service"], s["region"])])
    add("backup", lambda: read_databases(project, token), lambda s, found: {"databases": found})
    add("monitoring", lambda: read_monitoring(project, token), lambda s, found: monitoring_of(s, *found))
    add("logs", lambda: read_retention(project, token), lambda s, found: found)
    return products


def read_page(page, before):
    """A GitHub Pages site. The public API needs no sign-in."""
    key = "pages/" + page["repository"]
    base = {"service": page["repository"].split("/")[1], "url": page["url"], "domains": [],
            "commit": None, "deployed_at": None, "problem": None}
    try:
        found = get("https://api.github.com/repos/%s/deployments?environment=github-pages&per_page=1"
                    % page["repository"])
        if not isinstance(found, list):
            raise RuntimeError(found.get("message", "GitHub"))
        trigger = {"name": "GitHub Pages", "repository": page["repository"], "branch": "main",
                   "folder": "", "disabled": False, "status": None, "built_at": None}
        if found:
            base.update(commit=found[0]["sha"], deployed_at=found[0]["created_at"])
        return {key: {"run": section(base), "build": section({"triggers": [trigger]})}}
    except Exception as error:
        old = before.get(key) or {"run": base}
        return {key: dict(old, run=kept(old, "run", error))}


# --- Git ---------------------------------------------------------------------

def undeployed(folder, commit, inside=""):
    """How many commits on main are not deployed, looking only at the deployed folder."""
    git = ("git", "-C", str(folder))
    paths = ("--", inside) if inside else ()
    full = run(*git, "rev-parse", "--verify", commit + "^{commit}").strip()
    if not run(*git, "diff", "--name-only", full, "origin/main", *paths).strip():
        return 0  # Same content, whatever the history looks like.
    return int(run(*git, "rev-list", "--count", "--no-merges", full + "..origin/main", *paths))


def compare(products, before, folders):
    fetched = {}
    for key, product in products.items():
        triggers = product.get("build", {}).get("triggers") or []
        commit, repository = product["run"].get("commit"), triggers[0]["repository"] if triggers else None
        if not commit or not repository:
            product["git"] = section({"undeployed": None, "note": "コミットかリポジトリを特定できません"})
            continue
        folder = folders.get(repository.lower())
        if not folder:
            product["git"] = section({"undeployed": None, "note": "手元にクローンがなく、比べられません"})
            continue
        try:
            if folder not in fetched:
                fetched[folder] = None
                try:
                    fetch(folder)
                except Exception as error:
                    fetched[folder] = error
            if fetched[folder]:
                raise fetched[folder]
            product["git"] = section({"undeployed": undeployed(folder, commit, triggers[0]["folder"]), "note": ""})
        except Exception as error:
            product["git"] = kept(before.get(key), "git", error)


def main():
    config = read_state(CONFIG)
    before = read_state(STATE).get("products", {})
    token = run("gcloud", "auth", "print-access-token").strip()
    projects = [p["projectId"] for p in get_all(
        "https://cloudresourcemanager.googleapis.com/v1/projects?filter=lifecycleState%3AACTIVE",
        "projects", token)]
    products, problems = {}, []
    with ThreadPoolExecutor(6) as pool:
        for found in pool.map(lambda p: read_project(p, token, before, problems), projects):
            products.update(found)
    for page in config.get("pages", []):
        products.update(read_page(page, before))
    repositories = read_repositories()
    compare(products, before, {r["repository"].lower(): Path(r["folder"])
                               for r in reversed(repositories) if r["repository"]})
    write_state(STATE, {
        "checked_at": now(), "problems": sorted(problems), "products": products,
        "repositories": repositories, "jobs": read_jobs(config.get("jobs", {})),
        "settings": config.get("products", {})})
    errors = len(problems) + sum("error" in s for p in products.values() for s in p.values())
    print("%d件を記録しました（読めなかった項目 %d件）" % (len(products), errors))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
