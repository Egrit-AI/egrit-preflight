# Contributing

Thanks for helping. Keep the tool small, honest and free of required services.

- Python 3.9+, standard library only. A new runtime dependency needs a strong reason in the issue first.
- Run `PYTHONPATH=src python3 -m unittest discover -s tests -t . -v` before opening a pull request, and add a test with
  every behaviour change. Negative cases (missing Docker, wrong architecture, timeout) use the scripted runner in
  `tests/fakes.py`.
- A change to the report (`report.py`, `contract.py`, `schema/`) is a change to a contract other programs read. Follow
  [docs/report-contract.md](docs/report-contract.md): regenerate the fixtures with `python3 -m tests.make_fixtures`, say
  in the pull request whether the change is additive or breaking, and add a line to `CHANGELOG.md`.
- Never turn a missing or unverifiable fact into `PASS`. Use `UNKNOWN` or `REQUIRES_HARDWARE`.
- Never add automatic privileged operations, hidden network calls, telemetry or account requirements.
- Cite a source (link and retrieval date) for any NVIDIA compatibility claim you add to the documentation.
- New to the repository? [docs/first-pull-request.md](docs/first-pull-request.md) is the short route from fork to merge.
- Open an issue before large changes. Be kind: see [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## How we write

For the README, the pages in `docs/`, and everything the command prints:

- **Say the answer or the next step first.** "Update JetPack to 6.2, then run Preflight again", not "The report
  contains a recommended action". (The version is an example.)
- **Use fewer words.** Plain British English, short sentences, no slogans and no em dashes.
- **Keep the detail, one step away.** The README says what the tool does and how to start; the rest goes in a page
  under `docs/` with a link named for what is there.
- **Say a thing once.** If two pages say it, one links to the other.
- **Do not overstate.** "Verified" means observed or attested; "declared" means somebody said so.

By contributing you agree your contribution is licensed under Apache-2.0.

## Releasing

A release is a tag; the `Release` workflow does the rest and refuses anything half done.

1. In `CHANGELOG.md`, move the `Unreleased` entries under a `## X.Y.Z (YYYY-MM-DD)` heading.
2. Write `docs/releases/vX.Y.Z.md`: what changed, and what the release cannot verify. The workflow fails without it.
   It also names the qualified wheel, one line each, exactly in this form:

   ```text
   - Build epoch: `1796001683`
   - Wheel SHA-256: `<64 lower-case hex characters>`
   - Kit SHA-256: `<64 lower-case hex characters>`
   ```

   Get both from a rebuild of the commit you will tag, with `scripts/verify_candidate_wheel.py` or `python -m build`
   with `SOURCE_DATE_EPOCH` set and the pinned backend. The workflow builds at that epoch and publishes nothing if
   the wheel's SHA-256 differs. The release notes are not in the wheel, so writing these lines does not change it.
   The kit line is the hash `scripts/build_kit.py --wheel <that wheel> --epoch <that epoch> -o
   egrit-preflight-kit-X.Y.Z.tar` prints. The workflow rebuilds the board kit the same way and publishes nothing if
   it differs; the kit goes on the GitHub release only, never to PyPI.

   From the version after 0.4.0 the notes also carry a `## Verify the wheel` section, so that a reader can check
   the hash without being told how. It holds these four commands, with the version in place of `X.Y.Z`:

   ```sh
   pip download --no-deps egrit-preflight==X.Y.Z
   sha256sum egrit_preflight-X.Y.Z-py3-none-any.whl
   python3 -m zipfile -e egrit_preflight-X.Y.Z-py3-none-any.whl egrit-preflight-X.Y.Z
   PYTHONPATH=egrit-preflight-X.Y.Z python3 -m egrit_preflight --version
   ```

   Around them, say: the first two download the wheel without installing it and print its hash, which must equal
   the `- Wheel SHA-256:` line (on macOS, `shasum -a 256` is the equivalent of `sha256sum`); the last two are the
   route for a machine with no `pip` or `venv`, where the wheel runs unpacked because Preflight has no
   dependencies. Mark that route "run once on hardware (2026-12-04)" and claim nothing stronger until a later run
   is recorded in `docs/verification.md`. `docs/install.md` shows the same block. The workflow runs
   `python scripts/check_release_notes.py docs/releases/vX.Y.Z.md` and fails if any of this is missing; run it
   yourself first.
3. Set `__version__` in `src/egrit_preflight/__init__.py` to `X.Y.Z` if it is not already. The workflow fails if the
   tag and the version differ.
4. Merge that pull request, then from an up-to-date `main`:

```bash
git tag -a vX.Y.Z -m "Egrit-Preflight vX.Y.Z"
git push origin vX.Y.Z
```

The workflow refuses a tag that is not on `main`, runs the unit tests, builds the wheel and sdist with the build backend
pinned in `.github/release-constraints.txt` at the recorded epoch, refuses a wheel that is not the qualified one, installs the wheel in a clean venv, and then, in a separate job that runs
no build code, publishes the GitHub release with the notes and both files attached. Create the `v*` tag ruleset before
the first tag, so a tag cannot be moved or deleted afterwards. A third job, in the `pypi` environment, uploads the same
files to PyPI by trusted publishing; it needs the PyPI trusted publisher and the `pypi` environment to exist first.
