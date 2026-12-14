#!/usr/bin/env python3
"""Publish exact checked identities.

The image requirement (quick) check gates publication. The functional
scenarios are auxiliary: their outcome is recorded in the candidate and the
promotion receipt, and never blocks staging or promotion."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

import check
import releases

REGISTRY = releases.REGISTRY
VARIANTS = ("official", "debian", "ubuntu")
ARCHITECTURES = ("amd64", "arm64")
CONTRACT = "roles"

def active_roles(variant):
    """The roles a variant publishes, as the release catalogue defines them."""
    return releases.roles(variant)

MGR_MODULES_LABEL = "io.ceph-testcontainers.mgr-modules"
MGR_MODULES_CANNOT_RUN_LABEL = "io.ceph-testcontainers.mgr-modules-source-cannot-run"

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


class PublishError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise PublishError(message)


def run(command):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise PublishError("Command failed: " + " ".join(command) + "\n" + result.stderr[-3000:])
    return result.stdout


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)


def manifest(reference):
    return json.loads(run(["docker", "buildx", "imagetools", "inspect", reference,
                           "--format", "{{json .Manifest}}"] ))


def raw_manifest(reference):
    return json.loads(run(["docker", "buildx", "imagetools", "inspect", "--raw", reference]))


def release_tag(release, variant, role, architecture=None):
    return releases.role_tag(release, variant, role, architecture)


def previous_manifest(tag):
    """The manifest a release tag points to, or None before its first publication."""
    try:
        return manifest(tag)
    except PublishError as error:
        if "not found" in str(error) or "manifest unknown" in str(error):
            return None
        raise


def validate_report(report, architecture, release, variant):
    """The publication gate: a passing image requirement (quick) check of every
    contract role of the variant on the requested platform and release, by the
    current checker."""
    require(report.get("contract") == CONTRACT, "Image contract differs from publication namespace")
    require(report.get("status") == "passed" and report.get("level") == "quick",
            "Publishing requires a passing image requirement (quick) check")
    require(report.get("preflight") == "passed", "The image requirement check must pass")
    require(set(report.get("images", {})) == set(active_roles(variant)), "All contract images must be checked")
    if "mgr-modules" in report["images"]:
        requested = report["images"]["mgr-modules"].get("requested_mgr_modules")
        require(isinstance(requested, list) and requested and all(isinstance(m, str) for m in requested),
                "The mgr-modules check must require its packaged MGR modules")
    for image in report["images"].values():
        require(image.get("status") == "passed" and image.get("platform") == "linux/" + architecture,
                "Every image must pass on the requested platform")
        require(image.get("cleanup", {}).get("status") == "passed", "Quick cleanup must pass")
        require(image.get("versions") and all(v["release"] == release for v in image["versions"].values()),
                "Every image must use the published Ceph release " + release)
    require(report.get("contract_sha256") == hashlib.sha256((check.HERE / "check-runtime.sh").read_bytes()).hexdigest()
            and report.get("checker_sha256") == hashlib.sha256(Path(check.__file__).read_bytes()).hexdigest(),
            "Check report must come from the current checker and image contract")


def functional_outcome(path, images):
    """The auxiliary functional outcome for a candidate. It is informational:
    a missing, unreadable, failing or malformed summary is recorded as such and
    never raises."""
    if path is None:
        return {"status": "not_recorded"}
    try:
        data = Path(path).read_bytes()
        summary = json.loads(data)
        runs = summary.get("runs", {})
        outcome = {"status": summary.get("status") if summary.get("status") in ("passed", "failed") else "unknown",
                   "summary_sha256": hashlib.sha256(data).hexdigest(), "runs": runs}
        checked = {role: image["image_id"] for role, image in images.items()}
        # Whether the functional topologies ran the images that passed the gate;
        # None when no run recorded its images.
        matches = [identity == checked.get("all" if topology == "all" else role)
                   for run in runs.values() for topology, result in (run.get("topologies") or {}).items()
                   for role, identity in (result.get("images") or {}).items()]
        outcome["images_match"] = all(matches) if matches else None
        return outcome
    except Exception as error:  # noqa: BLE001 - the outcome must never block publication
        return {"status": "unreadable", "error": type(error).__name__ + ": " + str(error)}


def verify_image(entry):
    reference = REGISTRY + "@" + entry["digest"]
    metadata = raw_manifest(reference)
    require(metadata.get("config", {}).get("digest") == entry["config_digest"],
            "Uploaded config differs from the tested image: " + reference)
    config = json.loads(run(["docker", "buildx", "imagetools", "inspect", reference,
                             "--format", "{{json .Image}}"] ))
    require(config.get("os") == "linux" and config.get("architecture") == entry["architecture"],
            "Uploaded image platform differs from the tested image")
    require(config.get("rootfs", {}).get("diff_ids") == entry["rootfs_diff_ids"],
            "Uploaded layers differ from the tested image")
    label, value = (("io.ceph-testcontainers.extension", entry["extension"]) if "extension" in entry
                    else ("io.ceph-testcontainers.role", entry["role"]))
    require(config.get("config", {}).get("Labels", {}).get(label) == value,
            "Uploaded image has the wrong role or extension")


def run_identity(value):
    """The workflow run and positive attempt that staged or promotes images."""
    require(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", value) is not None,
            "Run identity must include a positive run and attempt")
    run, attempt = value.split("-")
    return run, int(attempt)


def candidate_run_matches(candidate, promotion):
    """Failed-job retries retain successful candidates from earlier attempts."""
    run, attempt = run_identity(promotion)
    staged_run, staged_attempt = run_identity(candidate)
    return staged_run == run and staged_attempt <= attempt


def stage(args):
    require((args.variant, args.architecture) in releases.cohorts(args.release),
            "The catalogue marks this cohort unavailable")
    report_bytes = args.report.read_bytes()
    report = json.loads(report_bytes)
    validate_report(report, args.architecture, args.release, args.variant)
    require(re.fullmatch(r"[0-9a-f]{40}", args.revision) is not None, "Revision must be a full commit SHA")
    run_identity(args.run_id)
    prepared = {}
    # Check every immutable local identity before uploading the first image.
    for role, checked in report["images"].items():
        local = json.loads(run(["docker", "image", "inspect", checked["image_id"]]))[0]
        require(local["Id"] == checked["image_id"] and local["Os"] + "/" + local["Architecture"] == checked["platform"],
                "Local image identity/platform differs from the tested result")
        labels = local.get("Config", {}).get("Labels", {}) or {}
        require(labels.get("io.ceph-testcontainers.role") == role,
                "Local image role differs from the checked role")
        if role == "mgr-modules":
            # Every module the image says it carries must have been checked,
            # except a recorded one that cannot run in the source image either.
            packaged = labels.get(MGR_MODULES_LABEL, "").split()
            cannot = labels.get(MGR_MODULES_CANNOT_RUN_LABEL)
            require(cannot is not None, "The image records no source cannot-run MGR modules")
            cannot = cannot.split()
            require(set(cannot) <= set(packaged) and set(packaged) - set(cannot),
                    "The source cannot-run MGR modules must be packaged modules, and not all of them")
            require(packaged and set(packaged) - set(cannot) <= set(checked.get("requested_mgr_modules") or []),
                    "The check did not require every packaged MGR module that can run in the source")
        config_digest = local.get("Descriptor", {}).get("annotations", {}).get("config.digest", local["Id"])
        require(DIGEST.fullmatch(config_digest) is not None, "Missing tested image config digest")
        prepared[role] = {"role": role, "architecture": args.architecture,
                          "image_id": checked["image_id"], "config_digest": config_digest,
                          "rootfs_diff_ids": local["RootFS"]["Layers"]}
    result = {"schema": 1, "release": args.release, "variant": args.variant, "architecture": args.architecture,
              "revision": args.revision, "run_id": args.run_id, "status": "uploading",
              "report_sha256": hashlib.sha256(report_bytes).hexdigest(), "gate": "quick", "contract": CONTRACT,
              "functional": functional_outcome(getattr(args, "functional_summary", None), report["images"]),
              "images": {}}
    save(args.output, result)
    for role, entry in prepared.items():
        tag = REGISTRY + ":ci-" + args.run_id + "-" + args.variant + "-" + args.release + "-" + role + "-linux-" + args.architecture
        run(["docker", "tag", entry["image_id"], tag])
        (args.output.parent / ("push-" + role + ".log")).write_text(run(["docker", "push", tag]))
        entry.update(digest=manifest(tag)["digest"], candidate_tag=tag)
        require(DIGEST.fullmatch(entry["digest"]) is not None, "Invalid uploaded manifest digest")
        verify_image(entry)
        result["images"][role] = entry
        save(args.output, result)
        print("Uploaded tested image: " + tag + "@" + entry["digest"], flush=True)
    result["status"] = "passed"
    save(args.output, result)


def collect_candidates(directory, revision, run_id, release):
    """One passing candidate for every available cohort of the release; a
    cohort that the catalogue marks unavailable has none and is not required."""
    result = {}
    expected = releases.cohorts(release)
    for path in sorted(directory.rglob("candidate.json")):
        candidate = json.loads(path.read_text())
        key = (candidate.get("variant"), candidate.get("architecture"))
        require(key not in result, "Duplicate candidate platform")
        require(candidate.get("status") == "passed" and candidate.get("revision") == revision
                and candidate_run_matches(candidate.get("run_id"), run_id),
                "Candidates must pass in the same workflow run and revision, with no future attempt")
        require(candidate.get("contract") == CONTRACT, "Candidate contract differs")
        require(candidate.get("release") == release, "Candidates must be built for release " + release)
        require(set(candidate.get("images", {})) == set(active_roles(key[0])), "Incomplete candidate roles")
        for role, entry in candidate["images"].items():
            require(entry.get("role") == role and entry.get("architecture") == key[1], "Candidate role/platform mismatch")
            require(all(isinstance(entry.get(field), str) and DIGEST.fullmatch(entry[field])
                        for field in ("digest", "config_digest", "image_id")), "Invalid candidate identity")
        result[key] = candidate
    require(set(result) == expected, "Every available catalogued cohort must pass, and no other")
    return result


def functional_record(candidate):
    value = candidate.get("functional")
    return value if isinstance(value, dict) else {"status": "not_recorded"}


def promote_platform(tag, entry, result, path):
    """Point a platform tag at a verified, tested image by its digest, never
    at an index; confirm that the tag now names that digest, record the step
    and checkpoint the report before the next registry change."""
    run(["docker", "buildx", "imagetools", "create", "--prefer-index=false", "--tag", tag,
         REGISTRY + "@" + entry["digest"]])
    require(manifest(tag)["digest"] == entry["digest"], "Platform tag differs from tested candidate")
    result["platforms"][tag] = entry
    save(path, result)
    return entry["digest"]


def promote_index(tag, expected, result, path):
    """Create an index tag from exact platform digests, {(os, architecture):
    digest}; its children must be exactly those, one per platform. Record the
    index and checkpoint the report before the next registry change."""
    run(["docker", "buildx", "imagetools", "create", "--tag", tag] +
        [REGISTRY + "@" + digest for digest in expected.values()])
    raw = raw_manifest(tag)
    observed = {(m["platform"]["os"], m["platform"]["architecture"]): m["digest"] for m in raw.get("manifests", [])}
    require(len(raw.get("manifests", [])) == len(expected) and observed == expected,
            "Index differs from tested platforms")
    result["indexes"][tag] = manifest(tag)
    save(path, result)


def promoted(args, result, digests):
    """Only after every platform and index step: the passed receipt and the
    GitHub output."""
    result.update(status="passed", images=digests, finished_at=datetime.now(timezone.utc).isoformat())
    save(args.output, result)
    if args.github_output:
        with args.github_output.open("a") as output:
            output.write("images=" + json.dumps(digests, separators=(",", ":")) + "\n")


def promote(args):
    candidates = collect_candidates(args.candidates, args.revision, args.run_id, args.release)
    entries = [entry for candidate in candidates.values() for entry in candidate["images"].values()]
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(verify_image, entries))
    variants = [v for v in VARIANTS if any(variant == v for variant, _ in candidates)]
    architectures = {v: [a for a in ARCHITECTURES if (v, a) in candidates] for v in variants}
    tags = [release_tag(args.release, v, r, a) for v in variants for r in active_roles(v)
            for a in (*architectures[v], None)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        previous = dict(zip(tags, pool.map(previous_manifest, tags)))
    # The auxiliary functional outcome of each cohort, carried forward as recorded.
    functional = {v: {a: functional_record(candidates[(v, a)]) for a in architectures[v]} for v in variants}
    for variant in variants:
        for architecture in architectures[variant]:
            print("Functional (auxiliary) " + variant + "/" + architecture + ": "
                  + str(functional[variant][architecture].get("status")), flush=True)
    result = {"status": "promoting", "release": args.release, "revision": args.revision, "run_id": args.run_id,
              "previous": previous, "functional": functional,
              "candidate_runs": {v: {a: candidates[(v, a)]["run_id"] for a in architectures[v]} for v in variants},
              "platforms": {}, "indexes": {}}
    save(args.output, result)
    digests = {v: {a: {} for a in architectures[v]} for v in variants}
    for (variant, architecture), candidate in candidates.items():
        for role, entry in candidate["images"].items():
            tag = release_tag(args.release, variant, role, architecture)
            digests[variant][architecture][role] = promote_platform(tag, entry, result, args.output)
    for variant in variants:
        for role in active_roles(variant):
            tag = release_tag(args.release, variant, role)
            promote_index(tag, {("linux", a): digests[variant][a][role] for a in architectures[variant]},
                          result, args.output)
            print("Promoted tested platforms: " + tag, flush=True)
    promoted(args, result, digests)


def extensions():
    """The extension checker, imported only for extension commands, so that a
    defect in it cannot stop the publication of release images."""
    import extension_check
    return extension_check


def extension_tag(extension, architecture=None):
    """The tag of an extension helper; the contract version is part of it."""
    return REGISTRY + ":extension-" + extension + "-v" + extensions().EXTENSIONS[extension]["contract"] + (
        "-linux-" + architecture if architecture else "")


def extension_targets(extension):
    """The targets every published helper must pass. The netem helper: the
    official image and the published essential role image, by its tag, of
    every published release. The capture helper: the official image of every
    published release, which is what its CI job checks. The blockio and
    insmoder helpers have no target: the quick check is the whole gate. The
    clock helper: the same images as netem, which its quick check loads the
    interposer in."""
    if extension in ("blockio", "insmoder"):
        return set()
    if extension == "capture":
        return {releases.official(release) for release in releases.published()}
    return {reference for release in releases.published()
            for reference in (releases.official(release), releases.published_role(release, "official", "essential"))}


def validate_extension_report(report, extension, architecture):
    extension_check = extensions()
    require(extension in extension_check.PUBLISHED, "Unknown or unpublished extension " + repr(extension))
    contract = extension_check.EXTENSIONS[extension]["contract"]
    gate = extension_check.EXTENSIONS[extension]["gate"]
    require(report.get("status") == "passed" and report.get("level") == gate,
            "Publishing the " + extension + " helper requires a passing " + gate + " check")
    require(report.get("extension") == extension and report.get("contract") == contract,
            "The report checked a different extension or contract")
    require(report.get("checker_sha256") == extension_check.checker_sha256(),
            "Extension report must come from the current checker and probe")
    image = report.get("image", {})
    require(image.get("status") == "passed" and image.get("platform") == "linux/" + architecture,
            "The helper must pass on the requested platform")
    require(image.get("cleanup", {}).get("status") == "passed", "Quick cleanup must pass")
    labels = image.get("labels", {})
    require(labels.get("io.ceph-testcontainers.extension") == extension and
            labels.get("io.ceph-testcontainers.extension.contract") == contract,
            "A published helper must declare its extension and contract")
    require_quick_checks(image, extension)
    targets = report.get("targets", {})
    require(extension_targets(extension) <= set(targets),
            "Every release target of the " + extension + " helper must be a checked target")
    for result in targets.values():
        require(result.get("status") == "passed" and result.get("cleanup", {}).get("status") == "passed"
                and not result["cleanup"].get("leftovers"), "Every target scenario must pass and clean up")
    {"netem": validate_netem_report, "capture": validate_capture_report,
     "blockio": validate_blockio_report, "insmoder": validate_insmoder_report,
     "clock": validate_clock_report}[extension](report, architecture)


def validate_netem_report(report, architecture):
    extension_check = extensions()
    kernel = report.get("kernel", {})
    require(kernel.get("status") == "passed" and kernel.get("cleanup", {}).get("status") == "passed",
            "The kernel check must pass and clean up")
    targets = extension_targets("netem")
    selectors = report.get("selectors", {})
    require(set(extension_check.netem.SELECTORS) <= set(selectors),
            "Every selector profile of the contract must be checked")
    for profile in extension_check.netem.SELECTORS:
        results = selectors[profile]
        require(targets <= set(results), "Each selector profile must be checked in every release target")
        for result in results.values():
            require(result.get("status") == "passed" and result.get("cleanup", {}).get("status") == "passed"
                    and not result["cleanup"].get("leftovers"), "Every selector scenario must pass and clean up")
    # The optional profiles that the published helper promises.
    for key, name in (("rate", "bandwidth"), ("packet_faults", "packet-fault")):
        profile = report.get(key, {})
        require(profile.get("status") == "passed" and profile.get("scope") == "functional",
                "The %s profile must pass functionally" % name)
        results = profile.get("targets", {})
        require(targets <= set(results), "The %s profile must be checked in every release target" % name)
        for result in results.values():
            require(result.get("status") == "passed" and result.get("cleanup", {}).get("status") == "passed"
                    and not result["cleanup"].get("leftovers"), "Every %s scenario must pass and clean up" % name)


def validate_capture_report(report, architecture):
    """The capture helper publishes only what its functional check showed on
    this platform: the quick refusal without NET_RAW, and in every release
    target, with this helper, every capture of CAPTURE_STOPS (including the
    IPv6 and the restart capture) and every negative control."""
    extension_check = extensions()
    image = report["image"]
    refusals = [entry for entry in image.get("checks", []) if entry.get("name") == "refused-without-net_raw"]
    require(len(refusals) == 1 and refusals[0].get("status") == "passed"
            and refusals[0].get("cleanup", {}).get("status") == "passed",
            "The quick refusal without NET_RAW must pass and clean up")
    for reference, result in report["targets"].items():
        require(result.get("helper_image_id") == image.get("image_id")
                and result.get("platform") == "linux/" + architecture,
                "Every capture scenario must use the checked helper on the requested platform: " + reference)
        captures = result.get("captures", {})
        require(set(captures) == set(extension_check.capture.CAPTURE_STOPS)
                and all(capture.get("status") == "passed" and not capture.get("problems")
                        for capture in captures.values()),
                "Every capture must be recorded and pass: " + reference)
        controls = result.get("refusals", {})
        require(set(controls) == set(extension_check.capture.CAPTURE_REFUSALS)
                and all(control.get("status") == "passed" and control.get("expected") == expected
                        and control.get("kind") == expected
                        for name, expected in extension_check.capture.CAPTURE_REFUSALS.items()
                        for control in (controls[name],)),
                "Every negative control must be recorded and fail as required: " + reference)


def require_quick_checks(image, extension):
    """Every quick check of the helper's contract, recorded exactly once and
    passed, and every other recorded check passed."""
    checks = image.get("checks") or []
    names = [entry.get("name") for entry in checks]
    missing = [name for name in extensions().QUICK_CHECKS[extension] if names.count(name) != 1]
    require(not missing, "Every quick check of the " + extension + " contract must be recorded once: "
            + ", ".join(missing))
    require(all(entry.get("status") == "passed" for entry in checks),
            "Every quick check of the " + extension + " contract must pass")


def validate_blockio_report(report, architecture):
    """The blockio helper publishes what its quick check showed on this
    platform: every executable and option of its contract, checked by
    require_quick_checks, and no target scenario."""
    require(not report.get("targets"), "The blockio helper has no target scenario")


def validate_insmoder_report(report, architecture):
    """The insmoder helper publishes what its quick check showed on this
    platform: its executables, its refusal without a plan and the absence of a
    module payload or compiler, checked by require_quick_checks, and no target
    scenario. Kernel insertion is the consumer's native qualification."""
    require(not report.get("targets"), "The insmoder helper has no target scenario")
    require((report["image"].get("versions") or {}).get("kmod"), "The insmoder report must record the kmod version")


def validate_clock_report(report, architecture):
    """The clock helper publishes what its quick check showed on this
    platform: the files, manifest and ELF checks of require_quick_checks,
    and in every release target the load of exactly the checked interposer
    by this helper, with no problem."""
    image = report["image"]
    digest = (image.get("versions") or {}).get("interposer_sha256")
    require(isinstance(digest, str) and DIGEST.fullmatch("sha256:" + digest) is not None,
            "The clock report must record the interposer's sha256")
    for reference, result in report["targets"].items():
        require(result.get("helper_image_id") == image.get("image_id")
                and result.get("platform") == "linux/" + architecture
                and result.get("interposer_sha256") == digest,
                "Every load check must use the checked interposer on the requested platform: " + reference)
        require(result.get("problems") == [] and result.get("samples"),
                "Every load check must record its samples without a problem: " + reference)


# The leading bytes of classic pcap (both byte orders, micro- and nanosecond)
# and of pcapng.
CAPTURE_MAGICS = (b"\xd4\xc3\xb2\xa1", b"\xa1\xb2\xc3\xd4", b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d",
                  b"\x0a\x0d\x0d\x0a")


def raw_captures(directory):
    """Files below a report directory that are, or are named as, raw captures.
    The capture checker keeps them out of its report directory, which CI
    uploads; a capture can hold payloads that no redaction sanitizes."""
    found = []
    for path in sorted(Path(directory).rglob("*")):
        if not path.is_file():
            continue
        with path.open("rb") as handle:
            head = handle.read(4)
        if ".pcap" in path.name or head in CAPTURE_MAGICS:
            found.append(str(path.relative_to(directory)))
    return found


def published_reference(extension, architecture, images):
    """The digest reference of one published helper platform, from a digest
    map (extension -> architecture -> sha256 digest) as promotion writes it."""
    images = json.loads(images)
    names = extensions().PUBLISHED
    require(isinstance(images, dict) and extension in names and extension in images,
            "Provide a digest map for the published extension " + repr(extension))
    require(set(images) <= set(names), "The digest map names an unpublished extension")
    for name, platforms in images.items():
        require(isinstance(platforms, dict) and set(platforms) == set(ARCHITECTURES),
                "Provide both architectures for " + name)
        require(all(isinstance(digest, str) and DIGEST.fullmatch(digest) for digest in platforms.values()),
                "Image references must be immutable sha256 digests")
    return REGISTRY + "@" + images[extension][architecture]


def check_artifacts(args):
    found = raw_captures(args.directory)
    for path in found:
        print("Raw capture in the artifact directory: " + path, file=sys.stderr)
    require(not found, "Raw captures must not be uploaded")


def stage_extension(args):
    report_bytes = args.report.read_bytes()
    report = json.loads(report_bytes)
    validate_extension_report(report, args.extension, args.architecture)
    if args.extension == "capture":
        require(not raw_captures(args.report.parent), "The report directory holds raw captures")
    require(re.fullmatch(r"[0-9a-f]{40}", args.revision) is not None, "Revision must be a full commit SHA")
    run_identity(args.run_id)
    checked = report["image"]
    local = json.loads(run(["docker", "image", "inspect", checked["image_id"]]))[0]
    require(local["Id"] == checked["image_id"] and local["Os"] + "/" + local["Architecture"] == checked["platform"],
            "Local image identity/platform differs from the tested result")
    require(local.get("Config", {}).get("Labels", {}).get("io.ceph-testcontainers.extension") == args.extension,
            "Local image extension differs from the checked extension")
    config_digest = local.get("Descriptor", {}).get("annotations", {}).get("config.digest", local["Id"])
    require(DIGEST.fullmatch(config_digest) is not None, "Missing tested image config digest")
    entry = {"extension": args.extension, "architecture": args.architecture, "image_id": checked["image_id"],
             "config_digest": config_digest, "rootfs_diff_ids": local["RootFS"]["Layers"]}
    result = {"schema": 1, "extension": args.extension, "contract": report["contract"],
              "architecture": args.architecture, "revision": args.revision, "run_id": args.run_id,
              "status": "uploading", "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
              "targets": sorted(report["targets"]), "environment": report.get("environment")}
    if args.extension == "netem":
        result.update(selectors=sorted(report["selectors"]), kernel=report["kernel"].get("kernel"))
    else:
        result["versions"] = checked.get("versions")
    result["gate"] = extensions().EXTENSIONS[args.extension]["gate"]
    save(args.output, result)
    tag = REGISTRY + ":ci-" + args.run_id + "-" + extension_tag(args.extension, args.architecture).split(":", 1)[1]
    run(["docker", "tag", entry["image_id"], tag])
    (args.output.parent / "push-extension.log").write_text(run(["docker", "push", tag]))
    entry.update(digest=manifest(tag)["digest"], candidate_tag=tag)
    require(DIGEST.fullmatch(entry["digest"]) is not None, "Invalid uploaded manifest digest")
    verify_image(entry)
    result.update(image=entry, status="passed")
    save(args.output, result)
    print("Uploaded tested helper: " + tag + "@" + entry["digest"], flush=True)


def collect_extension_candidates(directory, revision, run_id, extension):
    """The candidates of one extension: one per architecture, each uploaded by
    the job whose own functional check passed on that architecture."""
    result = {}
    for path in sorted(directory.rglob("extension-candidate.json")):
        candidate = json.loads(path.read_text())
        key = (candidate.get("extension"), candidate.get("architecture"))
        require(key not in result, "Duplicate extension candidate platform")
        require(candidate.get("status") == "passed" and candidate.get("revision") == revision
                and candidate_run_matches(candidate.get("run_id"), run_id),
                "Candidates must pass in the same workflow run and revision, with no future attempt")
        entry = candidate.get("image", {})
        require(key[0] == extension, "Candidate of another extension: " + repr(key[0]))
        require(entry.get("extension") == key[0] and entry.get("architecture") == key[1],
                "Candidate extension/platform mismatch")
        require(all(isinstance(entry.get(field), str) and DIGEST.fullmatch(entry[field])
                    for field in ("digest", "config_digest", "image_id")), "Invalid candidate identity")
        result[key] = candidate
    require(set(result) == {(extension, a) for a in ARCHITECTURES}, "The extension must pass on both platforms")
    return result


def promote_extension(args):
    require(args.extension in extensions().PUBLISHED, "Unknown or unpublished extension " + repr(args.extension))
    candidates = collect_extension_candidates(args.candidates, args.revision, args.run_id, args.extension)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(verify_image, [candidate["image"] for candidate in candidates.values()]))
    names = (args.extension,)
    tags = [extension_tag(e, a) for e in names for a in (*ARCHITECTURES, None)]
    result = {"status": "promoting", "extension": args.extension, "revision": args.revision, "run_id": args.run_id,
              "previous": {tag: previous_manifest(tag) for tag in tags},
              "candidate_runs": {a: candidates[(args.extension, a)]["run_id"] for a in ARCHITECTURES},
              "platforms": {}, "indexes": {}}
    save(args.output, result)
    digests = {extension: {} for extension in names}
    for (extension, architecture), candidate in sorted(candidates.items()):
        tag = extension_tag(extension, architecture)
        digests[extension][architecture] = promote_platform(tag, candidate["image"], result, args.output)
    for extension in names:
        tag = extension_tag(extension)
        promote_index(tag, {("linux", a): digests[extension][a] for a in ARCHITECTURES}, result, args.output)
        print("Promoted tested helper platforms: " + tag, flush=True)
    promoted(args, result, digests)


def published_architectures(release):
    """The platforms each role index of a release lists: its available cohorts."""
    expected = releases.cohorts(release)
    return {variant: [a for a in ARCHITECTURES if (variant, a) in expected]
            for variant in VARIANTS if any(v == variant for v, _ in expected)}


def promotion_identities(receipt):
    """The index tags of a passed release promotion receipt and, for each, its
    tested platform digests {(os, architecture): digest}, as the catalogue
    defines the release's available cohorts and roles."""
    require(receipt.get('status') == 'passed', 'Promotion must have completed')
    release = receipt.get('release')
    require(release in releases.RELEASES, 'Promotion names an uncatalogued release')
    platforms = published_architectures(release)
    tags = {release_tag(release, v, r): platforms[v] for v in platforms for r in active_roles(v)}
    require(set(receipt.get('indexes', {})) == set(tags), 'Promotion indexes differ from the catalogued cohorts')
    images = receipt.get('images', {})
    require(isinstance(images, dict) and set(images) == set(platforms)
            and all(isinstance(images[v], dict) and set(images[v]) == set(platforms[v]) for v in platforms),
            'Promotion images differ from the catalogued cohorts')
    require(all(isinstance(roles, dict) and set(roles) == set(active_roles(v))
                and all(isinstance(d, str) and DIGEST.fullmatch(d) for d in roles.values())
                for v in platforms for roles in images[v].values()), 'Promotion image digests are incomplete')
    return {release_tag(release, v, r): {('linux', a): images[v][a][r] for a in platforms[v]}
            for v in platforms for r in active_roles(v)}


def extension_promotion_identities(receipt):
    """The same for a passed extension promotion receipt: its one helper index
    tag and the digests of both platforms."""
    require(receipt.get('status') == 'passed', 'Promotion must have completed')
    extension = receipt.get('extension')
    require(extension in extensions().PUBLISHED, 'Promotion names an unpublished extension')
    tag = extension_tag(extension)
    require(set(receipt.get('indexes', {})) == {tag}, 'Promotion indexes differ from the helper contract')
    images = receipt.get('images', {})
    require(isinstance(images, dict) and set(images) == {extension} and isinstance(images[extension], dict)
            and set(images[extension]) == set(ARCHITECTURES)
            and all(isinstance(d, str) and DIGEST.fullmatch(d) for d in images[extension].values()),
            'Promotion image digests are incomplete')
    return {tag: {('linux', a): images[extension][a] for a in ARCHITECTURES}}


def health(args):
    """Check the native platforms of the selected published role indexes."""
    promotion = getattr(args, 'promotion', None)
    if promotion:
        identities = promotion_identities(json.loads(promotion.read_text()))
        tags = {tag: [a for _, a in platforms] for tag, platforms in identities.items()}
        check_tags(list(tags), tags, identities)
    else:
        # The published role tags of the selected releases; an optional role
        # is checked once a publication of its release has added it.
        tags = {releases.published_role(release, v, r): architectures
                for release in args.releases for v, architectures in published_architectures(release).items()
                for r in releases.published_roles(release, v)}
        check_tags(list(tags), tags)


def extension_health(args):
    """The same for every extension helper tag."""
    check_tags([extension_tag(extension) for extension in extensions().PUBLISHED])


def health_children(index, architectures):
    """Return one identified child per expected Linux platform, without collapsing duplicates."""
    require(isinstance(index, dict) and isinstance(index.get("manifests"), list),
            "expected an index with a manifests list")
    children = {}
    for descriptor in index["manifests"]:
        require(isinstance(descriptor, dict) and isinstance(descriptor.get("platform"), dict),
                "expected a manifest descriptor with a platform")
        platform = descriptor["platform"]
        architecture = platform.get("architecture")
        require(platform.get("os") == "linux" and isinstance(architecture, str) and architecture in architectures,
                "unexpected platform in index")
        key = ("linux", architecture)
        require(key not in children, "duplicate platform linux/" + architecture)
        digest = descriptor.get("digest")
        require(isinstance(digest, str) and DIGEST.fullmatch(digest),
                "missing or invalid digest for linux/" + architecture)
        children[key] = digest
    require(len(children) == len(architectures),
            "expected exactly " + " and ".join("linux/" + a for a in architectures))
    return children


def check_tags(tags, architectures_by_tag=None, identities_by_tag=None):
    problems = []
    present = 0
    for tag in tags:
        architectures = (architectures_by_tag or {}).get(tag, ARCHITECTURES)
        try:
            platforms = health_children(raw_manifest(tag), architectures)
        except (PublishError, ValueError) as error:
            problems.append(tag + ": tag unreadable: " + str(error).splitlines()[0])
            continue
        if identities_by_tag is not None and platforms != identities_by_tag[tag]:
            problems.append(tag + ": published platform digests differ from the checked promotion")
            continue
        for (_, architecture), digest in sorted(platforms.items()):
            try:
                raw_manifest(REGISTRY + "@" + digest)
            except (PublishError, ValueError) as error:
                problems.append(f"{tag}: linux/{architecture} image {digest} is unreadable: {str(error).splitlines()[0]}")
            else:
                present += 1
    for problem in problems:
        print(problem, file=sys.stderr)
    print("Published platform images: %d present, %d problems" % (present, len(problems)))
    require(not problems, "Published tags are incomplete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    upload = commands.add_parser("stage")
    upload.add_argument("--report", type=Path, required=True)
    upload.add_argument("--variant", choices=VARIANTS, required=True)
    upload.add_argument("--architecture", choices=ARCHITECTURES, required=True)
    upload.add_argument("--functional-summary", type=Path,
                        help="Auxiliary functional-summary.json from image/ci.py; recorded, never a gate")
    promote_parser = commands.add_parser("promote")
    promote_parser.add_argument("--candidates", type=Path, required=True)
    promote_parser.add_argument("--github-output", type=Path)
    for command in (upload, promote_parser):
        # One explicit release per staging or promotion; no default release.
        command.add_argument("--release", type=releases.single, required=True)
        command.add_argument("--revision", required=True)
        command.add_argument("--run-id", required=True)
        command.add_argument("--output", type=Path, required=True)
    stage_helper = commands.add_parser("stage-extension", help="Upload an extension helper that passed its gate")
    stage_helper.add_argument("--report", type=Path, required=True)
    stage_helper.add_argument("--extension", required=True)
    stage_helper.add_argument("--architecture", choices=ARCHITECTURES, required=True)
    promote_helper = commands.add_parser("promote-extension", help="Promote one extension from both platforms")
    promote_helper.add_argument("--extension", required=True)
    promote_helper.add_argument("--candidates", type=Path, required=True)
    promote_helper.add_argument("--github-output", type=Path)
    for command in (stage_helper, promote_helper):
        command.add_argument("--revision", required=True)
        command.add_argument("--run-id", required=True)
        command.add_argument("--output", type=Path, required=True)
    health_parser = commands.add_parser("health", help="Check that every published platform image still exists")
    health_parser.add_argument("--promotion", type=Path, help="Check the tags of this completed promotion")
    health_parser.add_argument("--release", dest="releases", action="append", choices=tuple(releases.published()))
    commands.add_parser("extension-health", help="Check that every published helper platform image still exists")
    reference = commands.add_parser("published-reference", help="Print one platform of a promoted helper by digest")
    reference.add_argument("--extension", required=True)
    reference.add_argument("--architecture", choices=ARCHITECTURES, required=True)
    reference.add_argument("--images", required=True)
    artifacts = commands.add_parser("check-artifacts", help="Fail when a report directory holds raw captures")
    artifacts.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "health":
        args.releases = args.releases or releases.published()
        health(args)
        return
    if args.command == "extension-health":
        extension_health(args)
        return
    if args.command == "published-reference":
        print(published_reference(args.extension, args.architecture, args.images))
        return
    if args.command == "check-artifacts":
        check_artifacts(args)
        return
    {"stage": stage, "promote": promote, "stage-extension": stage_extension,
     "promote-extension": promote_extension}[args.command](args)


if __name__ == "__main__":
    try:
        main()
    except (PublishError, OSError, ValueError, KeyError) as error:
        print("Image publication failed: " + str(error), file=sys.stderr)
        sys.exit(1)
