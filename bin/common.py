"""Shared by the collectors, which run on the host with Python 3.8+."""
import fcntl
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
STATE_DIR = Path(os.environ.get("STATE_DIR") or Path.home() / ".local/state/doc-shelf")
REPOS = Path(os.environ.get("REPOS_DIR") or Path.home() / "repos")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(*command, stdin=None):
    # Never wait for a password or a sign-in.
    environment = dict(os.environ, GIT_TERMINAL_PROMPT="0", CLOUDSDK_CORE_DISABLE_PROMPTS="1")
    result = subprocess.run(
        command, input=(stdin or "").encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=90, env=environment)
    if result.returncode:
        lines = result.stderr.decode(errors="replace").strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "failed")
    return result.stdout.decode()


def fetch(folder):
    """Update origin/* only. The lock keeps the two collectors from colliding."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(str(STATE_DIR / ".fetch.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        run("git", "-C", str(folder), "fetch", "--quiet", "origin")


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


def read_state(path):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=str(path.parent), delete=False, encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=1)
    os.chmod(file.name, 0o644)
    os.replace(file.name, str(path))
