"""Read-only shelf of the documents that already live in each repository.

Nothing is copied: every request reads the original files, or Git for the
design documents that a repository versions with its code (see living.py).
"""
import mimetypes
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import lru_cache
from html import unescape
from pathlib import Path
from urllib.parse import quote

from markdown_it import MarkdownIt
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from check.design_docs import ManifestError
from living import Living, living_documents, local_time, read_deployments, read_file, readable
from operations import read_operations

HERE = Path(__file__).parent

# Folder inside a repository -> category shown on the shelf.
AREAS = {
    "output/docs": "design",
    "docs": "design",
    "output/report": "report",
    "output/idea": "idea",
}
LISTED = {".md", ".html", ".pdf", ".drawio"}
# Not listed on their own, but documents may embed or link to them.
EMBEDDED = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js",
    ".woff", ".woff2", ".mp3", ".wav", ".m4a", ".mp4", ".txt",
}
HEAD_BYTES = 64 * 1024

# Documents may run their own scripts, but cannot send anything elsewhere.
DOCUMENT_CSP = (
    "default-src 'self' data: blob: 'unsafe-inline' 'unsafe-eval'; "
    "form-action 'none'; base-uri 'self'"
)

markdown = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


@dataclass(frozen=True)
class Document:
    project: str
    category: str
    title: str
    date: str
    kind: str
    url: str
    path: str
    version: dict | None = None


def repositories(root: Path):
    """Main checkouts only. Worktrees and symlinks repeat the same documents."""
    for entry in sorted(root.iterdir()):
        if entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir():
            continue
        if (entry / ".git").is_file():
            continue
        yield entry


@lru_cache(maxsize=4096)
def read_title(path: str, mtime_ns: int, size: int) -> str | None:
    """Title from the file itself; the key changes whenever the file does."""
    with open(path, "rb") as file:
        return find_title(path, file.read(HEAD_BYTES))


def find_title(name: str, content: bytes) -> str | None:
    head = content[:HEAD_BYTES].decode("utf-8", errors="replace")
    if name.lower().endswith(".html"):
        match = re.search(r"<title[^>]*>(.*?)</title>", head, re.I | re.S)
        text = unescape(match.group(1)) if match else ""
    else:
        body = re.sub(r"\A---\n.*?\n---\n", "", head, flags=re.S)
        match = re.search(r"^#{1,2}\s+(.+?)\s*#*\s*$", body, re.M)
        text = re.sub(r"[`*]", "", match.group(1)) if match else ""
    return " ".join(text.split()) or None


def document_date(name: str, mtime: float) -> datetime:
    match = re.match(r"\d{14}(?!\d)", name)
    if match:
        try:
            return datetime.strptime(match.group(), "%Y%m%d%H%M%S")
        except ValueError:
            pass
    return datetime.fromtimestamp(mtime)


def fallback_title(name: str) -> str:
    stem = Path(name).stem
    return re.sub(r"^\d{14}_", "", stem) or stem


def version_url(repo: str, commit: str, path: str) -> str:
    return f"/v/{quote(repo)}/{commit}/{quote(path)}"


def living_document(repo: Path, display_root: str, item: Living) -> Document:
    path = item.entry.path
    kind = Path(path).suffix.lower()
    title = None
    if kind in {".md", ".html"}:
        title = find_title(path, read_file(str(repo), item.shown, path) or b"")
    deployed = datetime.fromisoformat(item.deployed_at) if item.deployed_at else None
    return Document(
        project=repo.name,
        category="design",
        title=title or fallback_title(Path(path).name),
        date=local_time(item.updated) if item.updated else "",
        kind=kind[1:],
        url=version_url(repo.name, item.shown, path),
        path=f"{display_root}/{repo.name}/{path}",
        version={
            "production": item.production,
            "confirmed": item.confirmed,
            "commit": item.shown[:7],
            "deployed": local_time(deployed) if deployed else None,
            "note": item.note,
            "main": version_url(repo.name, item.other, path) if item.other else None,
            "outdated": list(item.outdated),
        },
    )


def collect(root: Path, display_root: str, deployments=None, problems=None) -> list[Document]:
    documents = []
    for repo in repositories(root):
        living = set()
        try:
            items = living_documents(repo, (deployments or {}).get(repo.name))
            documents += [living_document(repo, display_root, item) for item in items]
            living = {item.entry.path for item in items}
        except (ManifestError, subprocess.CalledProcessError) as error:
            reason = str(error) if isinstance(error, ManifestError) else "Gitを読めません。"
            if problems is not None:
                problems.append(f"{repo.name}: {reason}")
        for area, category in AREAS.items():
            base = repo / area
            if base.resolve() != repo.resolve() / area:
                continue
            for folder, subfolders, names in os.walk(base):
                subfolders[:] = [
                    d for d in subfolders if not d.startswith(".") and d != "node_modules"
                ]
                for name in names:
                    path = Path(folder, name)
                    if path.relative_to(repo).as_posix() in living:
                        continue
                    kind = path.suffix.lower()
                    if name.startswith(".") or kind not in LISTED or path.is_symlink():
                        continue
                    try:
                        stat = path.stat()
                        title = None
                        if kind in {".md", ".html"}:
                            title = read_title(str(path), stat.st_mtime_ns, stat.st_size)
                    except OSError:  # Removed or unreadable since the folder was listed.
                        continue
                    relative = path.relative_to(root).as_posix()
                    documents.append(Document(
                        project=repo.name,
                        category=category,
                        title=title or fallback_title(name),
                        date=document_date(name, stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
                        kind=kind[1:],
                        url="/d/" + quote(relative),
                        path=f"{display_root}/{relative}",
                    ))
    return sorted(documents, key=lambda d: (d.date, d.path), reverse=True)


def resolve(root: Path, relative: str) -> Path:
    """Map a URL path to a file, refusing everything outside the shelf."""
    parts = relative.split("/")
    if any(part in {"", ".", ".."} or part.startswith(".") or "\0" in part for part in parts):
        raise HTTPException(404)
    if parts[0] not in {repo.name for repo in repositories(root)}:
        raise HTTPException(404)
    inner = "/".join(parts[1:])
    if not any(inner.startswith(area + "/") for area in AREAS):
        raise HTTPException(404)
    path = root.joinpath(*parts)
    # A symlink anywhere below the root would change the resolved path.
    if path.resolve() != root.resolve().joinpath(*parts) or not path.is_file():
        raise HTTPException(404)
    if path.suffix.lower() not in LISTED | EMBEDDED:
        raise HTTPException(404)
    return path


def render_markdown(text: str) -> str:
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    html = markdown.render(text)
    html = re.sub(
        r'<pre><code class="language-mermaid">(.*?)</code></pre>',
        r'<pre class="mermaid">\1</pre>', html, flags=re.S,
    )
    return html.replace("<table>", '<div class="table"><table>').replace("</table>", "</table></div>")


def create_app(
    root: Path, display_root: str, hosts: list[str], vendor: Path, deployments_file: Path,
    operations_file: Path,
) -> Starlette:
    templates = Jinja2Templates(directory=HERE / "templates")
    fresh = {"Cache-Control": "no-cache"}

    def index(request):
        problems: list[str] = []
        found = collect(root, display_root, read_deployments(deployments_file), problems)
        return templates.TemplateResponse(request, "index.html", {
            "documents": [asdict(d) for d in found], "problems": problems}, headers=fresh)

    def operations(request):
        return templates.TemplateResponse(
            request, "operations.html", read_operations(operations_file), headers=fresh)

    def page(request, name, project, shown_path, content, title, version=""):
        return templates.TemplateResponse(request, "document.html", {
            "title": title or fallback_title(name),
            "project": project,
            "version": version,
            "path": shown_path,
            "body": render_markdown(content),
        }, headers={**fresh, "Content-Security-Policy": DOCUMENT_CSP})

    def version(request):
        """A registered design document as of the deployed commit or main."""
        repo_name, commit, path = (request.path_params[k] for k in ("repo", "commit", "path"))
        repo = next((r for r in repositories(root) if r.name == repo_name), None)
        deployment = read_deployments(deployments_file).get(repo_name)
        kind = Path(path).suffix.lower()
        try:
            content = readable(repo, deployment, commit, path) if repo else None
        except (ManifestError, subprocess.CalledProcessError):
            content = None
        if content is None or kind not in LISTED | EMBEDDED:
            raise HTTPException(404)
        if kind == ".md":
            label = "本番の版" if deployment and commit == deployment.commit else "main の版"
            return page(
                request, Path(path).name, repo_name, f"{display_root}/{repo_name}/{path}",
                content.decode("utf-8", errors="replace"), find_title(path, content),
                f"{label} {commit[:7]}")
        headers = {**fresh, "Content-Security-Policy": DOCUMENT_CSP, "X-Content-Type-Options": "nosniff"}
        if kind == ".drawio":
            headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(Path(path).name)}"
        media = mimetypes.guess_type(path)[0] or "application/octet-stream"
        return Response(content, media_type=media, headers=headers)

    def document(request):
        relative = request.path_params["path"]
        path = resolve(root, relative)
        kind = path.suffix.lower()
        if kind == ".md":
            stat = path.stat()
            title = read_title(str(path), stat.st_mtime_ns, stat.st_size)
            return page(
                request, path.name, relative.split("/")[0], f"{display_root}/{relative}",
                path.read_text("utf-8", errors="replace"), title)
        return FileResponse(
            path,
            filename=path.name if kind == ".drawio" else None,
            headers={**fresh, "Content-Security-Policy": DOCUMENT_CSP,
                     "X-Content-Type-Options": "nosniff"},
        )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/ops", operations),
            Route("/d/{path:path}", document),
            Route("/v/{repo}/{commit}/{path:path}", version),
            Mount("/static", StaticFiles(directory=HERE / "static")),
            Mount("/vendor", StaticFiles(directory=vendor, check_dir=False)),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=hosts, www_redirect=False)],
    )


def from_environment() -> Starlette:
    root = Path(os.environ.get("DOCS_ROOT", "/repos"))
    hosts = os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    return create_app(
        root,
        os.environ.get("DISPLAY_ROOT") or str(root),
        [host.strip() for host in hosts if host.strip()],
        Path(os.environ.get("VENDOR_DIR", "/opt/vendor")),
        Path(os.environ.get("DEPLOYMENTS_FILE", "/state/deployments.json")),
        Path(os.environ.get("OPERATIONS_FILE", "/state/operations.json")),
    )
