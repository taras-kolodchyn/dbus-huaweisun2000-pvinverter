const view = document.getElementById("guide");
const templates = {
  en: view.cloneNode(true),
  uk: document.getElementById("uk").content,
};
const key = "sun2000-guide.language";
const supported = (value) => ["en", "uk"].includes(value);
let saved;
try {
  saved = localStorage.getItem(key);
} catch {}
const explicit = new URL(location.href).searchParams.get("lang");
const preferred = (navigator.languages || [navigator.language])
  .map((locale) => locale.split("-")[0])
  .find(supported);
let listeners;
function fragment() {
  const hash = location.hash.slice(1);
  try {
    return decodeURIComponent(hash);
  } catch {
    return "";
  }
}
function mount(lang) {
  listeners?.abort();
  listeners = new AbortController();
  document.documentElement.lang = lang;
  const uk = lang === "uk";
  const pick = (en, ua) => (uk ? ua : en);
  view.replaceChildren(...templates[lang].cloneNode(true).childNodes);
  for (const img of view.querySelectorAll("img[data-file]"))
    img.src = embedded[img.dataset.file];
  for (const button of view.querySelectorAll("[data-lang]")) {
    button.onclick = () => {
      const next = button.dataset.lang;
      const url = new URL(location.href);
      url.searchParams.set("lang", next);
      const current = document.querySelector("article.current");
      if (current) url.hash = current.id;
      try {
        localStorage.setItem(key, next);
      } catch {}
      try {
        history.replaceState(null, "", url);
      } catch {
        location.hash = url.hash;
      }
      if (next === lang) return;
      mount(next);
      const visible = [...view.querySelectorAll('[aria-pressed="true"]')].find(
        (el) => el.offsetWidth,
      );
      visible?.focus({ preventScroll: true });
    };
  }
  const pages = [...document.querySelectorAll("article")],
    menu = document.querySelector("aside"),
    toggle = document.querySelector("#phone [aria-controls]"),
    nav = [...menu.querySelectorAll("nav a")],
    q = menu.querySelector("input"),
    d = document.querySelector("dialog");
  function side(active) {
    toggle.setAttribute("aria-expanded", String(active));
    menu.classList.toggle("open", active);
    if (active) q.focus();
  }
  toggle.onclick = () => side(!menu.classList.contains("open"));
  document.addEventListener(
    "keydown",
    (e) => {
      if (e.key === "Escape") side(false);
    },
    { signal: listeners.signal },
  );
  function draw() {
    let el = document.getElementById(fragment()),
      page =
        el?.closest("article") ||
        pages.find((x) => fragment().startsWith(x.id + "--")) ||
        pages[0];
    pages.forEach((x) => x.classList.toggle("current", x === page));
    document.body.classList.add("js");
    nav.forEach((a) => {
      if (a.getAttribute("href") === "#" + page.id) {
        a.setAttribute("aria-current", "page");
        if (menu.offsetWidth)
          menu.scrollTop = Math.max(0, a.offsetTop - menu.clientHeight * 0.65);
      } else a.removeAttribute("aria-current");
    });
    side(false);
    document.title = page.querySelector("h1").textContent + " · SUN2000";
    if (el && el.closest("article") === page && el !== page) {
      el.closest("details")?.setAttribute("open", "");
      el.scrollIntoView();
    } else window.scrollTo(0, 0);
  }
  onhashchange = draw;
  const search = pages.map((page) =>
    page.textContent.replace(/\s+/g, " ").toLowerCase(),
  );
  q.oninput = () => {
    let val = q.value.trim().toLowerCase(),
      words = val.split(/\s+/);
    nav.forEach(
      (a, i) => (a.hidden = !words.every((word) => search[i].includes(word))),
    );
    menu.querySelector("output").textContent = val
      ? nav.filter((a) => !a.hidden).length +
        pick(" of ", " із ") +
        nav.length +
        pick(" chapters", " розділів")
      : "";
  };
  q.onkeydown = (e) => {
    if (e.key === "Enter") nav.find((a) => !a.hidden)?.click();
  };
  document.addEventListener(
    "click",
    (e) => {
      let a = e.target.closest("a");
      if (a && a.hash && a.getAttribute("href").startsWith("#")) {
        q.value = "";
        q.oninput();
        if (location.hash === a.hash) draw();
        side(false);
      }
      if (!e.target.closest("#phone,aside")) side(false);
    },
    { signal: listeners.signal },
  );
  for (let fig of document.querySelectorAll("figure")) {
    let img = fig.querySelector("img");
    fig.onclick = () => {
      let target = d.querySelector("img");
      target.src = img.src;
      target.alt = img.alt;
      d.querySelector("span").textContent = img.alt;
      d.showModal();
    };
  }
  d.onclick = (e) => {
    if (e.target !== d.querySelector("img")) d.close();
  };
  d.onclose = () => d.querySelector("img").removeAttribute("src");
  for (let pre of document.querySelectorAll("pre")) {
    let bar = document.createElement("div"),
      b = document.createElement("button");
    bar.className = "codebar";
    bar.textContent = pre.querySelector(".language-sh")
      ? pick("GX SHELL", "ТЕРМІНАЛ GX")
      : pick("TEXT", "ТЕКСТ");
    if (
      pre.closest("#Power-diagnostics") &&
      pre.textContent.includes("tools/venus_control_panel.py")
    )
      bar.textContent = pick("LOCAL SHELL", "ЛОКАЛЬНИЙ ТЕРМІНАЛ");
    b.textContent = pick("Copy", "Копіювати");
    bar.append(b);
    pre.before(bar);
    b.onclick = async () => {
      let text = pre.textContent.trimEnd();
      try {
        await navigator.clipboard.writeText(text);
        b.textContent = pick("Copied", "Скопійовано");
      } catch {
        let sel = window.getSelection();
        sel.removeAllRanges();
        let r = document.createRange();
        r.selectNodeContents(pre);
        sel.addRange(r);
        b.textContent = document.execCommand("copy")
          ? pick("Copied", "Скопійовано")
          : pick("Selected", "Виділено");
      }
      setTimeout(() => (b.textContent = pick("Copy", "Копіювати")), 2000);
    };
  }
  draw();
}
mount([explicit, saved, preferred, "en"].find(supported));
