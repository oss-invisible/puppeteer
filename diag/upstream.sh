#!/usr/bin/env bash
# Diagnostic only, never merged: the one upstream test of the service worker, with the files of the suite given three ages.
set -u
root="$GITHUB_WORKSPACE"; suite="${RUNNER_TEMP}/suite"
[ "$RUNNER_OS" != Windows ] || { root="$(cygpath -m "$root")"; suite="$(cygpath -m "$RUNNER_TEMP")/suite"; }
git init -q "$suite"; cd "$suite" || exit 1
git config core.longpaths true
printf '%s\n' /tests/ /tox.ini /LICENSE | MSYS2_ARG_CONV_EXCL='*' git sparse-checkout set --no-cone --stdin
git fetch -q --depth 1 --filter=blob:none https://github.com/pyppeteer/pyppeteer "$(tr -d '[:space:]' < "$root/official_suite/SHA")" || exit 1
git checkout -q FETCH_HEAD
sep=':'; [ "$RUNNER_OS" != Windows ] || sep=';'
export PYTHONPATH="$root/official_suite/shim$sep$root/official_suite" PYTHONIOENCODING=utf-8 OFFICIAL_INAPPLICABLE='[]'
xvfb=""; [ "$RUNNER_OS" = Windows ] || xvfb="xvfb-run -a"
for age in "0 seconds" "10 minutes" "1 day"; do
  for n in 1 2 3; do
    find tests/static -type f -exec touch -d "$age ago" {} +
    export OFFICIAL_LOG="$suite/log.jsonl" OFFICIAL_SKIP="$suite/log.skip"
    rm -f "$OFFICIAL_LOG" "$OFFICIAL_SKIP"
    out="$($xvfb python -m pytest tests/test_network.py -k test_response_from_service_worker -o addopts= -p plugin_port -p plugin_ours 2>&1)"
    echo "$out" | grep -E '^E |^>|passed|failed|rror' | head -8 | sed "s/^/UPS age=$age run=$n | /"
  done
done
