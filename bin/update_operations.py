#!/usr/bin/env python3
"""Record how every product is running: address, deployment, traffic, monitoring.

Runs on the host like update_deployments.py. Finds the Cloud Run services of
every Google Cloud project the signed-in account can see, so a new product needs
no registration. Only reads. Works with Python 3.8+.

Each product is made of sections. A section that cannot be read keeps its last
confirmed value and time, plus the error.
"""
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from common import HERE, REPOS, STATE_DIR, fetch, now, read_state, run, serving_commit, write_state

CONFIG = Path(os.environ.get("OPERATIONS_CONFIG", str(HERE / "operations.config.json")))
STATE = STATE_DIR / "operations.json"
DAYS = 7


class Disabled(Exception):
    """The project does not use this API, so there is nothing to show."""


def get(url, token=None):
    """The token goes through stdin so that it never shows in the process list."""
    header = 'header = "Authorization: Bearer %s"\n' % token if token else ""
    data = json.loads(run("curl", "--silent", "--show-error", "--max-time", "60", "-K", "-", url, stdin=header))
    error = data.get("error") if isinstance(data, dict) else None
    if error:
        if any(d.get("reason") == "SERVICE_DISABLED" for d in error.get("details", [])):
            raise Disabled()
        raise RuntimeError("%s %s" % (error.get("code"), error.get("status")))
    return data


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
    hosts = {urlsplit(service["url"]).hostname} | {d["name"] for d in service["domains"]}
    own = [c for c in checks if c.get("monitoredResource", {}).get("labels", {}).get("host") in hosts]
    own_ids = {c["name"].rsplit("/", 1)[1] for c in own}
    other_ids = {c["name"].rsplit("/", 1)[1] for c in checks} - own_ids
    alerts = []
    for policy in policies:
        text = json.dumps(policy.get("conditions", []))
        named = set(re.findall(r'service_name\s*=\s*\\"([^"\\]+)', text))
        if any(i in text for i in other_ids) or (named and service["service"] not in named):
            continue  # Watches another service in the same project.
        if policy.get("enabled", True):
            alerts.append(policy["displayName"])
    return {"uptime": [c["displayName"] for c in own if not c.get("disabled")], "alerts": alerts}


def requests_of(service, series):
    counts = {}
    for item in series:
        labels = item["resource"]["labels"]
        if (labels["service_name"], labels["location"]) == (service["service"], service["region"]):
            code = item["metric"]["labels"]["response_code_class"]
            counts[code] = counts.get(code, 0) + sum(int(p["value"]["int64Value"]) for p in item["points"])
    return {"days": DAYS, "total": sum(counts.values()), "errors": counts.get("5xx", 0)}


def repository_name(remote):
    """owner/name from an HTTPS or SSH address."""
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", remote.strip())
    return match.group(1) if match else None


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


def read_requests(project, token):
    end = datetime.now(timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    query = urlencode([
        ("filter", 'metric.type="run.googleapis.com/request_count" AND resource.type="cloud_run_revision"'),
        ("interval.startTime", (end - timedelta(days=DAYS)).strftime(stamp)),
        ("interval.endTime", end.strftime(stamp)),
        ("aggregation.alignmentPeriod", "%ds" % (DAYS * 86400)),
        ("aggregation.perSeriesAligner", "ALIGN_SUM"),
        ("aggregation.crossSeriesReducer", "REDUCE_SUM"),
        ("aggregation.groupByFields", "metric.labels.response_code_class"),
        ("aggregation.groupByFields", "resource.labels.service_name"),
        ("aggregation.groupByFields", "resource.labels.location"),
    ])
    return get_all("https://monitoring.googleapis.com/v3/projects/%s/timeSeries?%s" % (project, query),
                   "timeSeries", token)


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
    add("requests", lambda: read_requests(project, token), requests_of)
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

def clones():
    """Main checkouts by owner/name. A worktree has a .git file, not a folder."""
    result = {}
    for entry in sorted(REPOS.iterdir()):
        if (entry / ".git").is_dir() and not entry.is_symlink():
            try:
                name = repository_name(run("git", "-C", str(entry), "remote", "get-url", "origin"))
            except RuntimeError:
                continue
            if name:
                result.setdefault(name.lower(), entry)
    return result


def undeployed(folder, commit, inside=""):
    """How many commits on main are not deployed, looking only at the deployed folder."""
    git = ("git", "-C", str(folder))
    paths = ("--", inside) if inside else ()
    full = run(*git, "rev-parse", "--verify", commit + "^{commit}").strip()
    if not run(*git, "diff", "--name-only", full, "origin/main", *paths).strip():
        return 0  # Same content, whatever the history looks like.
    return int(run(*git, "rev-list", "--count", "--no-merges", full + "..origin/main", *paths))


def compare(products, before):
    folders = clones()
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
    compare(products, before)
    for product in products.values():
        run_ = product["run"]
        product["name"] = config.get("names", {}).get(
            "%s/%s" % (run_.get("project", "pages"), run_["service"]), run_["service"])
    write_state(STATE, {"checked_at": now(), "problems": sorted(problems), "products": products})
    errors = len(problems) + sum("error" in s for p in products.values() for s in p.values() if isinstance(s, dict))
    print("%d件を記録しました（読めなかった項目 %d件）" % (len(products), errors))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
