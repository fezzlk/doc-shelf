"""Judge the public pages of a site. Only reads them. Works with Python 3.8+.

A status code alone proves nothing: an app may answer 200 with HTML for a file
that does not exist. So the content type and the body are looked at too.
"""
import re
import tempfile
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from common import run

DONE, MISSING, OUT_OF_SCOPE = "done", "missing", "none"
TEMPLATE_TITLES = {"frontend", "client", "web", "app", "vite app", "react app", "vite + react", "vite + react + ts",
                   "document", "untitled", "index", "create next app"}
TEMPLATE_ICONS = ("vite.svg", "react.svg", "logo192.png")
JAPANESE = re.compile(r"[ぁ-んァ-ヶ]|\\u30[0-9a-f]{2}", re.I)
HASHED = re.compile(r"[.-](?=[\w-]*(?:\d|[a-z][A-Z]))[\w-]{8,}\.(?:js|css)(?:\?|$)")
MONTH = 30 * 86400


class Page:
    def __init__(self, status, url, headers, body):
        self.status, self.url, self.headers, self.body = status, url, headers, body
        self.text = body.decode("utf-8", errors="replace")
        self.kind = headers.get("content-type", "").split(";")[0].strip().lower()


def read(url, follow=True):
    with tempfile.TemporaryDirectory() as folder:
        body, head = Path(folder, "body"), Path(folder, "head")
        status, _, final = run(
            "curl", "--silent", "--show-error", "--compressed", "--max-time", "40", "--max-filesize", "20000000",
            "--proto", "=http,https", *(("--location",) if follow else ()),
            "--output", str(body), "--dump-header", str(head), "--write-out", "%{http_code} %{url_effective}",
            url).partition(" ")
        last = re.split(r"\r?\n\r?\n", head.read_text("latin-1").strip())[-1]
        headers = dict((k.strip().lower(), v.strip()) for k, _, v in
                       (line.partition(":") for line in last.splitlines()[1:]))
        return Page(int(status), final, headers, body.read_bytes() if body.exists() else b"")


def attributes(tag):
    return {k.lower(): unescape(a or b or c) for k, a, b, c in
            re.findall(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", tag)}


def tags(name, text):
    return [attributes(tag) for tag in re.findall(r"<%s\b[^>]*>" % name, text, re.I)]


def image(url, read_page):
    page = read_page(url)
    return page.status == 200 and page.kind.startswith("image/") and len(page.body) > 0


def judge_site(url, read_page=read):
    """{id: (state, words)}, or why there is no page of its own to judge."""
    home = read_page(url)
    if home.status != 200 or home.kind != "text/html":
        return "開けるページがない"
    if urlsplit(home.url).hostname != urlsplit(url).hostname:
        return "%s のログインへ移るので、見られない" % urlsplit(home.url).hostname
    text, origin = home.text, "{0.scheme}://{0.netloc}".format(urlsplit(home.url))
    metas = {(m.get("name") or m.get("property") or "").lower(): m.get("content", "") for m in tags("meta", text)}
    links = [(link.get("rel", "").lower().split(), link.get("href", "")) for link in tags("link", text)]
    scripts = [s["src"] for s in tags("script", text) if s.get("src")]
    assets = [urljoin(home.url, a) for a in scripts + [h for r, h in links if "stylesheet" in r]]
    own = [a for a in assets if a.startswith(origin + "/")]
    first = read_page(own[0]) if own else None
    found = {}

    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    title = unescape(title.group(1)).strip() if title else ""
    found["W01"] = (MISSING, "なし") if not title else (
        (MISSING, "ひな形の名前のまま（%s）" % title) if title.lower() in TEMPLATE_TITLES else (DONE, title))

    icon = next((h for r, h in links if "icon" in r and h), "/favicon.ico")
    if icon.startswith("data:"):
        found["W02"] = (DONE, "ページの中に埋め込み") if len(icon) > 20 else (MISSING, "空の指定")
    elif icon.split("?")[0].endswith(TEMPLATE_ICONS):
        found["W02"] = MISSING, "ひな形の画像を指している（%s）" % icon
    else:
        found["W02"] = (DONE, icon) if image(urljoin(home.url, icon), read_page) else (MISSING, "%s が画像ではない" % icon)

    touch = next((h for r, h in links if "apple-touch-icon" in r and h), None)
    found["W03"] = (MISSING, "指定なし") if not touch else (
        (DONE, touch) if image(urljoin(home.url, touch), read_page) else (MISSING, "%s が画像ではない" % touch))

    lang = next((t.get("lang", "") for t in tags("html", text)), "")
    japanese = JAPANESE.search(text) or (first and JAPANESE.search(first.text))
    found["W04"] = (DONE if lang and (lang.lower().startswith("ja") or not japanese) else MISSING,
                    (lang if lang.lower().startswith("ja") or not japanese else "%s だが、中身は日本語" % lang)
                    if lang else "指定なし")

    width = metas.get("viewport")
    locked = width and re.search(r"user-scalable\s*=\s*(no|0)|maximum-scale\s*=\s*1(\.0*)?\s*(,|$)", width)
    found["W05"] = (MISSING, "指定なし") if not width else (MISSING, "拡大を禁止している") if locked else (DONE, width)
    found["W07"] = (DONE, metas["description"][:80]) if metas.get("description") else (MISSING, "なし")
    lacking = [k for k in ("og:title", "og:description", "og:image") if not metas.get(k)]
    found["W08"] = (MISSING, "、".join(lacking) + " がない") if lacking else (
        (DONE, "題名・説明・画像あり") if image(urljoin(home.url, metas["og:image"]), read_page)
        else (MISSING, "og:image が画像ではない"))

    robots, sitemap = read_page(origin + "/robots.txt"), read_page(origin + "/sitemap.xml")
    found["W09"] = answer(robots, robots.kind == "text/plain")
    found["W10"] = answer(sitemap, sitemap.kind.endswith("xml") and "<" in sitemap.text)
    canonical = next((h for r, h in links if "canonical" in r and h), None)
    found["W11"] = (DONE, canonical) if canonical else (MISSING, "なし")

    plain = read_page(home.url.replace("https:", "http:", 1), False)
    secure = plain.status in (301, 302, 307, 308) and plain.headers.get("location", "").startswith("https://")
    found["W13"] = (DONE, "http から転送（%d）" % plain.status) if secure else (MISSING, "http から転送されない")

    heads = home.headers
    lacking = [words for words, there in (
        ("Strict-Transport-Security", "strict-transport-security" in heads),
        ("nosniff", heads.get("x-content-type-options", "").lower() == "nosniff"),
        ("埋め込み防止", "x-frame-options" in heads or "frame-ancestors" in heads.get("content-security-policy", "")),
    ) if not there]
    found["W17"] = (MISSING, "、".join(lacking) + " がない") if lacking else (DONE, "3つともある")

    nothing = read_page(origin + "/no-such-page-4c1f")
    found["W18"] = (DONE if nothing.status == 404 else MISSING, "%d を返す" % nothing.status)

    raw = [p for p in (home, first) if p and len(p.body) > 1400]
    bare = [p for p in raw if not p.headers.get("content-encoding")]
    found["W20"] = (OUT_OF_SCOPE, "圧縮が要る大きさのファイルなし") if not raw else (
        (MISSING, "%s が圧縮されていない" % urlsplit(bare[0].url).path) if bare
        else (DONE, raw[-1].headers["content-encoding"]))

    hashed = next((a for a in own if HASHED.search(a)), None)
    if hashed:
        rule = (first if hashed == own[0] else read_page(hashed)).headers.get("cache-control", "")
        age = re.search(r"max-age=(\d+)", rule)
        found["W21"] = (DONE if age and int(age.group(1)) >= MONTH else MISSING, rule or "指定なし")
    else:
        found["W21"] = OUT_OF_SCOPE, "名前にハッシュの付くファイルなし"
    return found


def answer(page, right):
    if page.status == 200 and right:
        return DONE, "あり"
    return MISSING, "200だが中身は別のもの（%s）" % (page.kind or "種類なし") if page.status == 200 else "%d" % page.status
