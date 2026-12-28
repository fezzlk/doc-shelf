const {products, items: ITEMS} = JSON.parse(document.getElementById("data").textContent);
const main = document.getElementById("main"), more = document.getElementById("more");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const n = v => Number(v).toLocaleString("ja-JP");
const CHECK = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="m2.4 6.3 2.4 2.4 4.8-5.2" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const WORD = {done: "済", missing: "未", none: "対象外", unknown: "未確認"};
const mark = s => `<span class="mark ${s}">${{done: CHECK, missing: "", none: "–", unknown: "?"}[s]}</span>`;
const out = (text, url, c = "") => `<a class="${c}" href="${esc(url)}" target="_blank" rel="noopener">${esc(text)}</a>`;
const links = p => `<div class="links">${p.links.map(([t, u], i) => out(t, u, i === 0 && /本番|開く/.test(t) ? "main" : "")).join("")}${p.folder ? `<button type="button" data-copy="${esc(p.folder)}">フォルダ</button>` : ""}</div>`;
const total = p => Object.values(p.use).reduce((a, b) => a + b, 0);
// A product with a log has requests to count; without an answer it is unknown, not zero.
const access = p => p.use ? n(total(p)) : p.log ? "未確認" : "";
const errors = (p, i, zero) => !p.errors ? "" : p.error_count ? `<button type="button" class="err" data-i="${i}" data-f="err">エラー ${n(p.error_count)}件</button>` : zero;
const list = (p, i) => p.setup ? `<div class="list">${p.setup.map(([s], k) => `<button type="button" data-i="${i}" data-f="${k}" aria-label="${ITEMS[k]} ${WORD[s]}">${mark(s)}<span class="${s === "done" ? "" : "sub"}">${ITEMS[k]}</span></button>`).join("")}</div>` : "";
const jobs = p => p.jobs.map(([a, b]) => `${esc(a)}（${esc(b)}）`).join("、");
const name = (p, i) => `<button type="button" class="name" data-i="${i}">${esc(p.name)}</button>`;

// Each card goes to the shortest column, so the order stays close to the list.
const count = () => Math.max(1, Math.min(3, Math.floor(innerWidth / 400)));
function columns(cards) {
  const all = Array.from({length: count()}, () => ({height: 0, html: ""}));
  for (const [height, html] of cards) {
    const to = all.reduce((a, b) => b.height < a.height ? b : a);
    to.height += height; to.html += html;
  }
  return all.map(c => `<div>${c.html}</div>`).join("");
}
const narrow = matchMedia("(max-width:900px)");
const views = {
  table: () => {
    // On a phone the marks come first, and the links are reached by scrolling sideways.
    const row = (first, open, middle, last) => narrow.matches ? first + middle + last + open : first + open + middle + last;
    const head = row(`<th class="l who">名前</th>`, `<th class="l">開く</th>`, ITEMS.map(x => `<th><span>${x}</span></th>`).join(""), `<th class="r">アクセス</th><th class="r">エラー</th>`);
    return `<div class="scroll" tabindex="0" role="region" aria-label="持ち物の表"><table class="t"><thead><tr>${head}</tr></thead><tbody>${products.map((p, i) => `<tr>${row(
      `<td class="l who">${name(p, i)}<br><span class="stage">${esc(p.stage)}</span></td>`, `<td class="l">${links(p)}</td>`,
      p.setup ? p.setup.map(([s, d], k) => `<td><button type="button" class="cell" data-i="${i}" data-f="${k}" title="${esc(d)}" aria-label="${ITEMS[k]} ${WORD[s]}">${mark(s)}</button></td>`).join("") : `<td class="jobs sub" colspan="${ITEMS.length}">${jobs(p)}</td>`,
      `<td class="r num">${access(p)}</td><td class="r">${errors(p, i, `<span class="zero">0</span>`)}</td>`)}</tr>`).join("")}</tbody></table></div>`;
  },
  cards: () => `<div class="g">${columns(products.map((p, i) => [p.setup ? 10 : 5, `<section class="c"><div class="top">${name(p, i)}<span class="stage">${esc(p.stage)}</span></div>${links(p)}${list(p, i)}${p.jobs.length ? `<p class="jobs sub">${jobs(p)}</p>` : ""}
    ${access(p) ? `<div class="foot"><span><b>${access(p)}</b> <span class="sub">アクセス</span></span>${errors(p, i, `<span class="sub">エラーなし</span>`)}</div>` : ""}</section>`]))}</div>`,
  compact: () => `<div class="k"><div class="legend"><span><i class="done"></i>済</span><span><i class="missing"></i>未</span><span><i class="none"></i>対象外</span><span><i class="unknown"></i>未確認</span><span>左から ${ITEMS.join("、")}</span></div>${products.map((p, i) => `<section class="row"><span class="ico" aria-hidden="true">${esc([...p.name][0].toUpperCase())}</span>
    <div class="who">${name(p, i)}<div class="meta">${esc(p.stage)}${access(p) ? `・アクセス ${access(p)}` : ""}</div></div>${links(p)}
    ${p.setup ? `<div class="bar">${p.setup.map(([s, d], k) => `<button type="button" class="${s}" data-i="${i}" data-f="${k}" title="${esc(`${ITEMS[k]}: ${WORD[s]}`)}" aria-label="${ITEMS[k]} ${WORD[s]}"></button>`).join("")}</div>` : `<div class="meta jobs">${jobs(p)}</div>`}
    <div class="right">${errors(p, i, "")}</div></section>`).join("")}</div>`,
};

function detail(p, focus) {
  const row = (state, title, words, hit) => `<li class="${hit ? "hit" : ""}">${mark(state)}<span>${esc(title)}</span><span class="${state === "done" ? "" : "sub"}">${esc(words)}</span></li>`;
  const setup = p.setup ? `<section><h3>整備</h3><ul>${p.setup.map(([s, d], k) => row(s, ITEMS[k], d, String(k) === focus)).join("")}</ul></section>` : "";
  const checks = p.checks.length ? `<section><h3>チェックリスト</h3>${p.checks.map(c => `<details><summary>${esc(c.title)}</summary><ul>${c.items.map(([title, state, words]) => row(state, title, words)).join("")}</ul></details>`).join("")}</section>` : "";
  const run = p.jobs.length ? `<section><h3>この Mac で動くもの</h3><ul>${p.jobs.map(([a, b, s]) => row(s, a, b)).join("")}</ul></section>` : "";
  const note = p.use_note ? `<p class="sub">${esc(p.use_note)}</p>` : "";
  const use = p.log ? `<section><h3>直近7日の利用</h3>${p.use ? `<p>${Object.entries(p.use).map(([k, v]) => `${esc(k)} ${n(v)}件`).join("、") || "ありません"}</p>` : ""}${note}</section>` : "";
  const cut = p.errors && p.error_count > p.errors.length ? `<p class="sub">新しい${p.errors.length}件だけを出しています</p>` : "";
  const failed = p.errors ? `<section class="errs"><h3>直近7日のエラー</h3>${p.errors.length ? `<ul>${p.errors.map(e => `<li><span>${esc(e.time.slice(5).replace("-", "/"))}　${e.status}${e.where ? `　${esc(e.where)}` : ""}</span><code>${esc(e.method)} ${esc(e.path)}</code></li>`).join("")}</ul>${cut}<p>${out("ログを開く", p.log, "under")}</p>` : "<p>ありません</p>"}</section>` : "";
  more.innerHTML = `<div class="in"><button type="button" class="close">閉じる</button><div><h2>${esc(p.name)}</h2><p class="sub">${esc(p.stage)}${p.touched ? `・${esc(p.touched.replaceAll("-", "/"))} に更新` : ""}</p></div>${links(p)}${focus === "err" ? failed + setup + checks + run + use : setup + checks + run + use + failed}${p.folder ? `<section><h3>フォルダ</h3><code>${esc(p.folder)}</code></section>` : ""}</div>`;
  more.showModal();
  more.scrollTop = 0;
}

// The choice stays on this device. Storage may be refused; the page still works.
let view = "table", drawn = 0;
try { view = localStorage.getItem("operations-view") || view; } catch {}
if (!Object.hasOwn(views, view)) view = "table";
function draw() {
  document.body.dataset.view = view;
  drawn = count();
  main.innerHTML = views[view]();
  for (const b of document.querySelectorAll("[data-v]")) b.setAttribute("aria-pressed", b.dataset.v === view);
}
async function copy(button) {
  let ok = true;
  try { await navigator.clipboard.writeText(button.dataset.copy); } catch {  // Plain HTTP has no clipboard.
    const area = document.createElement("textarea");
    area.value = button.dataset.copy;
    (button.closest("dialog") || document.body).append(area);
    area.select();
    ok = document.execCommand("copy");
    area.remove();
  }
  button.textContent = ok ? "コピー済" : "失敗";
  setTimeout(() => button.textContent = "フォルダ", 1200);
}
if (main) {
  document.addEventListener("click", e => {
    if (e.target === more) return more.close();
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.v) {
      view = b.dataset.v;
      try { localStorage.setItem("operations-view", view); } catch {}
      draw();
    } else if (b.dataset.copy) copy(b);
    else if (b.dataset.i) detail(products[b.dataset.i], b.dataset.f);
    else if (b.classList.contains("close")) more.close();
  });
  narrow.addEventListener("change", () => view === "table" && draw());
  addEventListener("resize", () => view === "cards" && count() !== drawn && draw());
  draw();
}
