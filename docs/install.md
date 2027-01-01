# Install Egrit-Preflight

Needs Python 3.9 or later and no other Python packages. Choose a published
version from the [official PyPI release history](https://pypi.org/project/egrit-preflight/#history).
Open that version's **Download files** and the matching `v`-prefixed tag on
[GitHub Releases](https://github.com/Egrit-AI/egrit-preflight/releases). Use the
notes for that exact tag, not the source README or a search snippet, to verify
the wheel and determine what the release supports.

The `pack` and `verify` commands are in 0.3.0 and later; 0.2.1 and earlier have
neither. Signature verification needs the optional `verify` extra.

### Quick install with pipx or uv

On a machine that can reach PyPI, pipx or uv installs the command in its own environment. Pin the version:

```sh
pipx install "egrit-preflight==0.8.0"
uv tool install "egrit-preflight==0.8.0"
```

To run it once without installing, use `uvx --from "egrit-preflight==0.8.0" egrit-preflight doctor`.

These routes trust PyPI's copy. To check the wheel's digest yourself, or to carry it to a machine with no network, use the steps below. With the 0.6.0 pin, all three commands printed `egrit-preflight 0.6.0` on 2026-12-18, on x86_64 Linux with pipx 1.21.8 and uv 0.14.0. They have not been run again with the 0.7.0 or 0.8.0 pin, and have not been run on a Jetson.

### Verify the wheel

In a new directory on a connected machine, replace `X.Y.Z` once with the
chosen published version (without the leading `v`). Keep these variables for
the rest of the examples, including on a receiving machine if you transfer
the wheel:

```sh
VERSION='X.Y.Z'
WHEEL="egrit_preflight-${VERSION}-py3-none-any.whl"
UNPACKED="egrit-preflight-${VERSION}"
VENV=".preflight-venv-${VERSION}"
```

Download the versioned wheel without installing it:

```sh
python3 -m pip download --index-url https://pypi.org/simple --only-binary=:all: --no-deps "egrit-preflight==${VERSION}"
```

If your environment cannot reach the public index, use the exact wheel link
under **Download files** or the matching GitHub release asset. Verify the
downloaded wheel with the same command before and after any offline transfer:

```sh
sha256sum "$WHEEL"   # macOS: shasum -a 256 "$WHEEL"
```

Compare its 64-character digest with the `- Wheel SHA-256:` line in that tag's
release notes. If the expected digest is unavailable, or the digests differ,
do not use the file.

Choose a new, unoccupied `VENV` path. A fresh environment ensures the
locally verified wheel is installed instead of reusing a same-version copy.
The command stops if the destination already exists; choose a different
path rather than deleting or reusing an environment.

```sh
test ! -e "$VENV" && test ! -L "$VENV" &&
  python3 -m venv "$VENV" &&
  . "$VENV/bin/activate" &&
  python3 -m pip install --no-index --no-deps "./$WHEEL" &&
  egrit-preflight --version
```

For the optional signature verifier, use the same fresh environment setup on a
connected machine, replacing only the `pip install` command (keep its trailing
`&&`) with
`python3 -m pip --disable-pip-version-check install "./${WHEEL}[verify]"`.
The base package still comes from the checked local wheel; only optional
dependency resolution may use the index.

Where there is no `pip` or `venv` (a board image may have neither), Preflight
has no dependencies for its base CLI, so the verified wheel can run unpacked.
Use the same `WHEEL` and `UNPACKED` variables in the directory containing the
verified wheel. Choose a new, unoccupied `UNPACKED` directory; the command stops
rather than overlaying any existing copy.

```sh
test ! -e "$UNPACKED" && test ! -L "$UNPACKED" &&
  python3 -m zipfile -e "$WHEEL" "$UNPACKED" &&
  PYTHONPATH="$UNPACKED" python3 -m egrit_preflight --version
```

Every command then runs as `PYTHONPATH="$UNPACKED" python3 -m egrit_preflight ...`;
to remove it, delete the folder. This unpacked route was run once on hardware (2026-12-04), with the
0.3.0 wheel, and nothing more is claimed for it.

To install from the current source:

```sh
git clone https://github.com/Egrit-AI/egrit-preflight.git
cd egrit-preflight
python3 -m venv .venv && . .venv/bin/activate
pip install .
egrit-preflight --version
```

The image commands (`doctor`, `image`, `smoke`, `report`) also need Docker (Docker Engine on Linux, Docker Desktop on macOS); `device --inventory` does not. Setup: [Linux](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/linux.md),
[macOS](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/macos.md), [troubleshooting](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/troubleshooting.md).
