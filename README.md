# SUN2000 field guide

[Open the guide](https://taras-kolodchyn.github.io/dbus-huaweisun2000-pvinverter/) · [Wiki source](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki) · [Driver](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter)

GitHub Pages serves `docs/` from `gh-pages`. The website and the downloadable HTML use the same Wiki revision. Each publication is a reviewed snapshot. Wiki edits alone do not republish the site.

## Refresh the guide

Use a separate checkout of this branch with Git, Node.js 22.13 or newer and npm.

```sh
git clone --single-branch --branch gh-pages https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter.git field-guide
cd field-guide
git clone https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter.wiki.git .wiki
npm ci --ignore-scripts
npm run build
```

For subsequent updates, run `git pull --ff-only` in the guide checkout, then `git -C .wiki pull --ff-only` and `npm run build`. A separate clean Wiki checkout also works with `npm run build -- /path/to/wiki`.

Edit the Wiki for article content. Edit `guide.css` and `guide.js` here for presentation and interactions. Keep chapter order, version labels and the two text alternatives for the Wiki diagrams in `build.cjs` in sync with the source. The build checks chapter coverage, screenshot coverage and internal anchors.

## Publish

Preview `docs/index.html` and `docs/SUN2000-Guide.html` locally. Check mobile navigation, search, images and offline use. Review the Wiki diff since the revision in `git show HEAD:docs/wiki-revision.txt` and check `git status --short` for obsolete assets. Only publish public material.

```sh
git add docs
git diff --cached --stat
git commit -m "Refresh the field guide from the Wiki"
git push origin gh-pages
```

Verify the published [Wiki revision](https://taras-kolodchyn.github.io/dbus-huaweisun2000-pvinverter/wiki-revision.txt) and both editions once the Pages deployment completes.
