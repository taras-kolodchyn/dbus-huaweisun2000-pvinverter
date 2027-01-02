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
const date = new Date(git("log", "-1", "--format=%cI")).toLocaleDateString(
  "en-GB",
  { dateStyle: "long", timeZone: "UTC" },
);
const files = git("ls-files").split("\n");
const images = new Set();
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
const chapter = groups.flatMap((x) => x[1]),
  slug = (t) =>
    t
      .toLowerCase()
      .replace(/[^a-z0-9_ -]/g, "")
      .replaceAll(" ", "-");
assert.deepEqual(
  files.filter((f) => /^[^_\/][^\/]*\.md$/.test(f)).sort(),
  chapter.map(([id]) => id + ".md").sort(),
  "Update the chapter list to match the Wiki",
);
function render(offline) {
  let nav = "",
    pages = "";
  function link(i, arrow) {
    return chapter[i]
      ? '<a href="#' +
          chapter[i][0] +
          '">' +
          (arrow === "left" ? "← " : "") +
          (chapter[i][2] || chapter[i][1]) +
          (arrow === "right" ? " →" : "") +
          "</a>"
      : "<span></span>";
  }
  for (let [group, list] of groups) {
    const dev = group.startsWith("v2"),
      letter = dev ? ' class="dev"' : "";
    nav +=
      "<div><h3" +
      letter +
      ">" +
      group +
      "</h3>" +
      (dev
        ? '<small style="padding:0 11px 6px;color:#ffde9e">Cerbo GX only · Venus OS v3.90+</small>'
        : "");
    for (let c of list) {
      let [id, title, short] = c,
        i = chapter.indexOf(c);
      nav +=
        '<a href="#' +
        id +
        '">' +
        (i >= 2 && i < 7 ? "<span>0" + (i - 1) + "</span>" : "") +
        (short || title) +
        "</a>";
      let md = fs.readFileSync(wiki + "/" + id + ".md", "utf8");
      if (id === "Home") md = md.replace(/^## .+\n/, "");
      md = md.replace(/```mermaid[\s\S]*?```/g, () =>
        id === "Before-you-start"
          ? '<div class="flow"><b>SUN2000</b><span>Modbus TCP →</span><b>GX driver</b><span>D-Bus →</span><b>PV inverter</b><span>→</span><b>GUI-v2</b><span>or</span><b>GX logging → VRM</b></div>'
          : "| Check in order | If the answer is no |\n| --- | --- |\n| 1. Is the service up? | Check the installation directory and startup entry. |\n| 2. Is a real address saved? | Set the host and unit. |\n| 3. Is the successful poll count rising? | Check the log and Modbus endpoint. |\n| 4. Is the inverter visible on the GX? | Check the device name and position. |\n\nIf all four checks pass, verify the VRM installation and device instance.",
      );
      let html = sanitize(marked.parse(md, { gfm: true }), sanitizeOptions)
        .replace(
          /<h([23])>([^<]+)<\/h\1>/g,
          (_, level, t) =>
            "<h" +
            level +
            ' id="' +
            id +
            "--" +
            slug(t) +
            '">' +
            t +
            "</h" +
            level +
            ">",
        )
        .replace(
          /<p><a href="([^"]+\.png)"><img src="[^"]+" alt="([^"]+)"[^>]*><\/a><\/p>/g,
          (_, url, alt) => {
            let file = url.split("/").pop();
            assert.match(file, /^[a-z0-9-]+\.png$/);
            const path = "assets/" + file;
            assert.equal(
              url,
              "https://raw.githubusercontent.com/wiki/taras-kolodchyn/dbus-huaweisun2000-pvinverter/" +
                path,
            );
            assert(files.includes(path));
            images.add(path);
            const data = fs.readFileSync(wiki + "/" + path);
            if (!offline) fs.writeFileSync(out + path, data);
            const image = offline
              ? "data:image/png;base64," + data.toString("base64")
              : path;
            const src = file.startsWith("gx-")
              ? "Cerbo GX · GUI-v2"
              : file.startsWith("vrm-")
                ? "VRM Portal"
                : "Local HTML demo";
            return (
              '<figure><button aria-label="Enlarge · ' +
              alt +
              '"><img src="' +
              image +
              '" width="' +
              data.readUInt32BE(16) +
              '" height="' +
              data.readUInt32BE(20) +
              '" decoding="async" alt="' +
              alt +
              '"></button><figcaption>' +
              src +
              "<span>Enlarge ⤢</span></figcaption></figure>"
            );
          },
        )
        .replace(
          /href="https:\/\/github\.com\/taras-kolodchyn\/dbus-huaweisun2000-pvinverter\/wiki(?:\/([A-Za-z0-9-]+))?(?:#([^"]+))?"/g,
          (_, page, anchor) =>
            'href="#' + (page || "Home") + (anchor ? "--" + anchor : "") + '"',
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
      pages +=
        '<article id="' +
        id +
        '"><header><b' +
        letter +
        ">" +
        (i < 2 ? (offline ? "Offline guide" : "Field guide") : group) +
        "</b>" +
        (i === 0 && !offline
          ? '<a class="save" download href="SUN2000-Guide.html">↓ Save offline</a>'
          : "") +
        '<a href="' +
        root +
        "/" +
        id +
        '" rel="noopener noreferrer" target="_blank">View on Wiki</a></header><h1>' +
        title +
        "</h1>" +
        html +
        '<div class="next">' +
        link(i - 1, "left") +
        link(i + 1, "right") +
        "</div></article>";
    }
    nav += "</div>";
  }
  const doc =
    '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><meta name="description" content="Illustrated setup, configuration and troubleshooting for Huawei SUN2000 inverters on Victron GX and VRM. Compare stable v1.2.1 and upcoming v2.0."><meta name="theme-color" content="#102b3f"><title>Huawei SUN2000 · Victron GX</title><style>' +
    fs.readFileSync("guide.css", "utf8") +
    '</style></head><body><div id="phone"><strong>SUN2000 · GX</strong><button aria-controls="contents" aria-expanded="false">☰ Chapters</button></div><div id="wrap"><aside id="contents"><a class="brand" href="#Home"><svg aria-hidden="true" viewBox="0 0 40 40" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="20" cy="20" r="9"/><path d="M20 2v4M20 34v4M2 20h4M34 20h4M7 7l3 3M30 30l3 3M7 33l3-3M30 10l3-3"/></svg><div>SUN2000<small>Victron GX · Field guide</small></div></a><input type="search" aria-label="Filter chapters" placeholder="Filter chapters by text"><output aria-live="polite"></output><nav>' +
    nav +
    "</nav><footer>" +
    (offline
      ? "Links marked ↗ require internet access."
      : '<a class="download" download href="SUN2000-Guide.html">↓ Download offline guide</a>') +
    "<br>" +
    date +
    ' · English<br><a href="' +
    root.slice(0, -5) +
    '">Project on GitHub</a></footer></aside><main>' +
    pages +
    '</main></div><dialog aria-label="Screenshot"><div><span></span><button>Close ×</button></div><img alt=""></dialog><script>' +
    fs.readFileSync("guide.js", "utf8") +
    "</script></body></html>";
  const ids = [...doc.matchAll(/ id="([^"]+)"/g)].map((m) => m[1]);
  assert.equal(new Set(ids).size, ids.length, "Duplicate IDs");
  for (const [, hash] of doc.matchAll(/href="#([^"]+)"/g))
    assert(ids.includes(hash), "Invalid link " + hash);
  for (const [, href] of doc.matchAll(/href="([^"]+)"/g))
    assert(
      /^(https:\/\/|#|SUN2000-Guide\.html$)/.test(href),
      "External links must use HTTPS",
    );
  assert(!doc.includes('<img src="http'), "Only local screenshots are allowed");
  assert.deepEqual(
    [...images].sort(),
    files.filter((f) => /^assets\/.*\.png$/.test(f)).sort(),
  );
  fs.writeFileSync(out + (offline ? "SUN2000-Guide.html" : "index.html"), doc);
  console.log(
    offline ? "Offline" : "Web",
    chapter.length,
    "chapters",
    images.size,
    "images",
    doc.length,
    "characters",
  );
}
render(false);
render(true);
fs.writeFileSync(out + ".nojekyll", "");
fs.writeFileSync(out + "wiki-revision.txt", revision + "\n");
