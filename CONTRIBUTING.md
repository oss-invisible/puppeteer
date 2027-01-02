# Contributing to invisible_puppeteer

Thanks for your interest in improving this project. Contributions are welcome via issues and pull requests.

- **Bug or idea?** Open an [issue](https://github.com/oss-invisible/puppeteer/issues/new).
- **Security issue?** Do **not** open a public issue - see [SECURITY.md](SECURITY.md).

## Scope

This repository ships the **Python wrapper** (`invisible_puppeteer`) around a pre-built patched Firefox: the
pyppeteer-style API (`invisible_puppeteer.launch`), the CLI, tests, docs, examples and packaging.

Elsewhere:

- the fingerprint, the engine download and the browser protocol client, shared by every wrapper:
  [invisible_core](https://github.com/oss-invisible/core)
- the Firefox C++ source, new preferences of the patched binary and the spoofing logic itself: the engine, released at
  [firefox_antidetect_patch](https://github.com/oss-invisible/firefox_antidetect_patch). Issues are off there, so an
  engine bug is reported here.

## Development setup

To *use* the package you do not need any of this: see [Install](README.md#install). To work on the code, on
Windows x86_64 or Linux x86_64, with [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/oss-invisible/puppeteer.git
cd puppeteer
uv venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
uv pip install -e ".[dev]"
invisible-puppeteer fetch   # download the patched Firefox binary
```

## Running tests

```bash
pytest                # unit + integration (default - fast)
pytest -m e2e         # end-to-end, requires the patched binary
```

The markers are defined in `pyproject.toml`. The default run excludes `slow` and `e2e`.

## Pull requests

1. Fork and create a topic branch (`fix/...`, `feat/...`, `docs/...`), one logical change per pull request.
2. Add or update tests for any behaviour change, and make sure the default `pytest` run is green.
3. Update `README.md` when you change behaviour a user can see.
4. Use [Conventional Commits](https://www.conventionalcommits.org/) (e.g. `fix(launcher): handle missing profile dir`).
5. Open it against `main` and link the issue. The verdict is the job `gate`, and it must be green before the merge.

## What runs on GitHub

Every round starts with one short check (`.github/workflows/short.yml`: lint, English, claims, version, way in,
install job, workflow rules) and every job that tests waits for it. No workflow runs on a date.

- A push to a branch with no open pull request runs the short check and the test files that branch adds or changes.
- A pull request runs the whole round, and installs the wheel it built as a user does (`user-install.yml`).
- The merge of a pull request reuses its verdict when nothing the round reads changed: the key is the tree of the
  commit, the pinned official suite, the runner images, the versions of the packages and the release of the
  GeoIP database (`scripts/ci_round.py`).
- `gate` is the one verdict.

## Releases

A version is proved on a line and published by promoting the files of that proof.

- A push to `engine/firefox-N` runs the whole round of `tests.yml` against the engine named by the line,
  builds the wheel and sdist once, and `gate` signs its verdict on them.
- A push to `release/N.x` runs `publish.yml`. It builds nothing: it uploads to PyPI the files signed for the
  same tree, once the engine they were proved on is published and no known defect is open.
- What `publish.yml` installs comes from a lock with hashes (`ci/py-lock/release.txt`, `scripts/release_lock.py`), which
  holds only what the publication uses. Every round builds the wheel and sdist with a second lock (`build.txt`: the same
  build tools, and what checks the files). On a tree of a line the core is the wheel that the core run named by the line
  built: it has to carry the attestation of the core commit the line names. A publication also needs the index to serve
  those bytes; a round takes the wheel before the core is published.
- The tag `v<version>` and the release page are its last job. If only that job is red, the package is on PyPI:
  run `publish.yml` by hand from the release branch and it redoes them.
- `publish-dry-run.yml` walks the same road before the day, without the upload, the record, the tag and the release:
  a release pull request on its own tree, any other change of the road on the last release, with `scripts/`,
  `.github/` and `ci/py-lock/` of the change laid over it. A change to another file is not read there and shows at the
  next release. What only the real road tries is printed by its last step.
- A new version of the core alone follows the same road, through `core-follow.yml`, in two starts from the default branch:
  - with the published version as `expect` (by hand, after each release of the core), it writes a branch
    `follow/core-<version>-<commit>` on top of the release line: the `invisible-core` pin, its hashes in
    `ci/py-lock/core.txt`, the core run and commit of `ci/engine-candidate.json`, the version number and the changelog. The summary of the run
    gives the command that opens its pull request into `engine/firefox-N`, where `tests.yml` runs whole on the merged
    line and signs it. The head of that pull request is `engine-follow/...`, a twin of the branch on the same commit,
    because the repository deletes the head of a merged pull request;
  - with that branch as `branch`, once the round is green, it gives the command that opens its pull request into
    `release/N.x`. The merge starts `publish.yml`, which cuts the tag after the upload. Without a green round it is red
    and gives no command.
- `release/N.x` and `engine/firefox-N` take a pull request and nothing else. After an upload the record of the version is
  on the branch `ledger/<version>`: the summary of the run gives the command that opens its pull request, to merge before
  the next release.

## Reporting bugs

Search the [existing issues](https://github.com/oss-invisible/puppeteer/issues) and reproduce on the latest release.
If a site or a detector flags the browser, use the
[stealth detection form](https://github.com/oss-invisible/playwright/issues/new?template=03-stealth-detection.yml)
of invisible_playwright: the fingerprint is the same for every wrapper.
Include your OS and Python version, the output of `invisible-puppeteer version`, a minimal reproduction, what you
expected, what happened, and the logs.

## License

By contributing, you agree that your contributions will be licensed under the MIT License (see [LICENSE](LICENSE)).
