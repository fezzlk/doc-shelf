#!/usr/bin/env python3
"""Record which commit each Cloud Run service is serving.

Runs on the host, where gcloud is signed in, so the web container needs no
cloud credentials. Only reads from Google Cloud. Works with Python 3.8+.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
CONFIG = Path(os.environ.get("DEPLOYMENTS_CONFIG", str(HERE / "deployments.config.json")))
STATE = Path(os.environ.get("STATE_DIR") or Path.home() / ".local/state/doc-shelf") / "deployments.json"
REPOS = Path(os.environ.get("REPOS_DIR") or Path.home() / "repos")


def run(*command):
    # Never wait for a password or a sign-in.
    environment = dict(os.environ, GIT_TERMINAL_PROMPT="0", CLOUDSDK_CORE_DISABLE_PROMPTS="1")
    result = subprocess.run(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=90, env=environment)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip().splitlines()[-1:] or "failed")
    return result.stdout.decode()


def serving_commit(service):
    """The commit in the image tag, only if that image really gets all traffic."""
    status, template = service["status"], service["spec"]["template"]
    serving = [t for t in status.get("traffic", []) if t.get("percent")]
    if len(serving) != 1 or serving[0].get("percent") != 100:
        raise RuntimeError("本番が複数の版に分かれています")
    if not (serving[0].get("revisionName") == status.get("latestReadyRevisionName")
            == status.get("latestCreatedRevisionName")):
        raise RuntimeError("最新ではない版が本番で動いています")
    match = re.search(r":([0-9a-f]{7,40})$", template["spec"]["containers"][0]["image"])
    if not match:
        raise RuntimeError("イメージのタグにコミットがありません")
    return match.group(1), serving[0]["revisionName"]


def look_up(name, target):
    common = ("--project", target["project"], "--region", target["region"], "--format=json", "--quiet")
    folder = str(REPOS / name)
    run("git", "-C", folder, "fetch", "--quiet", "origin")
    service = json.loads(run("gcloud", "run", "services", "describe", target["service"], *common))
    tag, revision = serving_commit(service)
    commit = run("git", "-C", folder, "rev-parse", "--verify", tag + "^{commit}").strip()
    created = json.loads(run("gcloud", "run", "revisions", "describe", revision, *common))
    return commit, created["metadata"]["creationTimestamp"].replace("Z", "+00:00")


def main():
    targets = json.loads(CONFIG.read_text("utf-8"))
    try:
        state = json.loads(STATE.read_text("utf-8"))["repositories"]
    except (OSError, ValueError, KeyError):
        state = {}
    result, failed = {}, False
    with ThreadPoolExecutor(4) as pool:
        jobs = {name: pool.submit(look_up, name, target) for name, target in targets.items()}
        for name, job in jobs.items():
            try:
                commit, deployed_at = job.result()
                result[name] = {
                    "commit": commit, "deployed_at": deployed_at,
                    "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                print(name, commit[:7])
            except Exception as error:  # Keep the last confirmed answer and its time.
                failed = True
                result[name] = state.get(name, {"commit": None, "deployed_at": None, "checked_at": None})
                print(name, "確認できません:", error, file=sys.stderr)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=str(STATE.parent), delete=False, encoding="utf-8") as file:
        json.dump({"repositories": result}, file, ensure_ascii=False, indent=1)
    os.chmod(file.name, 0o644)
    os.replace(file.name, str(STATE))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
