#!/usr/bin/env bash
# Compare with the parent of the PR head (or the pushed commit) in a clean tree.
set -euo pipefail
target="${1:-HEAD}"
prior=$(git rev-parse --verify --end-of-options "$target^1")
output="${2:-$PWD/previous-coverage.json}"
temp=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/sun2000-previous.XXXXXXXX")
git archive "$prior" | tar -x -C "$temp"
cd "$temp"
test -d src && test -d tools || exit 1
export PYTHONPATH="$PWD/src:$PWD/tools"
export COVERAGE_FILE="$temp/.coverage"
python -m coverage run --branch --source=src,tools -m pytest -q -x
python -m coverage json -o "$output"
echo "Compared against \`${prior:0:7}\`." >> "${GITHUB_STEP_SUMMARY:-/dev/stdout}"
