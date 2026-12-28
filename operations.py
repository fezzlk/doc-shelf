"""What bin/update_operations.py recorded, prepared for the page.

An answer older than an hour is shown as the last confirmed one, never as current.
"""
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from living import CONFIRMED_FOR, local_time

FAILED = {"FAILURE", "INTERNAL_ERROR", "TIMEOUT", "EXPIRED"}
STATUS = {
    "SUCCESS": "成功", "FAILURE": "失敗", "INTERNAL_ERROR": "失敗（Cloud Build の異常）",
    "TIMEOUT": "失敗（時間切れ）", "EXPIRED": "失敗（待ち時間切れ）", "CANCELLED": "取り消し",
    "WORKING": "実行中", "QUEUED": "待機中", "PENDING": "待機中",
}
SECTIONS = {
    "run": "本番の状態", "build": "ビルド", "requests": "アクセス数",
    "monitoring": "監視", "logs": "ログ", "git": "未デプロイの変更",
}


def parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def shown(value: str | None) -> str:
    return local_time(parse(value)) if value else ""


def log_link(run: dict) -> str | None:
    if not run.get("project"):
        return None
    query = (f'resource.type="cloud_run_revision"\nresource.labels.service_name="{run["service"]}"\n'
             f'resource.labels.location="{run["region"]}"')
    return f"https://console.cloud.google.com/logs/query;query={quote(query, safe='')}?project={quote(run['project'])}"


def stale(item: dict, now: datetime) -> list[str]:
    """Sections without a confirmed answer from the last hour."""
    lines = []
    for name, label in SECTIONS.items():
        if name not in item:
            continue
        checked = parse(item[name].get("checked_at"))
        if checked is None:
            lines.append(f"{label}を確認できていません")
        elif now - checked >= CONFIRMED_FOR:
            lines.append(f"{label}は {local_time(checked)} の確認が最後です")
    return lines


def product(item: dict, now: datetime) -> dict:
    run, build = item["run"], item.get("build", {})
    triggers = build.get("triggers")
    requests, git = item.get("requests"), item.get("git", {})
    attention = []
    if requests and requests.get("errors"):
        attention.append(f"サーバーエラー（5xx）が{requests['days']}日間で{requests['errors']:,}件")
    for trigger in triggers or []:
        if trigger["status"] in FAILED:
            attention.append(f"直近のビルドが{STATUS[trigger['status']]}（{shown(trigger['built_at'])}）")
        if trigger["disabled"]:
            attention.append(f"自動デプロイが止めてあります（{trigger['name']}）")
    if triggers is not None and len(triggers) > 1:
        attention.append("自動デプロイのトリガーが重複: " + "、".join(t["name"] for t in triggers))
    for domain in run.get("domains", []):
        if not domain["ready"]:
            reason = f"（{domain['reason']}）" if domain["reason"] else ""
            attention.append(f"{domain['name']} が有効になっていません{reason}")
    if run.get("problem"):
        attention.append(run["problem"])
    old = stale(item, now)
    ready = [d["name"] for d in run.get("domains", []) if d["ready"]]
    return {
        "name": item.get("name") or run["service"],
        "urls": [f"https://{name}/" for name in ready] or [u for u in [run.get("url")] if u],
        "own_domain": bool(run.get("domains")),
        "cloud": bool(run.get("project")),
        "place": f"{run['project']} / {run['region']}" if run.get("project") else "GitHub Pages",
        "triggers": None if triggers is None else [
            {**t, "label": STATUS.get(t["status"], t["status"]), "built": shown(t["built_at"]),
             "failed": t["status"] in FAILED} for t in triggers],
        "commit": (run.get("commit") or "")[:7],
        "deployed": shown(run.get("deployed_at")),
        "undeployed": git.get("undeployed"),
        "git_note": git.get("note", ""),
        "requests": requests if requests and "total" in requests else None,
        "monitoring": item.get("monitoring") if "uptime" in item.get("monitoring", {}) else None,
        "retention": item.get("logs", {}).get("retention"),
        "logs": log_link(run),
        "attention": attention + old,
    }


def read_operations(path: Path, now: datetime | None = None) -> dict:
    """Products needing attention first. "problem" says why there is nothing to show."""
    now = now or datetime.now(timezone.utc)
    try:
        data = json.loads(path.read_text("utf-8"))
        products = [product(item, now) for item in data["products"].values()]
        checked = parse(data["checked_at"])
    except FileNotFoundError:
        return {"products": [], "checked": "", "old": False, "unread": [], "problem": "まだ記録がありません。"}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"products": [], "checked": "", "old": False, "unread": [], "problem": "記録を読めません。"}
    products.sort(key=lambda p: (not p["attention"], p["name"].lower()))
    return {"products": products, "checked": local_time(checked),
            "old": now - checked >= CONFIRMED_FOR, "unread": data.get("problems", []), "problem": ""}
