const documents = JSON.parse(document.getElementById("documents").textContent);
const list = document.getElementById("list");
const count = document.getElementById("count");
const project = document.getElementById("project");
const search = document.getElementById("search");
const tabs = [...document.querySelectorAll("[data-category]")];

// Filters live in the URL so that Back returns to the same view.
const params = new URLSearchParams(location.search);
let category = tabs.some((t) => t.dataset.category === params.get("type")) ? params.get("type") : "design";
search.value = params.get("q") ?? "";

const names = [...new Set(documents.map((d) => d.project))].sort((a, b) => a.localeCompare(b));
project.append(new Option("すべてのプロジェクト", ""), ...names.map((n) => new Option(n, n)));
project.value = names.includes(params.get("project")) ? params.get("project") : "";

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function copy(text, button) {
  let done = false;
  try {
    await navigator.clipboard.writeText(text);
    done = true;
  } catch {
    // The clipboard API needs HTTPS or localhost.
    const area = element("textarea");
    area.value = text;
    document.body.append(area);
    area.select();
    done = document.execCommand("copy");
    area.remove();
  }
  button.textContent = done ? "コピーしました" : "コピーできません";
  setTimeout(() => (button.textContent = "パスをコピー"), 1500);
}

function row(doc) {
  const item = element("li");
  const link = element("a", "title", doc.title);
  link.href = doc.url;
  const meta = element("div", "meta muted");
  const button = element("button", "copy", "パスをコピー");
  button.type = "button";
  button.addEventListener("click", () => copy(doc.path, button));
  meta.append(
    element("span", "project", doc.project),
    element("span", "", doc.date),
    element("span", "", doc.kind === "drawio" ? "drawio（ダウンロード）" : doc.kind),
    button,
  );
  item.append(link, meta);
  if (doc.version) item.append(...versionLines(doc.version));
  item.append(element("div", "path muted", doc.path));
  return item;
}

function versionLines(version) {
  const line = element("div", "version");
  line.append(version.production
    ? element("span", version.confirmed ? "badge live" : "badge", version.confirmed ? "本番の版" : "本番の版（未確認）")
    : element("span", "badge", "main の版"));
  line.append(element("span", "muted",
    version.commit + (version.deployed ? `（${version.deployed} デプロイ）` : "")));
  if (version.main) {
    const link = element("a", "", "未デプロイの変更あり（main の版を見る）");
    link.href = version.main;
    line.append(link);
  }
  const lines = [line];
  if (version.note) lines.push(element("div", "version warn", version.note));
  if (version.outdated.length) {
    const details = element("details", "version warn");
    details.append(
      element("summary", "", `古い可能性があります（説明しているコード${version.outdated.length}件が更新後に変わっています）`),
      element("div", "path", version.outdated.join("\n")),
    );
    lines.push(details);
  }
  return lines;
}

function show() {
  const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
  const matching = documents.filter((d) => {
    const text = `${d.title} ${d.path}`.toLowerCase();
    return (!project.value || d.project === project.value) && words.every((w) => text.includes(w));
  });
  for (const tab of tabs) {
    const own = matching.filter((d) => d.category === tab.dataset.category).length;
    tab.setAttribute("aria-pressed", tab.dataset.category === category);
    tab.dataset.count = own;
  }
  const shown = matching.filter((d) => d.category === category);
  count.textContent = shown.length ? `${shown.length}件` : "当てはまる資料がありません。";
  list.replaceChildren(...shown.map(row));

  const next = new URLSearchParams();
  if (category !== "design") next.set("type", category);
  if (project.value) next.set("project", project.value);
  if (search.value) next.set("q", search.value);
  history.replaceState(null, "", next.size ? `?${next}` : location.pathname);
}

for (const tab of tabs) {
  tab.addEventListener("click", () => {
    category = tab.dataset.category;
    show();
  });
}
project.addEventListener("change", show);
search.addEventListener("input", show);
// Reload after Back so files changed meanwhile show up.
addEventListener("pageshow", (event) => event.persisted && location.reload());
show();
