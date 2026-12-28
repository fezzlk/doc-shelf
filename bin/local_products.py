"""Repositories and scheduled jobs of this Mac. Only reads. Works with Python 3.8+."""
import os
import plistlib
import re
from pathlib import Path

from common import REPOS, run

AGENTS = Path.home() / "Library/LaunchAgents"
WEEKDAYS = "日月火水木金土日"


def repository_name(remote):
    """owner/name from an HTTPS or SSH address."""
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", remote.strip())
    return match.group(1) if match else None


def read_repositories():
    """Main checkouts. A worktree has a .git file, not a folder."""
    result = []
    for entry in sorted(REPOS.iterdir()):
        if entry.name.startswith(".") or entry.is_symlink() or not (entry / ".git").is_dir():
            continue
        git = ("git", "-C", str(entry))
        found = {"folder": str(entry), "repository": None, "touched": None}
        for name, command in (("repository", ("remote", "get-url", "origin")),
                              ("touched", ("log", "-1", "--all", "--format=%cI"))):
            try:
                found[name] = run(*git, *command).strip() or None
            except RuntimeError:  # No remote, or no commit yet.
                pass
        found["repository"] = repository_name(found["repository"] or "")
        result.append(found)
    return result


def schedule(plist):
    """When a job runs, in words. A job may have both a time and an interval."""
    words = []
    times = plist.get("StartCalendarInterval") or []
    for time in times if isinstance(times, list) else [times]:
        day = "%s曜" % WEEKDAYS[time["Weekday"] % 7] if "Weekday" in time else (
            "毎月%d日" % time["Day"] if "Day" in time else "毎日")
        words.append("%s%d:%02d" % (day, time["Hour"], time.get("Minute", 0)) if "Hour" in time
                     else "毎時%d分" % time.get("Minute", 0))
    if plist.get("StartInterval"):
        minutes = plist["StartInterval"] // 60
        words.append("%d時間ごと" % (minutes // 60) if minutes and not minutes % 60 else "%d分ごと" % minutes)
    return "、".join(words) or ("常時" if plist.get("KeepAlive") else "ログイン時")


def job_state(printed):
    """What launchctl says about a job: is it running, and did it last succeed."""
    if re.search(r"^\tstate = running$", printed, re.M):
        return "ok"
    code = re.search(r"^\tlast exit code = (\d+)", printed, re.M)
    return "failed" if code and code.group(1) != "0" else "ok"


def read_jobs(names, agents=AGENTS):
    """Jobs that belong to a product: named in the settings, or started from its folder."""
    result = []
    for path in sorted(agents.glob("*.plist")):
        try:
            plist = plistlib.loads(path.read_bytes())
            label = plist["Label"]
        except Exception:  # Another program's broken file is not ours to report.
            continue
        setting = names.get(label, {})
        folder = re.search(re.escape(str(REPOS)) + r"/([^/\s]+)", " ".join(plist.get("ProgramArguments", [])))
        product = setting.get("product") or (folder.group(1) if folder else None)
        if not product:
            continue
        try:
            state = job_state(run("launchctl", "print", "gui/%d/%s" % (os.getuid(), label)))
        except RuntimeError:
            state = "unloaded"
        result.append({"product": product, "name": setting.get("name", label), "when": schedule(plist), "state": state})
    return result
