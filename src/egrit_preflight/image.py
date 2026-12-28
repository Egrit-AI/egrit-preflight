"""image: inspect an image reference without pulling or running it, and compare it with an optional target record."""

import hashlib
import json
import re

from . import host as hostmod
from . import outcomes as o
from . import pack as packmod
from . import safe
from .packages import read_image_packages
from .runner import bound_docker_request, local_config_in_text, run as default_run

REF_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._\-/:]{0,254}(@sha256:[0-9a-f]{64})?")
DIGEST_RE = re.compile(r"@(sha256:[0-9a-f]{64})\Z")
# Only these image environment variables are read; the rest may hold secrets and is never copied into a report.
ENV_KEYS = ("CUDA_VERSION", "NV_CUDA_LIB_VERSION", "CUDNN_VERSION", "NV_CUDNN_VERSION", "TENSORRT_VERSION",
            "NV_TENSORRT_VERSION", "L4T_VERSION", "JETPACK_VERSION", "NVIDIA_VISIBLE_DEVICES",
            "NVIDIA_DRIVER_CAPABILITIES")
# Labels are copied only when their key is a vendor version hint or one of a few provenance keys; values are clipped.
# Free-text labels such as description, source or url are never copied: they can hold internal URLs or tokens.
LABEL_HINTS = ("l4t", "jetpack", "cuda", "tensorrt")
OCI_LABELS = ("org.opencontainers.image.version", "org.opencontainers.image.revision",
              "org.opencontainers.image.created", "org.opencontainers.image.base.name",
              "org.opencontainers.image.base.digest")
ENV_VALUE_RE = re.compile(r"[A-Za-z0-9._+:,~-]{0,64}")
UNSET = ("", "not established", "unknown", None)
SHA_RE = re.compile(r"sha256:[0-9a-f]{64}")
ATTESTATION_TYPE = "attestation-manifest"
PREDICATE_KEY = "in-toto.io/predicate-type"
MAX_ATTESTATION_FETCHES = 4
# A registry or an image controls these names; anything else than a short lowercase token reads as not established.
PLATFORM_WORD_RE = re.compile(r"[a-z0-9_]{1,32}")
LABEL_KEY_RE = re.compile(r"[A-Za-z0-9._/-]{1,100}")
MAX_LABELS = 32
TAG_ARTIFACT_SUFFIXES = ("sbom", "att", "sig", "vex")  # REPO:sha256-<hex>.<suffix>, the sigstore tag convention


def valid_reference(ref):
    return isinstance(ref, str) and bool(REF_RE.fullmatch(ref))


def version_tuple(text):
    """Up to six numeric components of at most nine digits (a longer run is not a version)."""
    m = re.match(r"\D*(\d{1,9}(?:\.\d{1,9}){0,5})(?!\d)", str(text or "")[:200])
    return tuple(int(p) for p in m.group(1).split(".")) if m else ()


# A module id names the Jetson module a target record is for, such as jetson-orin-nano-8gb-devkit: lowercase words of
# letters and digits joined by hyphens, at most 64 characters. Anything else is dropped to null, never guessed from the
# record's free-text name, so a consumer comparing modules sees "not stated" rather than a wrong module.
MODULE_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def module_id(value):
    """The record's module id, or None when it is absent or not a well-formed id."""
    return value if isinstance(value, str) and len(value) <= 64 and MODULE_ID_RE.fullmatch(value) else None


def load_target(path):
    """Read a target record. Returns (record, error)."""
    rec, err, _ = load_target_input(path)
    return rec, err


def load_target_input(path, record_id=None, pack_sha256=None, now=None):
    """Read a target record, or one record of a target-record pack. Returns (record, error, outcome).

    `outcome` says how an error is reported: FAIL for an unreadable record or a refused pack, UNKNOWN for a pack that is
    past its expiry or not yet valid, whose facts are not current rather than wrong."""
    detail = load_target_detail(path, record_id, pack_sha256, now)
    return detail["record"], detail["error"], detail["outcome"]


def load_target_detail(path, record_id=None, pack_sha256=None, now=None):
    """As load_target_input, from one read of the file, also returning what that read was.

    `file_sha256` is "sha256:<hex>" of the bytes that were checked (None if the file could not be read); `pack` is None
    for a single record, else the selected entry's identity: pack_id, record_id, issued_at, expires_at, the pack's own
    declared content_sha256, and archive_sha256, the same raw-file digest as `file_sha256`. The two digests are kept
    apart: one is what the pack says of itself, the other is the file that was read."""
    out = {"record": None, "error": None, "outcome": None, "file_sha256": None, "pack": None}
    try:
        data = safe.read_small_file(path)
    except OSError as e:
        out.update(error=f"cannot read target record {safe.clean(path)}: {safe.clean(e)}", outcome=o.FAIL)
        return out
    out["file_sha256"] = "sha256:" + hashlib.sha256(data).hexdigest()
    try:
        rec = safe.loads(data.decode("utf-8"))
    except ValueError as e:
        out.update(error=f"cannot read target record {safe.clean(path)}: {safe.clean(e)}", outcome=o.FAIL)
        return out
    if rec is None:
        out.update(error="target record is not valid JSON", outcome=o.FAIL)
        return out
    if not isinstance(rec, dict):
        out.update(error="target record must be a JSON object", outcome=o.FAIL)
        return out
    if rec.get("format") in ("egrit-preflight.target-list/1", "egrit-preflight.target-nearest/1"):
        out.update(error="this is target --list or --nearest output, not a target record; export one bundled record "
                         "with target --jetpack VERSION", outcome=o.FAIL)
        return out
    if not packmod.is_pack(rec):
        if record_id is not None or pack_sha256 is not None:
            out.update(error="--target-id and --target-pack-sha256 apply to a target-record pack; this is one record",
                       outcome=o.FAIL)
            return out
        out["record"] = rec
        return out
    try:
        packmod.check_pack(rec, data, now=now, expected_sha256=pack_sha256)
        record, origin = packmod.select(rec, record_id)
    except packmod.PackRefused as refused:
        stale = refused.reason in ("expired", "not_yet_valid")
        out.update(error=f"target-record pack refused: {refused}", outcome=o.UNKNOWN if stale else o.FAIL)
        return out
    out["record"] = record
    out["pack"] = dict(origin, archive_sha256=out["file_sha256"])
    return out


def _get(rec, *keys):
    for k in keys:
        rec = rec.get(k) if isinstance(rec, dict) else None
    return None if rec in UNSET else rec


def l4t_from_reference(ref):
    """An L4T release such as r36.4.0 in the tag of an l4t image. Declared by the tag, not observed."""
    name, _, tag = ref.split("@")[0].rpartition(":")
    if "l4t" not in name.lower():
        return ()
    m = re.search(r"r(\d+)\.(\d+)(?:\.(\d+))?", tag)
    return tuple(int(g) for g in m.groups() if g is not None) if m else ()


def inspect_image(ref, target_path=None, require_digest=False, runner=default_run, target_id=None, pack_sha256=None,
                  now=None, *, local_only=False):
    checks = []
    result = {"reference": ref, "digest": None, "architecture": None, "platforms": None,
              "declared_dependencies": {}, "target": None}

    if not valid_reference(ref):
        checks.append(o.check("reference.valid", o.FAIL, "Not a valid image reference.",
                              detail=repr(ref)[:120], remediation="Use name[:tag][@sha256:<64 hex digits>]."))
        return {**result, "checks": checks}
    checks.append(o.check("reference.valid", o.PASS, "Image reference is well formed.", evidence=o.OBSERVED))

    m = DIGEST_RE.search(ref)
    result["digest"] = m.group(1) if m else None
    if m:
        checks.append(o.check("reference.pinned", o.PASS, "Reference is pinned by digest.", evidence=o.OBSERVED))
    else:
        checks.append(o.check(
            "reference.pinned", o.FAIL if require_digest else o.UNKNOWN,
            "Reference is a mutable tag, so the result is not reproducible.",
            remediation=("Use an approved pinned reference, name:tag@sha256:<digest>." if local_only else
                         "Resolve a digest: docker buildx imagetools inspect " + ref +
                         " ; then use name:tag@sha256:<digest>. Keeping the tag lets an L4T release stated in it be "
                         "compared with a target record.")))

    target, terr = (None, None)
    if target_path:
        detail = load_target_detail(target_path, target_id, pack_sha256, now)
        target, terr, toutcome = detail["record"], detail["error"], detail["outcome"]
        result["target_input_sha256"] = detail["file_sha256"]
        if terr:
            summary = ("Target record not current: its pack is outside its validity dates." if toutcome == o.UNKNOWN
                       else "Target record unusable.")
            checks.append(o.check("target.record", toutcome, summary, detail=terr))
    result["target"] = None if not target else {
        "name": safe.as_str(target.get("name")), "status": safe.as_str(target.get("status"), 40),
        "jetpack": safe.as_str(_get(target, "software", "jetpack"), 40),
        "jetson_linux": safe.as_str(_get(target, "software", "jetson_linux"), 40),
        "module_id": module_id(target.get("module_id"))}
    if target and detail["pack"]:
        result["target"]["pack"] = detail["pack"]

    index = _inspect_manifest(ref, result, checks, runner, local_only=local_only)
    if not local_only and index is None and result.get("source") == "local image":
        index = _fetch_index(ref, runner)
    _provenance(ref, index, result, checks, runner, local_only=local_only)
    if local_only:
        # A lazy image store could fetch content on 'docker image save'; inspect metadata only.
        packages = {k: {"value": None, "reason": "the image package database was not read in local-only mode"}
                    for k in ("cuda", "tensorrt")}
    elif result.get("source") == "local image":
        packages = read_image_packages(ref, runner, result.get("architecture"))
    else:
        why = ("the image is not present locally, and this tool never downloads layers; 'docker pull --platform "
               f"linux/arm64 {ref}' and run again to read it")
        packages = {k: {"value": None, "reason": "the image's package database was not read: " + why}
                    for k in ("cuda", "tensorrt")}
    _compare_target(ref, target, bool(target_path) and not terr, result, checks, packages, supplied=bool(target_path),
                    local_only=local_only)
    if hostmod.jetson_release_readable():
        # A Jetson's release file is readable here, so do not send the user to "a physical device" (#135).
        checks.append(o.check(
            "jetson.gpu", o.REQUIRES_HARDWARE,
            "Whether this image's CUDA/TensorRT user space works on this Jetson's GPU is not checked by image: it "
            "reads a manifest and runs nothing.",
            detail="An inspected manifest or an ARM64 smoke test is not Jetson, CUDA or TensorRT compatibility.",
            available_when=o.WHEN_GPU_PROBE))
    else:
        checks.append(o.check(
            "jetson.gpu", o.REQUIRES_HARDWARE,
            "Whether this image's CUDA/TensorRT user space works on a Jetson GPU needs a physical device.",
            detail="An inspected manifest or an ARM64 smoke test is not Jetson, CUDA or TensorRT compatibility."))
    result["checks"] = checks
    return result


def _inspect_manifest(ref, result, checks, runner, *, local_only=False):
    r, data = None, None
    saw_other_platform = False
    saw_multiple = False
    saw_private_config = False
    # A local index can return its daemon-native child first. Only a confirmed ARM64
    # child can supply the metadata in a local-only report about that platform.
    for extra in ([], ["--platform", "linux/arm64"]):
        requested = ("docker", "image", "inspect", *extra, ref)
        r = runner(list(requested), 30)
        data = None
        if _local_inspect_receipt(r, requested, local_only=local_only):
            docs = safe.loads(r.stdout)
            if local_only and isinstance(docs, list) and len(docs) > 1:
                saw_multiple = True
                continue
            data = docs[0] if isinstance(docs, list) and docs and isinstance(docs[0], dict) else None
        if local_only and data:
            cfg = data.get("Config")
            declared = _declared(cfg)
            raw_labels = cfg.get("Labels") if isinstance(cfg, dict) else None
            raw_labels = raw_labels if isinstance(raw_labels, dict) else {}
            # Inspect the selected original label text too, before its bounded display projection.
            if local_config_in_text(r, data.get("Architecture"), data.get("Os"),
                                    *declared["env"].values(), *declared["labels"],
                                    *(raw_labels[key] for key in declared["labels"])):
                saw_private_config = True
                data = None
                break
        arch = data.get("Architecture") if data else None
        if isinstance(arch, str) and arch:
            if not local_only or (arch in ARM64_NAMES and data.get("Os") == "linux"):
                break
            saw_other_platform = True
        data = None
    if data:
        arch = data["Architecture"]
        result["architecture"] = arch.replace("aarch64", "arm64") if PLATFORM_WORD_RE.fullmatch(arch) else None
        if not result["digest"]:
            rd = [d.split("@")[1] for d in _list(data.get("RepoDigests")) if isinstance(d, str) and "@" in d]
            result["digest"] = rd[0] if rd and SHA_RE.fullmatch(rd[0]) else None
        result["declared_dependencies"] = _declared(data.get("Config"))
        result["source"] = "local image"
        detail = None
        descriptor = data.get("Descriptor")
        if local_only and isinstance(descriptor, dict):
            child = descriptor.get("digest")
            media = descriptor.get("mediaType")
            if isinstance(child, str) and SHA_RE.fullmatch(child) and media in (
                "application/vnd.oci.image.manifest.v1+json",
                "application/vnd.docker.distribution.manifest.v2+json",
            ):
                detail = {"platform": "linux/arm64", "manifest_digest": child}
        checks.append(o.check("image.manifest", o.PASS, "Image found locally and inspected.",
                              evidence=o.OBSERVED, detail=detail, command=_brief(r)))
        _arch_check(result, checks)
        return None
    if local_only:
        if saw_private_config:
            summary = "Local inspection returned unusable private transport metadata."
        elif saw_multiple:
            summary = "Multiple local inspection results were returned for one reference; the linux/arm64 image could not be established."
        elif saw_other_platform:
            summary = "Another platform was found locally, but the linux/arm64 image could not be established."
        else:
            summary = "Image could not be inspected in the local Docker image store."
        checks.append(o.check(
            "image.manifest", o.UNKNOWN, summary,
            remediation="Load the approved linux/arm64 image into the local Docker image store and run again.",
            command=_brief(r) if saw_private_config else None))
        checks.append(o.check("image.architecture", o.UNKNOWN, "Architecture not established."))
        return None
    requested = ("docker", "buildx", "imagetools", "inspect", "--raw", ref)
    r2 = runner(list(requested), 60)
    bound = _bound_inspect_receipt(r2, requested)
    if bound and r2.not_found:
        # No Docker CLI: nothing was inspected, and advice to pull would be advice nobody here can follow (#135).
        checks.append(o.check("image.manifest", o.UNKNOWN, "Nothing was inspected: the Docker CLI is missing.",
                              available_when=o.WHEN_DOCKER_CLI))
        checks.append(o.check("image.architecture", o.UNKNOWN, "Architecture not established: nothing was "
                              "inspected.", available_when=o.WHEN_DOCKER_CLI))
        return None
    if not bound or not _complete_receipt(r2):
        remote_detail = r2.stderr if bound else ""
        checks.append(o.check(
            "image.manifest", o.UNKNOWN, "Image could not be inspected locally or in its registry.",
            detail=(remote_detail.strip()[-300:] if isinstance(remote_detail, str) else "") or "no output",
            remediation="Check the reference, your network and registry login; or 'docker pull --platform linux/arm64 "
                        + ref + "' and run again.", command=_brief(r2) if bound else None))
        checks.append(o.check("image.architecture", o.UNKNOWN, "Architecture not established."))
        return None
    raw = r2.stdout
    doc = _registry_loads(raw)
    if not isinstance(doc, dict):
        checks.append(o.check("image.manifest", o.UNKNOWN,
                              "Registry response was not an unambiguous JSON object.", command=_brief(r2)))
        checks.append(o.check("image.architecture", o.UNKNOWN, "Architecture not established."))
        return None
    result["source"] = "registry manifest"
    if not result["digest"]:
        result["digest"] = "sha256:" + hashlib.sha256(raw.encode()).hexdigest()
        result["digest_note"] = "digest of the manifest document as served for this reference"
    manifests = doc.get("manifests") if isinstance(doc, dict) else None
    if manifests and isinstance(manifests, list):
        plats = []
        for mf in manifests:
            p = mf.get("platform") if isinstance(mf, dict) else None
            if not isinstance(p, dict) or not all(isinstance(p.get(k), str) for k in ("os", "architecture")):
                continue
            if (PLATFORM_WORD_RE.fullmatch(p["os"]) and PLATFORM_WORD_RE.fullmatch(p["architecture"])
                    and p["os"] != "unknown"):
                variant = p.get("variant") if isinstance(p.get("variant"), str) else ""
                variant = variant if PLATFORM_WORD_RE.fullmatch(variant) else ""
                plats.append("/".join(x for x in (p["os"], p["architecture"], variant) if x))
        result["platforms"] = sorted(set(plats))
        checks.append(o.check("image.manifest", o.PASS, "Registry manifest list inspected (nothing pulled).",
                              evidence=o.OBSERVED, command=_brief(r2)))
        if "linux/arm64" in plats or any(p.startswith("linux/arm64/") for p in plats):
            result["architecture"] = "arm64"
        elif plats:
            result["architecture"] = "no-arm64-variant"
        _arch_check(result, checks)
    else:
        # NVIDIA's L4T images are single-platform: the manifest names no architecture, its config does.
        cfg, cmd = _registry_config(ref, runner)
        if cfg:
            checks.append(o.check("image.manifest", o.PASS,
                                  "Single-platform manifest and its image config inspected (nothing pulled).",
                                  evidence=o.OBSERVED, command=cmd))
            result["architecture"] = cfg["architecture"].replace("aarch64", "arm64")
            result["declared_dependencies"] = _declared(cfg.get("config"))
            _arch_check(result, checks)
        else:
            checks.append(o.check("image.manifest", o.PASS, "Single-platform manifest inspected (nothing pulled).",
                                  evidence=o.OBSERVED, command=_brief(r2)))
            checks.append(o.check("image.architecture", o.UNKNOWN,
                                  "Single-platform manifest does not state its architecture here, and its image "
                                  "config could not be read.",
                                  remediation="Pull it with --platform linux/arm64 and inspect it locally.",
                                  command=cmd))
    return doc if isinstance(doc, dict) else None


def _declared(cfg):
    """Version-bearing env entries and labels from an image config's Config section (local or OCI shape)."""
    cfg = cfg if isinstance(cfg, dict) else {}
    env = dict(e.split("=", 1) for e in _list(cfg.get("Env")) if isinstance(e, str) and "=" in e)
    deps = {k: env[k] for k in ENV_KEYS if k in env and ENV_VALUE_RE.fullmatch(env[k])}
    raw_labels = cfg.get("Labels") if isinstance(cfg.get("Labels"), dict) else {}
    labels = {k: safe.as_str(v, 100) for k, v in raw_labels.items()
              if isinstance(k, str) and isinstance(v, str) and LABEL_KEY_RE.fullmatch(k)
              and (k in OCI_LABELS or any(h in k.lower() for h in LABEL_HINTS))}
    return {"env": deps, "labels": dict(sorted(labels.items())[:MAX_LABELS])}


def _registry_config(ref, runner):
    """The image config a registry manifest points to: a small JSON document, not a layer. Nothing is pulled.

    `docker buildx imagetools inspect --format '{{json .Image}}'` prints the OCI config (architecture, os,
    config.Env, config.Labels). When it prints a map keyed by platform instead, the linux/arm64 entry is taken, or
    the only entry. Returns (config, command), with config None when nothing usable came back.
    """
    requested = ("docker", "buildx", "imagetools", "inspect", "--format", "{{json .Image}}", ref)
    r = runner(list(requested), 60)
    if not _bound_inspect_receipt(r, requested):
        return None, None
    doc = _registry_loads(r.stdout) if _complete_receipt(r) else None
    if isinstance(doc, dict) and not isinstance(doc.get("architecture"), str):
        entries = {k: v for k, v in doc.items() if isinstance(k, str) and isinstance(v, dict)}
        arm = [v for k, v in entries.items() if k == "linux/arm64" or k.startswith("linux/arm64/")]
        doc = arm[0] if arm else (next(iter(entries.values())) if len(entries) == 1 else None)
    if isinstance(doc, dict) and isinstance(doc.get("architecture"), str) and PLATFORM_WORD_RE.fullmatch(doc["architecture"]):
        return doc, _brief(r)
    return None, _brief(r)


def repo_name(ref):
    """The repository part of a reference: no digest, no tag (a registry port is not a tag)."""
    name = ref.split("@")[0]
    head, _, last = name.rpartition("/")
    return (head + "/" if head else "") + last.split(":")[0]


def classify_predicate(predicate_type):
    t = (predicate_type or "").lower()
    if "spdx" in t or "cyclonedx" in t:
        return "sbom"
    if "slsa.dev/provenance" in t:
        return "provenance"
    return "other"


def _fetch_index(ref, runner):
    """Best-effort registry manifest list for a locally present image. Metadata only; no layers."""
    requested = ("docker", "buildx", "imagetools", "inspect", "--raw", ref)
    r = runner(list(requested), 60)
    if not _bound_inspect_receipt(r, requested) or not _complete_receipt(r):
        return None
    doc = _registry_loads(r.stdout)
    return doc if isinstance(doc, dict) else None


def _provenance(ref, index, result, checks, runner, *, local_only=False):
    """SBOM and build-provenance attestations that the registry lists for the linux/arm64 image.

    Presence is a declaration by the publisher. Nothing here reads an attestation's contents or verifies a signature.
    """
    prov = {"signature_verified": False, "attestations": [], "arm64_manifest_digests": [], "errors": []}
    result["provenance"] = prov

    def unknown(why, remediation=None):
        for cid, what in (("image.sbom", "SBOM attestation"), ("image.provenance", "Build provenance attestation")):
            checks.append(o.check(cid, o.UNKNOWN, f"{what} not established: {why}", remediation=remediation))

    if local_only:
        prov["status"] = "no-manifest-list"
        return unknown("registry metadata was not queried in local-only mode.")

    manifests = index.get("manifests") if isinstance(index, dict) else None
    if not isinstance(manifests, list) or not manifests:
        prov["status"] = "no-manifest-list"
        if _tag_artifacts(ref, result, prov, checks, runner):
            return None
        return unknown("no registry manifest list was available for this reference.")
    arm64 = set()
    for mf in manifests:
        p = (mf.get("platform") if isinstance(mf, dict) else None) or {}
        if isinstance(p, dict) and p.get("os") == "linux" and p.get("architecture") == "arm64" and _is_digest(mf.get("digest")):
            arm64.add(mf["digest"])
    prov["arm64_manifest_digests"] = sorted(arm64)
    if not arm64:
        prov["status"] = "no-arm64-manifest"
        return unknown("the manifest list has no linux/arm64 image.")
    entries = []
    for mf in manifests:
        a = (mf.get("annotations") if isinstance(mf, dict) else None) or {}
        subject = a.get("vnd.docker.reference.digest") if isinstance(a, dict) else None
        if (isinstance(subject, str) and subject in arm64 and a.get("vnd.docker.reference.type") == ATTESTATION_TYPE
                and _is_digest(mf.get("digest"))):
            entries.append((mf["digest"], subject))
    if not entries:
        prov["status"] = "none-published"
        if _tag_artifacts(ref, result, prov, checks, runner):
            return None
        return unknown("the registry lists no attestation for the linux/arm64 image.",
                       "Ask the publisher for an SBOM and provenance, or generate your own at build time.")
    repo = repo_name(ref)
    kinds = {}
    for att_digest, subject in entries[:MAX_ATTESTATION_FETCHES]:
        requested = ("docker", "buildx", "imagetools", "inspect", "--raw", f"{repo}@{att_digest}")
        r = runner(list(requested), 60)
        doc = _registry_loads(r.stdout) if _bound_inspect_receipt(r, requested) and _complete_receipt(r) else None
        layers = doc.get("layers") if isinstance(doc, dict) else None
        if not isinstance(layers, list):
            prov["errors"].append(f"attestation manifest {att_digest} could not be read")
            continue
        types = sorted({a.get(PREDICATE_KEY) for a in
                        ((l.get("annotations") if isinstance(l, dict) else None) for l in layers)
                        if isinstance(a, dict) and isinstance(a.get(PREDICATE_KEY), str)})
        prov["attestations"].append({"attestation_manifest_digest": att_digest, "subject_digest": subject,
                                     "predicate_types": types})
        for t in types:
            kinds.setdefault(classify_predicate(t), []).append(t)
    if len(entries) > MAX_ATTESTATION_FETCHES:
        prov["errors"].append(f"only the first {MAX_ATTESTATION_FETCHES} of {len(entries)} attestations were read")
    prov["status"] = "listed" if prov["attestations"] else "unreadable"
    note = "Its contents and any signature were not verified; a digest fixes content, not who published it."
    for cid, kind, what in (("image.sbom", "sbom", "SBOM"), ("image.provenance", "provenance", "Build provenance")):
        if kinds.get(kind):
            checks.append(o.check(cid, o.PASS, f"{what} attestation ({', '.join(sorted(set(kinds[kind])))}) is "
                                  f"listed for the linux/arm64 image. {note}", evidence=o.DECLARED,
                                  detail={"attestations": prov["attestations"]}))
        elif prov["attestations"]:
            checks.append(o.check(cid, o.UNKNOWN, f"{what} attestation not found among the listed attestations.",
                                  detail={"predicate_types": sorted({t for a in prov["attestations"]
                                                                     for t in a["predicate_types"]})}))
        else:
            checks.append(o.check(cid, o.UNKNOWN, f"{what} attestation listed but unreadable.",
                                  detail="; ".join(prov["errors"])))


def _tag_artifacts(ref, result, prov, checks, runner):
    """SBOM, attestation, signature and VEX artefacts published as digest-named tags, the sigstore convention.

    NVIDIA's l4t images list `REPO:sha256-<hex>.sbom`, `.sig` and `.vex` tags for each digest instead of BuildKit
    attestation manifests. Only each tag's manifest is read, never its contents; nothing is pulled and nothing is
    verified. Writes the two checks and returns True when at least one such tag exists, else changes nothing.
    """
    digest = result.get("digest")
    if not result.get("source") or not _is_digest(digest):
        return False  # the image itself was not found: a tag naming its digest proves nothing, and costs four timeouts
    repo = repo_name(ref)
    found = {}
    for suffix in TAG_ARTIFACT_SUFFIXES:
        tag = f"{repo}:{digest.replace(':', '-')}.{suffix}"
        requested = ("docker", "buildx", "imagetools", "inspect", "--raw", tag)
        r = runner(list(requested), 60)
        if (_bound_inspect_receipt(r, requested) and _complete_receipt(r)
                and isinstance(_registry_loads(r.stdout), dict)):
            found[suffix] = tag
    if not found:
        return False
    prov["tag_artifacts"] = found
    for suffix in ("sbom", "att"):
        if suffix in found:
            prov["attestations"].append({"tag": found[suffix], "subject_digest": digest, "predicate_types": [],
                                         "style": "digest-named tag"})
    prov["status"] = "listed" if prov["attestations"] else "none-published"
    note = "Its contents and any signature were not verified; a digest fixes content, not who published it."
    listed = {"tags": sorted(found.values()), "signature_tag": found.get("sig")}
    if "sbom" in found:
        checks.append(o.check("image.sbom", o.PASS,
                              f"SBOM is listed by the publisher as a digest-named tag for this image. {note}",
                              evidence=o.DECLARED, detail=listed))
    else:
        checks.append(o.check("image.sbom", o.UNKNOWN, "SBOM attestation not established: the publisher lists "
                              "digest-named tags for this image, none of them an SBOM.", detail=listed))
    if "att" in found:
        checks.append(o.check("image.provenance", o.UNKNOWN, "Build provenance attestation not established: an "
                              "attestation bundle (.att) is listed for this image and its predicate type was not read.",
                              detail=listed))
    else:
        checks.append(o.check("image.provenance", o.UNKNOWN, "Build provenance attestation not established: the "
                              "publisher lists digest-named tags for this image, none of them an attestation bundle.",
                              detail=listed))
    return True


def _arch_check(result, checks):
    a = result["architecture"]
    if a == "arm64":
        checks.append(o.check("image.architecture", o.PASS, "Image provides linux/arm64.", evidence=o.OBSERVED,
                              detail={"platforms": result["platforms"]} if result["platforms"] else None))
    elif a:
        checks.append(o.check(
            "image.architecture", o.FAIL, f"Architecture mismatch: image is {a}, target is arm64.",
            evidence=o.OBSERVED, detail={"platforms": result["platforms"]} if result["platforms"] else None,
            remediation="Use or build an image that provides linux/arm64 (docker buildx build --platform linux/arm64)."))
    else:
        checks.append(o.check("image.architecture", o.UNKNOWN, "Architecture not established."))


ARM64_NAMES = ("aarch64", "arm64")
# check id -> (label, image environment variables that declare it, target record key)
RUNTIMES = {"runtime.cuda": ("CUDA", ("CUDA_VERSION", "NV_CUDA_LIB_VERSION"), "cuda"),
            "runtime.tensorrt": ("TensorRT", ("TENSORRT_VERSION", "NV_TENSORRT_VERSION"), "tensorrt")}


def _target_architecture(target, checks):
    """Compare the architecture a target record declares with linux/arm64. No check when the record states none."""
    declared = _get(target, "architecture")
    if declared is None:
        return
    shown = safe.as_str(declared, 40) or "a value that is not text"
    if isinstance(declared, str) and declared.strip().lower() in ARM64_NAMES:
        checks.append(o.check("target.architecture", o.PASS,
                              f"Target declares {shown}, which this report covers (linux/arm64). Declared, not observed "
                              "on a device.", evidence=o.DECLARED))
    else:
        checks.append(o.check(
            "target.architecture", o.FAIL,
            f"Target declares architecture {shown}. This report is about linux/arm64 only and says nothing about it.",
            evidence=o.DECLARED,
            remediation="Use this tool only for linux/arm64 (aarch64) targets; its results do not carry over."))


def _runtime_sources(deps_env, keys, observed, read):
    """Where the image's version of one runtime comes from: (version tuple or (), detail, conflict).

    `declared` is an environment variable the image sets; `observed_in_image` is the installed package in the image's
    package database. When both exist they must agree at major.minor; a disagreement is shown, never resolved.
    """
    key = next((k for k in keys if k in deps_env and version_tuple(deps_env[k])), None)
    declared = {"variable": key, "value": deps_env[key]} if key else None
    seen = None
    if observed.get("value"):
        seen = {"value": observed["value"], "packages": observed.get("packages", []),
                "database": observed.get("database", [])}
    detail = {"image_source": "both" if declared and seen else "declared" if declared
              else "observed_in_image" if seen else "unknown",
              "declared": declared, "observed_in_image": seen}
    missing = {}
    if not declared and read:
        missing["declared"] = "the image environment sets none of " + ", ".join(keys)
    if not seen:
        missing["observed_in_image"] = observed.get("reason") or "not established"
        reason_code = observed.get("reason_code")
        # Ordinary absence already has a human diagnostic and is not an inspection failure.
        if reason_code and reason_code not in {"database_absent", "package_absent"}:
            detail["not_established_codes"] = {"observed_in_image": reason_code}
        if observed.get("packages"):
            detail["packages_found"] = observed["packages"]
    if missing:
        detail["not_established"] = missing
    conflict = False
    if declared and seen:
        detail["agree"] = version_tuple(declared["value"])[:2] == version_tuple(seen["value"])[:2]
        conflict = not detail["agree"]
    have = version_tuple(seen["value"]) if seen else version_tuple(declared["value"]) if declared else ()
    return have, detail, conflict


def _source_words(label, have, detail):
    """How the image's version reads in a summary, naming its source."""
    v = ".".join(map(str, have))
    seen = detail["observed_in_image"]
    if not seen:
        return f"image declares {label} {v}"
    pkg = ", ".join(f"{p['name']} {p['version']}" for p in seen["packages"]) or "a recognised package"
    if detail["declared"]:
        return (f"image declares {label} {detail['declared']['value']} ({detail['declared']['variable']}) and its "
                f"package database has {label} {v} ({pkg})")
    return f"image has {label} {v} in its package database ({pkg})"


def _compare_target(ref, target, target_ok, result, checks, packages=None, supplied=None, *, local_only=False):
    packages = packages or {}
    deps_env = result["declared_dependencies"].get("env", {}) if result["declared_dependencies"] else {}
    grade = o.DECLARED  # target records and image tags are declarations until read from a device
    if not target_ok:
        if target is None and not result["target"] and not supplied:
            why = "No target record supplied (--target)."
            fix = ("Export the record for your JetPack release, for example: "
                   "egrit-preflight target --jetpack 6.2 > jetson-target.json\n"
                   "Then run image again with --target jetson-target.json. Choose the release your device uses.")
        else:
            why, fix = "Target record unusable.", "Fix the target record (see target.record) and run again."
        for cid, what in (("target.jetpack", "JetPack version"), ("target.l4t", "L4T agreement"),
                          ("runtime.cuda", "CUDA version"), ("runtime.tensorrt", "TensorRT version")):
            detail = None
            if cid in RUNTIMES and result["declared_dependencies"]:
                keys, tkey = RUNTIMES[cid][1], RUNTIMES[cid][2]
                _, detail, conflict = _runtime_sources(deps_env, keys, packages.get(tkey, {}), True)
            checks.append(o.check(cid, o.UNKNOWN, f"{what} not compared. {why}", detail=detail, remediation=fix))
        return

    _target_architecture(target, checks)
    jp = _get(target, "software", "jetpack")
    jl = _get(target, "software", "jetson_linux")
    if jp is None:
        checks.append(o.check("target.jetpack", o.UNKNOWN, "Target record does not state a JetPack version.",
                              remediation="Add software.jetpack to the target record."))
    else:
        checks.append(o.check("target.jetpack", o.PASS, f"Target JetPack {jp} (as declared in the record).",
                              evidence=grade))

    tag_l4t = l4t_from_reference(ref)
    env_l4t = version_tuple(deps_env.get("L4T_VERSION"))
    img_l4t = tag_l4t or env_l4t
    tgt_l4t = version_tuple(jl)
    if tag_l4t and env_l4t and tag_l4t != env_l4t:
        checks.append(o.check("target.l4t", o.UNKNOWN,
                              "Image tag and L4T_VERSION declare different L4T releases; no agreement established.",
                              evidence=grade,
                              remediation="Resolve the conflicting image declarations before comparing the target."))
    elif not tgt_l4t:
        checks.append(o.check("target.l4t", o.UNKNOWN, "Target record does not state a Jetson Linux (L4T) version.",
                              remediation="Add software.jetson_linux to the target record."))
    elif not img_l4t:
        nr = _not_read(result, ref, "L4T release (the tag states none and)", local_only=local_only)
        if nr:
            checks.append(o.check("target.l4t", o.UNKNOWN, nr[0], remediation=nr[1]))
        else:
            checks.append(o.check("target.l4t", o.UNKNOWN, "Image does not declare an L4T release.",
                                  remediation="Use an image whose tag states its L4T release (rNN.N.N) or whose "
                                              "environment sets L4T_VERSION."))
    elif img_l4t[0] != tgt_l4t[0]:
        checks.append(o.check("target.l4t", o.FAIL,
                              f"L4T major mismatch: image r{'.'.join(map(str, img_l4t))}, target {jl}.",
                              evidence=grade))
    elif img_l4t[:2] != tgt_l4t[:2]:
        checks.append(o.check("target.l4t", o.UNKNOWN,
                              f"L4T minor differs: image r{'.'.join(map(str, img_l4t))}, target {jl}. "
                              "Compatibility rules are not assessed here.", evidence=grade))
    else:
        checks.append(o.check("target.l4t", o.PASS,
                              f"Declared L4T release agrees at major.minor (image r{'.'.join(map(str, img_l4t))}, "
                              f"target {jl}). Declared, not observed on a device.", evidence=grade))

    for cid, (label, keys, tkey) in RUNTIMES.items():
        want = version_tuple(_get(target, "runtimes", tkey))
        read = bool(result["declared_dependencies"])
        have, detail, conflict = _runtime_sources(deps_env, keys, packages.get(tkey, {}), read)
        if conflict:
            checks.append(o.check(
                cid, o.UNKNOWN, f"The image declares {label} {detail['declared']['value']} "
                f"({detail['declared']['variable']}) but its package database has {label} "
                f"{detail['observed_in_image']['value']}; the disagreement is not resolved.", evidence=grade,
                detail=detail, remediation="Make the image's environment variable match the installed package, "
                                           "or remove it, and run again."))
        elif not have:
            nr = _not_read(result, ref, f"{label} version", local_only=local_only)
            if nr:
                checks.append(o.check(cid, o.UNKNOWN, nr[0], remediation=nr[1]))
            else:
                checks.append(o.check(cid, o.UNKNOWN, f"Image declares no {label} version.", detail=detail))
        elif not want:
            checks.append(o.check(cid, o.UNKNOWN, f"Target record states no {label} version.", detail=detail,
                                  remediation=f"Add runtimes.{tkey} to the target record."))
        elif have[0] != want[0]:
            checks.append(o.check(cid, o.FAIL,
                                  f"Unsupported dependency: {_source_words(label, have, detail)}, "
                                  f"target offers {'.'.join(map(str, want))}.", evidence=grade, detail=detail))
        elif not detail["observed_in_image"]:
            checks.append(o.check(cid, o.REQUIRES_HARDWARE,
                                  f"Declared {label} versions agree at major version; whether the device libraries "
                                  f"satisfy the image {_needs_device()}.", evidence=grade, detail=detail))
        else:
            seen, dec = detail["observed_in_image"], detail["declared"]
            pkg = ", ".join(f"{p['name']} {p['version']}" for p in seen["packages"]) or "a recognised package"
            also = f", matching its declared {dec['variable']}={dec['value']}," if dec else ""
            checks.append(o.check(cid, o.REQUIRES_HARDWARE,
                                  f"{label} {seen['value']} observed in the image's package database ({pkg}){also} "
                                  f"and the target's declared {label} {'.'.join(map(str, want))} agree at major "
                                  f"version; whether the device libraries satisfy the image {_needs_device()}.",
                                  evidence=grade, detail=detail))


def _needs_device():
    """How a comparison of declared versions ends. Where a Jetson's release file is readable, never "a physical
    Jetson" (#135): the device is here, and what is missing is a run on it."""
    if hostmod.jetson_release_readable():
        return "needs a run on the device itself, which image does not do"
    return "needs a physical Jetson"


def _not_read(result, ref, what, *, local_only=False):
    """Why a declared value went unread on this host: (summary, remediation), or None when the image was read locally.

    Declared dependencies come from the image config. A bare registry manifest, or no inspection at all, never
    shows them, so "declares no CUDA version" would be a claim about an environment nobody read.
    """
    if result["declared_dependencies"]:
        return None  # the image config was read, locally or from the registry, so "declares none" is a fact
    if local_only:
        return (f"{what} not read: local inspection did not read the image (see image.manifest).",
                "Load the approved image into the local Docker image store and run again.")
    if result.get("source") == "registry manifest":
        return (f"{what} not read from the registry manifest, and its image config, which declares versions, could not be read.",
                f"'docker pull --platform linux/arm64 {ref}' and run again.")
    return (f"{what} not read: the image could not be inspected (see image.manifest).",
            "Make the image inspectable locally or in its registry (see image.manifest) and run again.")


def _list(value):
    return value if isinstance(value, list) else []


def _is_digest(value):
    return isinstance(value, str) and bool(SHA_RE.fullmatch(value))


def _local_inspect_receipt(r, requested, *, local_only=False):
    """A local image result must be complete and bound to this exact query."""
    return _bound_inspect_receipt(r, requested, local_only=local_only) and _complete_receipt(r)


def _bound_inspect_receipt(r, requested, *, local_only=False):
    """An image metadata receipt must have typed fields and belong to this exact query."""
    return (type(getattr(r, "returncode", None)) is int
            and all(type(getattr(r, flag, None)) is bool
                    for flag in ("timed_out", "truncated", "not_found"))
            and isinstance(getattr(r, "stdout", None), str)
            and isinstance(getattr(r, "stderr", None), str)
            and isinstance(getattr(r, "argv", None), (list, tuple))
            and all(isinstance(arg, str) for arg in r.argv)
            and bound_docker_request(r, requested, local_only=local_only))


def _registry_loads(text):
    """Registry metadata must have one meaning for each decoded JSON object member."""
    def unique_members(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("repeated JSON member")
            obj[key] = value
        return obj
    try:
        return json.loads(text, object_pairs_hook=unique_members)
    except (ValueError, TypeError, RecursionError):
        return None


def _complete_receipt(r):
    """A zero exit alone does not establish a complete metadata observation."""
    return r.returncode == 0 and not (r.timed_out or r.truncated or r.not_found)


def _brief(r):
    return {"argv": list(r.argv), "returncode": r.returncode}
