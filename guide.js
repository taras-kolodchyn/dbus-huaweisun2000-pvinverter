const pages = [...document.querySelectorAll("article")],
  menu = document.querySelector("aside"),
  toggle = document.querySelector("#phone button"),
  nav = [...menu.querySelectorAll("nav a")],
  q = menu.querySelector("input"),
  d = document.querySelector("dialog");
function side(active) {
  toggle.setAttribute("aria-expanded", String(active));
  menu.classList.toggle("open", active);
  if (active) q.focus();
}
toggle.onclick = () => side(!menu.classList.contains("open"));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") side(false);
});
function draw() {
  let el = document.getElementById(location.hash.slice(1)),
    page = el?.closest("article") || pages[0];
  pages.forEach((x) => x.classList.toggle("current", x === page));
  document.body.classList.add("js");
  nav.forEach((a) => {
    if (a.hash === "#" + page.id) {
      a.setAttribute("aria-current", "page");
      if (menu.offsetWidth)
        menu.scrollTop = Math.max(0, a.offsetTop - menu.clientHeight * 0.65);
    } else a.removeAttribute("aria-current");
  });
  side(false);
  document.title = page.querySelector("h1").textContent + " · SUN2000";
  if (el && el !== page) {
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
    ? nav.filter((a) => !a.hidden).length + " of " + nav.length + " chapters"
    : "";
};
q.onkeydown = (e) => {
  if (e.key === "Enter") nav.find((a) => !a.hidden)?.click();
};
document.addEventListener("click", (e) => {
  let a = e.target.closest("a");
  if (a && a.hash && a.getAttribute("href").startsWith("#")) {
    q.value = "";
    q.oninput();
    if (location.hash === a.hash) draw();
    side(false);
  }
  if (!e.target.closest("#phone,aside")) side(false);
});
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
  bar.textContent = pre.querySelector(".language-sh") ? "GX SHELL" : "TEXT";
  if (
    pre.closest("#Power-diagnostics") &&
    pre.textContent.includes("tools/venus_control_panel.py")
  )
    bar.textContent = "LOCAL SHELL";
  b.textContent = "Copy";
  bar.append(b);
  pre.before(bar);
  b.onclick = async () => {
    let text = pre.textContent.trimEnd();
    try {
      await navigator.clipboard.writeText(text);
      b.textContent = "Copied";
    } catch {
      let sel = window.getSelection();
      sel.removeAllRanges();
      let r = document.createRange();
      r.selectNodeContents(pre);
      sel.addRange(r);
      b.textContent = document.execCommand("copy") ? "Copied" : "Selected";
    }
    setTimeout(() => (b.textContent = "Copy"), 2000);
  };
}
draw();
