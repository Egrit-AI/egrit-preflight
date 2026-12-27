"""A scripted stand-in for the subprocess runner. Mocked results are never hardware verification."""

import io
import json

from egrit_preflight.runner import CmdResult

DIGEST = "sha256:" + "a" * 64
INFO_X86 = json.dumps({"ServerVersion": "27.0.1", "Architecture": "x86_64", "OSType": "linux",
                       "OperatingSystem": "Ubuntu 24.04"})
INFO_ARM = json.dumps({"ServerVersion": "27.0.1", "Architecture": "aarch64", "OSType": "linux",
                       "OperatingSystem": "Docker Desktop"})


class FakeRunner:
    """rules: list of (argv-prefix tuple, CmdResult-or-callable). First matching rule wins; calls are recorded."""

    def __init__(self, rules):
        self.rules, self.calls = rules, []

    def __call__(self, argv, timeout=30.0):
        self.calls.append(list(argv))
        for prefix, result in self.rules:
            if tuple(argv[:len(prefix)]) == tuple(prefix):
                res = result(argv) if callable(result) else result
                return CmdResult(list(argv), res.returncode, res.stdout, res.stderr, res.timed_out, 0.01,
                                 res.not_found)
        return CmdResult(list(argv), 1, "", "unscripted command")

    def stream(self, argv, consume, timeout=600.0):
        """The streaming runner: a rule's stdout (bytes) is handed to consume as a binary stream, like a real pipe."""
        r = self(argv, timeout)
        data = r.stdout if isinstance(r.stdout, bytes) else r.stdout.encode()
        return CmdResult(r.argv, r.returncode, "", r.stderr, r.timed_out, r.duration_s, r.not_found), \
            consume(io.BytesIO(data))


def ok(stdout="", stderr=""):
    return CmdResult([], 0, stdout, stderr)


def bad(stderr="error", code=1, stdout=""):
    return CmdResult([], code, stdout, stderr)


def docker_ok(info=INFO_X86):
    # Model Docker's exact Go-template response separately from JSON info.
    try:
        version = json.loads(info).get("ServerVersion")
    except (AttributeError, ValueError, TypeError):
        version = None
    return [(("docker", "--version"), ok("Docker version 27.0.1, build abc\n")),
            (("docker", "info", "--format", "{{.ServerVersion}}"),
             ok(version if isinstance(version, str) else "")),
            (("docker", "info"), ok(info)),
            (("docker", "buildx", "version"), ok("github.com/docker/buildx v0.15.1 abc\n"))]


def image_inspect(arch="arm64", env=None, repo_digest=None):
    return json.dumps([{"Architecture": arch, "RepoDigests": [f"x@{repo_digest}"] if repo_digest else [],
                        "Config": {"Env": env or [], "Labels": {"org.opencontainers.image.version": "1"}}}])


def inspect_rule(default=None, volumes="null", digest_line=None):
    """docker image inspect: answers the volumes query, the RepoDigests query, and anything else with `default`."""
    def answer(argv):
        if "{{json .Config.Volumes}}" in argv:
            return ok(volumes + "\n")
        if "--format" in argv:
            return ok(digest_line or f"ubuntu@{DIGEST}\n")
        return default if default is not None else bad("No such image")
    return (("docker", "image", "inspect"), answer)


# Synthetic image archives, as `docker image save` streams them. Every byte is made up here: no real image, layer or
# package database is copied, so nothing of a vendor's image is redistributed.

def _tar(entries, compress=False):
    """entries: (name, bytes) for a file, (name, None) for a directory, (name, "->target") for a symbolic link."""
    import gzip
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.mtime = 0
            if data is None:
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(info)
            elif isinstance(data, str) and data.startswith("->"):
                info.type, info.linkname = tarfile.SYMTYPE, data[2:]
                tf.addfile(info)
            else:
                info.size, info.mode = len(data), 0o644
                tf.addfile(info, io.BytesIO(data))
    raw = buf.getvalue()
    return gzip.compress(raw, mtime=0) if compress else raw


def dpkg_status(*packages):
    """A fake dpkg status database. packages: (name, version) or (name, version, status)."""
    stanzas = []
    for p in packages:
        name, version, status = (p + ("install ok installed",))[:3]
        stanzas.append(f"Package: {name}\nStatus: {status}\nArchitecture: arm64\nVersion: {version}\n"
                       "Description: synthetic test package\n continuation line: not a field\n")
    return "\n".join(stanzas).encode()


def layer(files=None, whiteouts=(), opaque=(), compress=False):
    """One layer: files {path: bytes}, whiteouts [path deleted from the layers below], opaque [directory emptied]."""
    entries = [("var/", None), ("var/lib/", None), ("var/lib/dpkg/", None)]
    for d in opaque:
        entries.append((d.rstrip("/") + "/.wh..wh..opq", b""))
    for w in whiteouts:
        head, _, base = w.rpartition("/")
        entries.append(((head + "/" if head else "") + ".wh." + base, b""))
    entries += sorted((files or {}).items())
    entries.append(("etc/hostname", b"synthetic\n"))
    return _tar(entries, compress)


def image_archive(layers, fmt="docker", arch="arm64"):
    """A `docker image save` stream. fmt "docker": manifest.json and <n>/layer.tar; "oci": an OCI layout whose index
    points to a platform index (arm64 and amd64 entries plus an attestation), as Docker's containerd store writes."""
    import hashlib

    def sha(b):
        return "sha256:" + hashlib.sha256(b).hexdigest()

    config = json.dumps({"architecture": arch, "os": "linux", "rootfs": {"type": "layers"}}).encode()
    if fmt == "docker":
        entries = [("config.json", config)]
        names = []
        for i, data in enumerate(layers):
            entries.append((f"{i}/layer.tar", data))
            names.append(f"{i}/layer.tar")
        entries.append(("manifest.json", json.dumps([{"Config": "config.json", "RepoTags": [],
                                                      "Layers": names}]).encode()))
        return _tar(entries)
    blobs = {sha(config): config}
    for data in layers:
        blobs[sha(data)] = data
    manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                           "config": {"digest": sha(config)},
                           "layers": [{"digest": sha(d), "size": len(d)} for d in layers]}).encode()
    other = json.dumps({"schemaVersion": 2, "layers": [{"digest": "sha256:" + "e" * 64}]}).encode()
    blobs[sha(manifest)], blobs[sha(other)] = manifest, other
    other_arch = "amd64" if arch == "arm64" else "arm64"
    platform_index = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
                                 "manifests": [
                                     {"digest": sha(other), "platform": {"os": "linux", "architecture": other_arch}},
                                     {"digest": sha(manifest), "platform": {"os": "linux", "architecture": arch}},
                                     {"digest": "sha256:" + "f" * 64,
                                      "platform": {"os": "unknown", "architecture": "unknown"},
                                      "annotations": {"vnd.docker.reference.type": "attestation-manifest"}}]}).encode()
    blobs[sha(platform_index)] = platform_index
    index = json.dumps({"schemaVersion": 2, "manifests": [
        {"mediaType": "application/vnd.oci.image.index.v1+json", "digest": sha(platform_index)}]}).encode()
    entries = [("blobs/", None), ("blobs/sha256/", None)]
    entries += [("blobs/sha256/" + d.split(":")[1], b) for d, b in sorted(blobs.items())]
    entries += [("index.json", index), ("oci-layout", b'{"imageLayoutVersion": "1.0.0"}')]
    return _tar(entries)


def save_rule(archive):
    """docker image save answers with this archive (bytes)."""
    return (("docker", "image", "save"), CmdResult([], 0, archive, ""))


def local_linux_image_inspect(arch="arm64", env=None):
    data = json.loads(image_inspect(arch, env))
    data[0]["Os"] = "linux"
    return json.dumps(data)
