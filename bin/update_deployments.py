#!/usr/bin/env python3
"""Record which commit each Cloud Run service is serving.

Runs on the host, where gcloud is signed in, so the web container needs no
cloud credentials. Only reads from Google Cloud. Works with Python 3.8+.
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import HERE, REPOS, STATE_DIR, fetch, now, read_state, run, serving_commit, write_state

CONFIG = Path(os.environ.get("DEPLOYMENTS_CONFIG", str(HERE / "deployments.config.json")))
STATE = STATE_DIR / "deployments.json"


def look_up(name, target):
    common = ("--project", target["project"], "--region", target["region"], "--format=json", "--quiet")
    folder = str(REPOS / name)
    fetch(folder)
    service = json.loads(run("gcloud", "run", "services", "describe", target["service"], *common))
    tag, revision = serving_commit(service)
    commit = run("git", "-C", folder, "rev-parse", "--verify", tag + "^{commit}").strip()
    created = json.loads(run("gcloud", "run", "revisions", "describe", revision, *common))
    return commit, created["metadata"]["creationTimestamp"].replace("Z", "+00:00")


def main():
    targets = json.loads(CONFIG.read_text("utf-8"))
    state = read_state(STATE).get("repositories", {})
    result, failed = {}, False
    with ThreadPoolExecutor(4) as pool:
        jobs = {name: pool.submit(look_up, name, target) for name, target in targets.items()}
        for name, job in jobs.items():
            try:
                commit, deployed_at = job.result()
                result[name] = {"commit": commit, "deployed_at": deployed_at, "checked_at": now()}
                print(name, commit[:7])
            except Exception as error:  # Keep the last confirmed answer and its time.
                failed = True
                result[name] = state.get(name, {"commit": None, "deployed_at": None, "checked_at": None})
                print(name, "確認できません:", error, file=sys.stderr)
    write_state(STATE, {"repositories": result})
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
