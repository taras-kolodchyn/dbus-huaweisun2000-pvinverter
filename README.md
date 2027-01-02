# SUN2000 field guide

[English](https://taras-kolodchyn.github.io/dbus-huaweisun2000-pvinverter/?lang=en) · [Українська](https://taras-kolodchyn.github.io/dbus-huaweisun2000-pvinverter/?lang=uk) · [Wiki](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki) · [Publishing runs](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/workflows/field-guide.yml)

This branch holds the guide generator. The [workflow on main](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/blob/main/.github/workflows/field-guide.yml) builds the website and the self-contained offline edition from the same Wiki checkout. Publication uses the GitHub Pages environment. The tracked `docs/` directory retains the pre-automation snapshot for rollback. The workflow excludes it from checkout and publishes a fresh build. Leave local preview output out of source commits.

## Edit a chapter

1. Edit the English Wiki page or its Ukrainian counterpart with the `UK-` prefix, for example [Home](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Home) and [UK-Home](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/UK-Home).
2. Use full Wiki URLs for cross-references. Link to the matching language. Put screenshots on their own lines as PNG images from the Wiki `assets/` directory. Use only public data.
3. Translate the prose, captions and headings. Preserve shell commands, configuration keys and values. When the English source changes, the Ukrainian article displays a review notice. After reviewing the translation against the current English Markdown, replace its trailing `<!-- source-sha256: … -->` value with the SHA-256 of the exact English file. The build log prints the expected digest. For example, run `shasum -a 256 .wiki/Home.md`.
4. Newly added Markdown pages appear under More pages. When only one language is available the other version links to that source and shows a notice. Add a curated title and position in `build.cjs` for permanent chapters. Update links before deleting or renaming a chapter. A missing required chapter, broken internal link or missing image stops publication.

The site chooses a supported browser language on first visit and remembers a manual selection. Share a language and chapter directly with a link such as [Перевірка у VRM](https://taras-kolodchyn.github.io/dbus-huaweisun2000-pvinverter/?lang=uk#Verify-in-VRM).

## Publication

A Wiki event triggers a build. A scheduled check at minutes 17 and 47 of each hour compares the [published Wiki revision](https://taras-kolodchyn.github.io/dbus-huaweisun2000-pvinverter/wiki-revision.txt) and [generator revision](https://taras-kolodchyn.github.io/dbus-huaweisun2000-pvinverter/site-revision.txt) with their Git repositories. This catches direct Git pushes, deletions and generator changes. Unchanged scheduled runs skip deployment. GitHub can delay scheduled jobs.

To rebuild immediately, open **Actions → Publish field guide → Run workflow** on `main`. A failed build leaves the last successful Pages deployment online. Check the build log and fix the source before trying again.

## Local preview

Use a dedicated checkout, Git, Node.js 24 and npm.

```sh
git clone --single-branch --branch gh-pages https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter.git field-guide
cd field-guide
git clone https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter.wiki.git .wiki
npm ci --ignore-scripts
npm run build
```

For subsequent builds, run `git pull --ff-only` and `git -C .wiki pull --ff-only` first. To use another clean checkout, run `npm run build -- /path/to/wiki`.

Open `docs/index.html` and `docs/SUN2000-Guide.html` in a browser. Check search, chapter navigation, the language switch and screenshot enlargement at desktop and phone widths. Check the offline file without network access. Edit `guide.css` and `guide.js` for layout and interactions.
