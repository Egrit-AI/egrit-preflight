"""Local, non-publishing smoke for two installs of the same Preflight wheel.

Run with the crypto environment's Python and -I, outside the source checkout.
This stages test-only signed fixtures; it does not exercise hardware or trust
a real receipt.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from zipfile import ZipFile


def clean_env(root):
    # In particular, do not inherit PYTHONPATH, PYTHONHOME, credentials or format settings.
    home = root / "home"
    home.mkdir()
    return {
        "HOME": str(home), "PATH": os.defpath, "PYTHONNOUSERSITE": "1",
        "LANG": "C.UTF-8", "TZ": "UTC",
    }


def invocation(argv, root, env):
    return subprocess.run(tuple(map(str, argv)), cwd=root, env=env,
                          text=True, capture_output=True, timeout=30, check=False)


def probe(python, root, env):
    command = r"""
import hashlib, importlib.metadata as m, importlib.util as u, json, pathlib, sys
import egrit_preflight as p
loc = pathlib.Path(p.__file__).parent.resolve()
assert loc.is_relative_to(pathlib.Path(sys.prefix).resolve()), (loc, sys.prefix)
d = m.distribution("egrit-preflight")
assert "verify" in d.metadata.get_all("Provides-Extra", [])
print(json.dumps({
    "version": d.version,
    "crypto": None if u.find_spec("cryptography") is None else m.version("cryptography"),
    "files": {name: hashlib.sha256((loc / name).read_bytes()).hexdigest()
              for name in ("__init__.py", "__main__.py", "cli.py", "verify.py")},
}))
"""
    result = invocation((python, "-I", "-c", command), root, env)
    if result.returncode != 0:
        raise RuntimeError(f"installed package probe failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def main():
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--base", type=lambda p: Path(p).resolve(), required=True)
    a.add_argument("--crypto", type=lambda p: Path(p).resolve(), required=True)
    a.add_argument("--wheel", type=lambda p: Path(p).resolve(), required=True)
    a.add_argument("--fixture-source", type=lambda p: Path(p).resolve(), required=True)
    a.add_argument("--crypto-version", required=True)
    args = a.parse_args()
    if not __debug__:
        raise SystemExit("Run the installed verifier smoke without Python optimisation.")
    assert Path(sys.prefix).resolve() == args.crypto
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = clean_env(root)
        base = probe(args.base / "bin/python", root, env)
        crypto = probe(args.crypto / "bin/python", root, env)
        assert base["crypto"] is None, base
        assert crypto["crypto"] == args.crypto_version, crypto
        assert base["version"] == crypto["version"]
        with ZipFile(args.wheel) as archive:
            assert base["files"] == crypto["files"] == {
                name: hashlib.sha256(archive.read(f"egrit_preflight/{name}")).hexdigest()
                for name in base["files"]
            }
        # The test helpers are loaded by exact file path, never by adding src/ to imports.
        helpers = runpy.run_path(str(args.fixture_source))
        keys = helpers["Keys"]()
        receipt = keys.sign_receipt(helpers["A_RECEIPT"], keys.receipt)
        pack = keys.sign_pack(helpers["a_pack"](), keys.pack)
        for name, data in (("roots", keys.roots()), ("receipt", receipt),
                           ("pack", pack), ("changed", dict(receipt, claim="TEST_CHANGE"))):
            (root / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
        for package, kind, document, status, state, reason in (
            (args.base, "receipt", "receipt", 1, "unverifiable", "no_verifier"),
            (args.base, "pack", "pack", 1, "unverifiable", "no_verifier"),
            (args.crypto, "receipt", "receipt", 0, "trusted", None),
            (args.crypto, "pack", "pack", 0, "trusted", None),
            (args.crypto, "receipt", "changed", 1, "untrusted", "bad_signature"),
        ):
            observed = invocation((package / "bin/egrit-preflight", "verify", kind,
                                   root / f"{document}.json", "--trust-roots", root / "roots.json",
                                   "--json"), root, env)
            payload = json.loads(observed.stdout)
            assert (observed.returncode, payload["state"], payload["reason"]) == (status, state, reason), (
                package.name, kind, document, observed.returncode, observed.stderr, payload)
            print(package.name, kind, document, observed.returncode, payload["state"], payload["reason"])


if __name__ == "__main__":
    main()
