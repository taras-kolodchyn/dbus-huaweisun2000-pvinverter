const fs = require("node:fs"),
  { marked } = require("marked"),
  sanitize = require("sanitize-html");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const wiki = process.argv[2] || ".wiki";
const git = (...args) =>
  execFileSync("git", ["-C", wiki, ...args], { encoding: "utf8" }).trim();
assert.equal(git("status", "--porcelain"), "", "Use a clean Wiki checkout");
const revision = git("rev-parse", "HEAD");
const date = new Date(git("log", "-1", "--format=%cI"));
const files = git("ls-files", "-z").split("\0").filter(Boolean);
const out = "docs/";
fs.mkdirSync(out + "assets", { recursive: true });
const sanitizeOptions = {
  allowedTags: [...sanitize.defaults.allowedTags, "details", "summary", "img"],
  allowedAttributes: {
    a: ["href", "title"],
    img: ["src", "alt"],
    code: ["class"],
    div: ["class"],
    td: ["align"],
    th: ["align"],
  },
  allowedSchemes: ["https"],
  allowProtocolRelative: false,
};
const root =
  "https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki";
const groups = [
  [
    "Guide",
    [
      ["Home", "Huawei SUN2000 on Victron GX", "Overview"],
      ["Driver-versions", "Compare driver versions"],
    ],
  ],
  [
    "Stable · v1.2.1",
    [
      ["Before-you-start", "Before you start"],
      ["Install-on-Venus-OS", "Install on Venus OS"],
      ["Configure-the-inverter", "Configure the inverter"],
      ["Verify-on-GX", "Verify on Cerbo GX"],
      ["Verify-in-VRM", "Verify in VRM"],
    ],
  ],
  [
    "Help · v1.2.1",
    [
      ["Troubleshooting", "Troubleshooting"],
      ["Update-and-remove", "Update and remove"],
    ],
  ],
  [
    "v2.0 · In development",
    [
      ["Inverter-status", "Inverter status"],
      ["Huawei-Smart-Meter", "Huawei Smart Meter"],
      ["PV-strings-and-health", "PV strings and health"],
      ["Shadow-Mode", "Shadow Mode"],
      ["Power-diagnostics", "Power diagnostics"],
    ],
  ],
];
const { createHash } = require("node:crypto");
const translations = {
  Home: "Huawei SUN2000 на Victron GX",
  "Driver-versions": "Порівняння версій",
  "Before-you-start": "Підготовка",
  "Install-on-Venus-OS": "Встановлення на Venus OS",
  "Configure-the-inverter": "Налаштування інвертора",
  "Verify-on-GX": "Перевірка на Cerbo GX",
  "Verify-in-VRM": "Перевірка у VRM",
  Troubleshooting: "Усунення несправностей",
  "Update-and-remove": "Оновлення й видалення",
  "Inverter-status": "Стан інвертора",
  "Huawei-Smart-Meter": "Huawei Smart Meter",
  "PV-strings-and-health": "Стрінги та стан обладнання",
  "Shadow-Mode": "Shadow Mode",
  "Power-diagnostics": "Діагностика потужності",
};
const ukGroups = [
  "Довідник",
  "Стабільна · v1.2.1",
  "Допомога · v1.2.1",
  "v2.0 · У розробці",
  "Інші сторінки",
];
const pngs = new Map();
const read = (path) => {
  assert(files.includes(path), "Missing Wiki source: " + path);
  assert(fs.lstatSync(wiki + "/" + path).isFile());
  return fs.readFileSync(wiki + "/" + path);
};
const names = files
  .filter((f) => /^[^_/][^/]*\.md$/.test(f))
  .map((f) => f.slice(0, -3));
const extras = [...new Set(names.map((name) => name.replace(/^UK-/, "")))]
  .filter((id) => !Object.hasOwn(translations, id))
  .map((id) => {
    assert.match(
      id,
      /^[\p{L}\p{N}_][\p{L}\p{N}_-]*$/u,
      "Use a simple Wiki slug",
    );
    return [id, id.replaceAll("-", " ")];
  });
if (extras.length) groups.push(["More pages", extras]);
const ordered = groups.flatMap(([, items]) => items);
const slug = (t) =>
  t
    .toLowerCase()
    .replace(/[^\p{L}\p{N}_ -]/gu, "")
    .replaceAll(" ", "-");
const rawRoot =
  "https://raw.githubusercontent.com/wiki/taras-kolodchyn/dbus-huaweisun2000-pvinverter/";
function figure(url, alt, uk, offline) {
  const path = url.startsWith(rawRoot) ? url.slice(rawRoot.length) : url;
  assert.match(path, /^assets\/[a-zA-Z0-9_.-]+\.png$/);
  if (!pngs.has(path)) {
    const data = read(path);
    assert.equal(data.subarray(0, 8).toString("hex"), "89504e470d0a1a0a", path);
    pngs.set(path, data);
    fs.writeFileSync(out + path, data);
  }
  const data = pngs.get(path);
  const src = path.startsWith("assets/gx-")
    ? "Cerbo GX · GUI-v2"
    : path.startsWith("assets/vrm-")
      ? "VRM Portal"
      : uk
        ? "Локальна демонстрація"
        : "Local demo";
  const label = uk ? "Збільшити" : "Enlarge";
  return `<figure><button aria-label="${label} · ${alt}"><img ${offline ? "data-file" : "src"}="${path}" width="${data.readUInt32BE(16)}" height="${data.readUInt32BE(20)}" decoding="async" alt="${alt}"></button><figcaption>${src}<span>${label} ⤢</span></figcaption></figure>`;
}
// Convert the two simple Wiki flowcharts to accessible, offline HTML, using the actual labels.
function diagram(code) {
  const labels = Object.fromEntries(
    [...code.matchAll(/([A-Z])[\[{]([^\]}\n]+)[\]}]/g)].map((m) => [
      m[1],
      m[2],
    ]),
  );
  const { A, B, C, D, E, F, H, I, J } = labels;
  if (code.includes("flowchart LR") && [A, B, C, D, E, F].every(Boolean)) {
    const edges = [...code.matchAll(/-->\|([^|]+)\|/g)].map((m) => m[1]);
    if (edges.length === 2)
      return `<div class="flow"><b>${A}</b><span>${edges[0]} →</span><b>${B}</b><span>${edges[1]} →</span><b>${C}</b><span>→</span><b>${D}</b><span>/</span><b>${E} → ${F}</b></div>`;
  }
  if (
    code.includes("flowchart TD") &&
    [A, B, C, D, E, F, H, I, J].every(Boolean)
  ) {
    const uk = code.includes("|Ні|");
    return `| ${uk ? "Що перевірити" : "Check in order"} | ${uk ? "Якщо відповідь «ні»" : "If the answer is no"} |
| --- | --- |
| 1. ${A} | ${B} |
| 2. ${C} | ${D} |
| 3. ${E} | ${F} |
| 4. ${H} | ${I} |

${uk ? "Якщо всі перевірки пройдено" : "If all checks pass"} — ${J}.`;
  }
  return code;
}
function chapterBody(id, uk, offline) {
  const enFile = id + ".md",
    ukFile = "UK-" + enFile;
  const file = uk ? ukFile : enFile;
  const source = names.includes(file.slice(0, -3))
    ? file
    : uk
      ? enFile
      : ukFile;
  const md = read(source).toString("utf8");
  let note = "";
  if (file !== source)
    note = uk
      ? "Перекладу ще немає. Нижче наведено англійський оригінал."
      : "This page is currently available in Ukrainian.";
  else if (uk && files.includes(enFile)) {
    const digest = createHash("sha256").update(read(enFile)).digest("hex");
    if (!md.includes("<!-- source-sha256: " + digest + " -->")) {
      note =
        "Англійський оригінал змінився. Перемкніться на English, щоб звірити останні зміни.";
      console.warn("Translation needs review:", id, digest);
    }
  }
  let markdown = id === "Home" ? md.replace(/^## .+\n/, "") : md;
  markdown = markdown.replace(/```mermaid[\s\S]*?```/g, diagram);
  const used = new Set();
  const html = sanitize(marked.parse(markdown, { gfm: true }), sanitizeOptions)
    .replace(/<h([2-6])>(.*?)<\/h\1>/g, (_, level, t) => {
      const base = id + "--" + slug(t.replace(/<[^>]+>/g, ""));
      let key = base,
        n = 1;
      while (used.has(key)) key = base + "-" + n++;
      used.add(key);
      return `<h${level} id="${key}">${t}</h${level}>`;
    })
    .replace(
      /<p>(?:<a href="([^"]+\.png)">)?<img src="([^"]+)" alt="([^"]*)"[^>]*>(?:<\/a>)?<\/p>/g,
      (_, link, url, alt) => {
        if (link) assert.equal(url, link);
        return figure(url, alt, uk, offline);
      },
    )
    .replace(
      /href="https:\/\/github\.com\/taras-kolodchyn\/dbus-huaweisun2000-pvinverter\/wiki(?:\/([^"#/]+))?(?:#([^"]+))?"/g,
      (_, page, anchor) => {
        const to = decodeURIComponent(page || "Home").replace(/^UK-/, "");
        assert(
          ordered.some(([key]) => key === to),
          "Missing chapter " + to,
        );
        return `href="#${to}${anchor ? "--" + slug(decodeURIComponent(anchor)) : ""}"`;
      },
    )
    .replaceAll("<table>", '<div class="table"><table>')
    .replaceAll("</table>", "</table></div>")
    .replaceAll(
      '<a href="https:',
      '<a target="_blank" rel="noopener noreferrer" href="https:',
    )
    .replace(
      "Select an image for full resolution.",
      "Select an image to enlarge it.",
    );
  for (const tag of html.matchAll(/<img\b[^>]*>/g))
    assert(
      tag[0].includes(' decoding="async"'),
      "Unsupported image. Use a Wiki PNG on a separate line.",
    );
  return {
    source: source.slice(0, -3),
    content: (note ? `<p class="notice">${note}</p>` : "") + html,
  };
}
function edition(uk, offline) {
  const pick = (en, ua) => (uk ? ua : en);
  const language = uk ? "uk" : "en";
  const title = ([id, en]) => (uk ? translations[id] || en : en);
  const short = (item) =>
    item[0] === "Home" ? pick("Overview", "Огляд") : title(item);
  const link = (i, left) =>
    ordered[i]
      ? `<a href="#${ordered[i][0]}">${left ? "← " : ""}${short(ordered[i])}${left ? "" : " →"}</a>`
      : "<span></span>";
  const picker = `<div class="languages" role="group" aria-label="${pick("Language", "Мова")}"><button lang="en" data-lang="en" aria-pressed="${!uk}">English</button><button lang="uk" data-lang="uk" aria-pressed="${uk}">Українська</button></div>`;
  const download = `<a class="save" download href="SUN2000-Guide.html">↓ ${pick("Save offline", "Зберегти офлайн")}</a>`;
  let nav = "",
    articles = "";
  for (const [index, [group, items]] of groups.entries()) {
    const section = pick(group, ukGroups[index]);
    const dev = index === 3 ? ' class="dev"' : "";
    nav += `<div><h3${dev}>${section}</h3>${dev ? "<small>" + pick("Cerbo GX only", "Лише Cerbo GX") + " · Venus OS v3.90+</small>" : ""}`;
    for (const item of items) {
      const [id] = item,
        i = ordered.indexOf(item);
      const { source, content } = chapterBody(id, uk, offline);
      nav += `<a href="#${id}">${index === 1 ? "<span>0" + (i - 1) + "</span>" : ""}${short(item)}</a>`;
      articles += `<article id="${id}"><header><b${dev}>${i < 2 ? (offline ? pick("Offline guide", "Офлайн-довідник") : pick("Field guide", "Довідник")) : section}</b>${i === 0 && !offline ? download : ""}<a href="${root}/${source}" rel="noopener noreferrer" target="_blank">${pick("View on Wiki", "У Wiki")}</a></header>
    <h1>${title(item)}</h1>${content}
    <div class="next">${link(i - 1, true)}${link(i + 1, false)}</div></article>`;
    }
    nav += "</div>";
  }
  const search = pick("Search the guide", "Пошук у довіднику");
  const body = `<div id="phone"><strong>SUN2000</strong>${picker}<button aria-controls="contents" aria-expanded="false">☰ ${pick("Menu", "Меню")}</button></div>
 <div id="wrap"><aside id="contents"><a class="brand" href="#Home">
 <svg aria-hidden="true" viewBox="0 0 40 40" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="20" cy="20" r="9"/><path d="M20 2v4M20 34v4M2 20h4M34 20h4M7 7l3 3M30 30l3 3M7 33l3-3M30 10l3-3"/></svg>
 <div>SUN2000<small>Victron GX · ${pick("Field guide", "Довідник")}</small></div></a>${picker}
 <input type="search" aria-label="${search}" placeholder="${search}"><output aria-live="polite"></output><nav>${nav}</nav>
 <footer>${offline ? pick("Links marked ↗ require internet access.", "Для посилань ↗ потрібен інтернет.") : download}<br>${date.toLocaleDateString(uk ? "uk-UA" : "en-GB", { dateStyle: "long", timeZone: "UTC" })}<br><a href="${root.slice(0, -5)}">${pick("Project on GitHub", "Проєкт на GitHub")}</a></footer></aside>
 <main>${articles}</main></div><dialog aria-label="${pick("Screenshot", "Знімок екрана")}"><div><span></span><button>${pick("Close", "Закрити")} ×</button></div><img alt=""></dialog>`;
  const ids = [...body.matchAll(/ id="([^"]+)"/g)].map((m) => m[1]);
  assert.equal(new Set(ids).size, ids.length, "Duplicate IDs");
  for (const [, href] of body.matchAll(/href="([^"]+)"/g)) {
    if (href.startsWith("#"))
      assert(ids.includes(href.slice(1)), language + " missing link " + href);
    else assert(/^(https:\/\/|SUN2000-Guide\.html$)/.test(href), href);
  }
  return body;
}
for (const offline of [false, true]) {
  const en = edition(false, offline),
    uk = edition(true, offline);
  const embedded = offline
    ? Object.fromEntries(
        [...pngs].map(([file, data]) => [
          file,
          "data:image/png;base64," + data.toString("base64"),
        ]),
      )
    : {};
  const doc = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><meta name="description" content="Huawei SUN2000 on Victron GX and VRM · Illustrated guide in English and Ukrainian · Ілюстрований довідник"><meta name="theme-color" content="#102b3f"><title>Huawei SUN2000 · Victron GX</title><style>${fs.readFileSync("guide.css", "utf8")}</style></head>
 <body><div id="guide">${en}</div><template id="uk">${uk}</template>
 <script>const embedded=${JSON.stringify(embedded)};\n${fs.readFileSync("guide.js", "utf8")}</script></body></html>`;
  fs.writeFileSync(out + (offline ? "SUN2000-Guide.html" : "index.html"), doc);
  console.log(
    offline ? "Offline" : "Web",
    ordered.length,
    "chapters in each language",
    pngs.size,
    "images",
    doc.length,
    "characters",
  );
}
fs.writeFileSync(out + ".nojekyll", "");
fs.writeFileSync(out + "wiki-revision.txt", revision + "\n");
