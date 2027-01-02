"""Publish exactly the images that passed their check.

A role publication is one base (variant) of one release, gated by the image
requirement (quick) check of each of its platforms. A helper publication is
one helper, gated by its requirement check and its complete functional test,
which several jobs report.

  <variant>-<release> of a role  ->  ceph-testcontainers-<role>:<variant>-<release>
  a helper                       ->  ceph-testcontainers-<helper>:v<contract>

stage puts the checked images of one platform into a registry of its own on
the runner, whose files are the job's artifact, so that no image under test is
ever uploaded. publish serves those files again, puts the platforms of each
image in one index and copies that index by digest to GHCR and Docker Hub.
Nothing is built again, also when a failed upload is repeated.
"""
import argparse
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

from check import role_check
from catalog import releases
from ci import registry
from ci.registry import DIGEST, PublishError, manifest, raw_manifest, require, run

VARIANTS = releases.VARIANTS
ARCHITECTURES = releases.ARCHITECTURES
CONTRACT = "roles"
PROJECT_URL = "https://github.com/JSYoo5B/ceph-testcontainers-images"
# The page description of each repository, at most the 100 characters that
# Docker Hub accepts. GHCR takes it from the annotations of a published index.
DESCRIPTIONS = {
    "essential": "Ceph MON, MGR and OSD for integration tests, extracted from a full Ceph image",
    "client": "Ceph command-line clients and Python bindings for integration tests",
    "cephfs": "Ceph MDS, cephfs-mirror and CephFS recovery tools for integration tests",
    "rbd-aux": "Ceph rbd-mirror and the RBD immutable object cache for integration tests",
    "rgw": "Ceph RADOS Gateway and radosgw-admin for integration tests",
    "all": "All baseline Ceph roles in one image for integration tests",
    "mgr-modules": "Ceph MGR with every MGR module of the official image for integration tests",
    "netem": "Helper for Ceph integration tests: network delay, loss, rate and packet faults with tc",
    "capture": "Helper for Ceph integration tests: packet capture with tcpdump",
    "blockio": "Helper for Ceph integration tests: device-mapper and loop-device tools",
    "insmoder": "Helper for Ceph integration tests: insertion of kernel modules that you supply",
    "fs": "Helper for Ceph integration tests: ext4, XFS and Btrfs formatting and its failures",
    "clock": "Helper for Ceph integration tests: wall-clock offsets with libfaketime",
}
# The workflow run that published an index.
RUN_ANNOTATION = "io.ceph-testcontainers.publication-run"


def active_roles(variant):
    """The roles a variant publishes, as the release catalogue defines them."""
    return releases.roles(variant)

MGR_MODULES_LABEL = "io.ceph-testcontainers.mgr-modules"
MGR_MODULES_CANNOT_RUN_LABEL = "io.ceph-testcontainers.mgr-modules-source-cannot-run"

def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    temporary.replace(path)


def staged(name):
    """The repository of a role or helper in the registry on the runner."""
    return releases.repository(name, registry.LOCAL)


def validate_report(report, architecture, release):
    """One report: a passing image requirement (quick) check on the requested
    platform and release, by the current checker."""
    require(report.get("contract") == CONTRACT, "Image contract differs from publication namespace")
    require(report.get("status") == "passed" and report.get("level") == "quick",
            "Publishing requires a passing image requirement (quick) check")
    require(report.get("preflight") == "passed", "The image requirement check must pass")
    require(report.get("images"), "A report must check an image")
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
    require(report.get("contract_sha256") == hashlib.sha256(role_check.runtime_script().encode()).hexdigest()
            and report.get("checker_sha256") == hashlib.sha256(Path(role_check.__file__).read_bytes()).hexdigest(),
            "Check report must come from the current checker and image contract")


def validate_reports(reports, architecture, release, variant):
    """The publication gate: passing reports that together check every
    contract role of the variant once. Returns the checked images by role."""
    images = {}
    for report in reports:
        validate_report(report, architecture, release)
        require(not set(images) & set(report["images"]), "Every role must be checked once")
        images.update(report["images"])
    require(set(images) == set(active_roles(variant)), "All contract images must be checked")
    return images


def verify_image(entry):
    reference = staged(entry.get("extension") or entry["role"]) + "@" + entry["digest"]
    metadata = raw_manifest(reference)
    require(metadata.get("config", {}).get("digest") == entry["config_digest"],
            "Staged config differs from the tested image: " + reference)
    config = json.loads(run(["docker", "buildx", "imagetools", "inspect", reference,
                             "--format", "{{json .Image}}"] ))
    require(config.get("os") == "linux" and config.get("architecture") == entry["architecture"],
            "Staged image platform differs from the tested image")
    require(config.get("rootfs", {}).get("diff_ids") == entry["rootfs_diff_ids"],
            "Staged layers differ from the tested image")
    label, value = (("io.ceph-testcontainers.extension", entry["extension"]) if "extension" in entry
                    else ("io.ceph-testcontainers.role", entry["role"]))
    require(config.get("config", {}).get("Labels", {}).get(label) == value,
            "Staged image has the wrong role or extension")


def run_identity(value):
    """The workflow run and positive attempt that staged or publishes images."""
    require(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", value) is not None,
            "Run identity must include a positive run and attempt")
    run, attempt = value.split("-")
    return run, int(attempt)


def candidate_run_matches(candidate, publication):
    """Failed-job retries retain successful candidates from earlier attempts."""
    run, attempt = run_identity(publication)
    staged_run, staged_attempt = run_identity(candidate)
    return staged_run == run and staged_attempt <= attempt


def stage(args):
    require((args.variant, args.architecture) in releases.cohorts(args.release),
            "The catalogue marks this cohort unavailable")
    parts = {str(path.relative_to(args.reports)): path.read_bytes()
             for path in sorted(args.reports.rglob("check-report.json"))}
    images = validate_reports([json.loads(part) for part in parts.values()], args.architecture, args.release, args.variant)
    require(re.fullmatch(r"[0-9a-f]{40}", args.revision) is not None, "Revision must be a full commit SHA")
    run_identity(args.run_id)
    prepared = {}
    # Check every immutable local identity before storing the first image.
    for role, checked in sorted(images.items()):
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
              "revision": args.revision, "run_id": args.run_id, "status": "staging",
              "gate": "quick", "contract": CONTRACT,
              "reports": {name: hashlib.sha256(part).hexdigest() for name, part in parts.items()}, "images": {}}
    save(args.output, result)
    with registry.local(args.output.parent / "registry"):
        for role, entry in prepared.items():
            (args.output.parent / ("push-" + role + ".log")).write_text(stage_image(role, entry))
            result["images"][role] = entry
            save(args.output, result)
    result["status"] = "passed"
    save(args.output, result)


def stage_image(name, entry):
    """Store a checked image in the registry on the runner, which gives it the
    manifest digest that is published."""
    tag = staged(name) + ":" + entry["architecture"]
    run(["docker", "tag", entry["image_id"], tag])
    log = run(["docker", "push", tag])
    entry["digest"] = manifest(tag)["digest"]
    require(DIGEST.fullmatch(entry["digest"]) is not None, "Invalid manifest digest")
    verify_image(entry)
    print("Staged tested image: " + name + " " + entry["architecture"] + "@" + entry["digest"], flush=True)
    return log


def collect_candidates(directory, revision, run_id, release, variant):
    """One passing candidate for every available architecture of the variant;
    an architecture that the catalogue marks unavailable is not required."""
    result = {}
    expected = {(variant, a) for a in available_architectures(release).get(variant, ())}
    require(expected, "The catalogue has no " + variant + " inputs for " + release)
    for path in sorted(directory.rglob("candidate.json")):
        candidate = json.loads(path.read_text())
        key = (candidate.get("variant"), candidate.get("architecture"))
        require(key not in result, "Duplicate candidate platform")
        require(candidate.get("status") == "passed" and candidate.get("revision") == revision
                and candidate_run_matches(candidate.get("run_id"), run_id),
                "Candidates must pass in the same workflow run and revision, with no future attempt")
        require(candidate.get("contract") == CONTRACT, "Candidate contract differs")
        require(candidate.get("release") == release and candidate.get("variant") == variant,
                "Candidates must be built for " + variant + " " + release)
        require(set(candidate.get("images", {})) == set(active_roles(key[0])), "Incomplete candidate roles")
        for role, entry in candidate["images"].items():
            require(entry.get("role") == role and entry.get("architecture") == key[1], "Candidate role/platform mismatch")
            require(all(isinstance(entry.get(field), str) and DIGEST.fullmatch(entry[field])
                        for field in ("digest", "config_digest", "image_id")), "Invalid candidate identity")
        result[key] = candidate
    require(set(result) == expected, "Every available catalogued cohort must pass, and no other")
    return result


def extensions():
    """The extension checker, imported only for extension commands, so that a
    defect in it cannot stop the publication of role images."""
    from check import extension_check
    return extension_check


def extension_tag(extension):
    """The tag of an extension helper, on GHCR; the contract version is the tag."""
    return releases.repository(extension) + ":v" + extensions().EXTENSIONS[extension]["contract"]


def extension_targets(extension):
    """The targets every published helper must pass: the images of its
    functional test in every release that lists it as supported. The blockio,
    insmoder and fs helpers have no target: the quick check is the whole gate."""
    if extension not in releases.TARGETED_HELPERS:
        return set()
    return {reference for release in releases.helper_releases(extension)
            for reference in releases.helper_targets(extension, release)}


def require_scenarios(results, message):
    for result in results.values():
        require(result.get("status") == "passed" and result.get("cleanup", {}).get("status") == "passed"
                and not result["cleanup"].get("leftovers"), message)


def validate_extension_check(report, extension, architecture):
    """One report of the helper: a passing check by the current checker of a
    helper image that meets the contract on the requested platform."""
    extension_check = extensions()
    contract = extension_check.EXTENSIONS[extension]["contract"]
    require(report.get("status") == "passed" and report.get("level") in ("quick", "functional"),
            "Publishing the " + extension + " helper requires only passing checks")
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
    if extension == "netem" and report["level"] == "functional":
        kernel = report.get("kernel", {})
        require(kernel.get("status") == "passed" and kernel.get("cleanup", {}).get("status") == "passed",
                "The kernel check must pass and clean up")


def merge_extension_reports(reports):
    """The reports of one helper image as one: the targets of every part. Of
    an optional profile only its functional reports count."""
    merged = {**copy.deepcopy(reports[0]), "level": "quick", "targets": {}, "selectors": {}}
    merged.pop("rate", None)
    merged.pop("packet_faults", None)
    for report in copy.deepcopy(reports):
        require(report["image"].get("image_id") == merged["image"].get("image_id"),
                "Every report must check the same helper image")
        merged["targets"].update(report.get("targets", {}))
        for profile, results in report.get("selectors", {}).items():
            merged["selectors"].setdefault(profile, {}).update(results)
        if report["level"] != "functional":
            continue
        merged["level"] = "functional"
        for name in ("rate", "packet_faults"):
            if name in report:
                require(report[name].get("status") == "passed" and report[name].get("scope") == "functional",
                        "Every " + name + " report must pass functionally")
                merged.setdefault(name, {"status": "passed", "scope": "functional", "targets": {}})[
                    "targets"].update(report[name].get("targets", {}))
    return merged


def validate_extension_reports(reports, extension, architecture):
    """The publication gate of a helper: its reports pass, and together cover
    its complete check on every release that lists it. Returns them merged."""
    extension_check = extensions()
    require(extension in extension_check.EXTENSIONS, "Unknown extension " + repr(extension))
    require(reports, "Publishing the " + extension + " helper requires its check reports")
    for report in reports:
        validate_extension_check(report, extension, architecture)
    report = merge_extension_reports(reports)
    gate = extension_check.EXTENSIONS[extension]["gate"]
    require(report["level"] == gate, "Publishing the " + extension + " helper requires a passing " + gate + " check")
    targets = report.get("targets", {})
    require(extension_targets(extension) <= set(targets),
            "Every release target of the " + extension + " helper must be a checked target")
    require_scenarios(targets, "Every target scenario must pass and clean up")
    {"netem": validate_netem_report, "capture": validate_capture_report,
     "blockio": validate_blockio_report, "insmoder": validate_insmoder_report,
     "fs": validate_fs_report,
     "clock": validate_clock_report}[extension](report, architecture)
    return report


def validate_netem_report(report, architecture):
    extension_check = extensions()
    targets = extension_targets("netem")
    selectors = report.get("selectors", {})
    require(set(extension_check.netem.SELECTORS) <= set(selectors),
            "Every selector profile of the contract must be checked")
    for profile in extension_check.netem.SELECTORS:
        results = selectors[profile]
        require(targets <= set(results), "Each selector profile must be checked in every release target")
        require_scenarios(results, "Every selector scenario must pass and clean up")
    # The optional profiles that the published helper promises.
    for key, name in (("rate", "bandwidth"), ("packet_faults", "packet-fault")):
        profile = report.get(key, {})
        require(profile.get("status") == "passed" and profile.get("scope") == "functional",
                "The %s profile must pass functionally" % name)
        results = profile.get("targets", {})
        require(targets <= set(results), "The %s profile must be checked in every release target" % name)
        require_scenarios(results, "Every %s scenario must pass and clean up" % name)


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


def validate_fs_report(report, architecture):
    """The fs helper publishes what its quick check showed on this platform:
    its tools and every mode of fs-format on each filesystem, checked by
    require_quick_checks, and no target scenario."""
    require(not report.get("targets"), "The fs helper has no target scenario")
    versions = report["image"].get("versions") or {}
    require(all(versions.get(name) for name in ("e2fsprogs", "xfsprogs", "btrfs-progs")),
            "The fs report must record the versions of its filesystem tools")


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
    map (extension -> architecture -> sha256 digest) as publish writes it."""
    images = json.loads(images)
    names = extensions().EXTENSIONS
    require(isinstance(images, dict) and extension in names and extension in images,
            "Provide a digest map for the published extension " + repr(extension))
    require(set(images) <= set(names), "The digest map names an unpublished extension")
    for name, platforms in images.items():
        require(isinstance(platforms, dict) and set(platforms) == set(ARCHITECTURES),
                "Provide both architectures for " + name)
        require(all(isinstance(digest, str) and DIGEST.fullmatch(digest) for digest in platforms.values()),
                "Image references must be immutable sha256 digests")
    return releases.repository(extension) + "@" + images[extension][architecture]


def check_artifacts(args):
    found = raw_captures(args.directory)
    for path in found:
        print("Raw capture in the artifact directory: " + path, file=sys.stderr)
    require(not found, "Raw captures must not be uploaded")


def stage_extension(args):
    parts = {str(path.relative_to(args.reports)): path.read_bytes()
             for path in sorted(args.reports.rglob("extension-report.json"))}
    report = validate_extension_reports([json.loads(part) for part in parts.values()], args.extension, args.architecture)
    if args.extension == "capture":
        require(not raw_captures(args.reports), "The report directory holds raw captures")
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
              "status": "staging", "targets": sorted(report["targets"]), "reports": {
                  name: {"sha256": hashlib.sha256(part).hexdigest(), "environment": json.loads(part).get("environment")}
                  for name, part in parts.items()}}
    if args.extension == "netem":
        result["selectors"] = sorted(report["selectors"])
    else:
        result["versions"] = checked.get("versions")
    result["gate"] = extensions().EXTENSIONS[args.extension]["gate"]
    save(args.output, result)
    with registry.local(args.output.parent / "registry"):
        (args.output.parent / "push-extension.log").write_text(stage_image(args.extension, entry))
    result.update(image=entry, status="passed")
    save(args.output, result)


def collect_extension_candidates(directory, revision, run_id, extension):
    """The candidates of one extension: one per architecture, each staged by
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


def admit(subject):
    """One subject of a publication: (variant, release) for exactly one base of
    one catalogued release, or (helper, None) for one helper."""
    variant, separator, release = subject.rpartition("-")
    if separator and variant in VARIANTS:
        try:
            releases.single(release)
        except ValueError as error:
            raise PublishError(str(error))
        require(variant in available_architectures(release), "The catalogue has no " + variant + " inputs for " + release)
        return variant, release
    require(subject in extensions().EXTENSIONS, "Neither <base>-<release> nor a helper: " + repr(subject))
    return subject, None


def destinations(tag):
    """A GHCR tag and the same tag on every other registry."""
    return [namespace + tag[len(releases.NAMESPACES[0]):] for namespace in releases.NAMESPACES]


def published_by_newer_run(tag, run_id):
    """Whether a later workflow run published the index that a tag names."""
    published = (raw_manifest(tag).get("annotations") or {}).get(RUN_ANNOTATION, "0")
    return int(published) > int(run_id)


def look_up(destination, digest, run_id, call):
    """The record of a destination before its upload: the index it names now.
    Only HTTP 404 is a missing tag; any other answer without a digest leaves
    the destination unknown, and fails it."""
    record = {"digest": digest, "upload": "not_run", "readback": "not_run", "public": "not_run", "status": "pending"}
    status, previous, _ = call(registry.anonymous, destination)
    require(status == 404 or status == 200 and DIGEST.fullmatch(previous or ""),
            "Cannot tell what " + destination + " names now (HTTP %d, digest %s)" % (status, previous))
    record["previous"] = previous if status == 200 else None
    record["superseded"] = bool(record["previous"] not in (None, digest)
                                and call(registry.registry_command, published_by_newer_run, destination, run_id))
    return record


def upload(record, source, destination, children, call):
    """Copy one index and its platform images by digest, unless the
    destination already names it, and verify what the registry serves."""
    if record["previous"] == record["digest"]:
        record["upload"] = "present"
    else:
        record["upload"] = "failed"
        call(registry.registry_command, run, ["docker", "buildx", "imagetools", "create", "--tag", destination,
                                              source + "@" + record["digest"]])
        record["upload"] = "passed"
    record["readback"] = "failed"
    index = call(registry.registry_command, manifest, destination)
    require(index.get("digest") == record["digest"], destination + " reads back as " + str(index.get("digest")))
    record["readback"] = "passed"
    record["public"] = "failed"
    registry.require_public(destination, record["digest"], children, call)
    record.update(public="passed", status="passed")


def attempt(destination, pacer, action):
    """Run one step of a destination. A failure is returned and never stops
    another destination."""
    name = destination.split("/", 1)[0]
    try:
        return action(lambda function, *args: pacer.call(name, lambda: function(*args))), None
    except registry.Exhausted as error:
        return None, {"status": "throttled", "error": str(error).strip()[-2000:]}
    except PublishError as error:
        return None, {"status": "failed", "error": str(error).strip()[-2000:]}


def publish(args):
    """Publish the staged images of one subject on every registry."""
    name, release = admit(args.subject)
    if release:
        filename, images = "candidate.json", "images"
        candidates = collect_candidates(args.candidates, args.revision, args.run_id, release, name)
        tags = {role: releases.role_tag(release, name, role) for role in active_roles(name)}
    else:
        filename, images = "extension-candidate.json", "image"
        candidates = collect_extension_candidates(args.candidates, args.revision, args.run_id, name)
        tags = {name: extension_tag(name)}
    platforms = {architecture: candidate[images] if release else {name: candidate[images]}
                 for (_, architecture), candidate in sorted(candidates.items())}
    digests = {image: {architecture: entries[image]["digest"] for architecture, entries in platforms.items()}
               for image in tags}
    result = {"status": "publishing", "subject": args.subject, "revision": args.revision, "run_id": args.run_id,
              "candidate_runs": {architecture: candidate["run_id"] for (_, architecture), candidate in candidates.items()},
              "images": digests, "destinations": {}}
    save(args.output, result)
    storage = args.output.parent / "registry"
    for path in sorted(args.candidates.rglob(filename)):
        shutil.copytree(path.parent / "registry", storage, dirs_exist_ok=True)
    with registry.local(storage):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(verify_image, [entry for entries in platforms.values() for entry in entries.values()]))
        publish_indexes(args, tags, digests, result)
    if args.github_output:
        with args.github_output.open("a") as output:
            output.write("images=" + json.dumps(digests, separators=(",", ":")) + "\n")


def publish_indexes(args, tags, digests, result):
    run_id, run_attempt = run_identity(args.run_id)
    pacer = registry.Pacer()
    records = result["destinations"]
    sources = {}
    for image, tag in tags.items():
        digest = registry.put_index(staged(image), digests[image], {
            "org.opencontainers.image.source": PROJECT_URL,
            "org.opencontainers.image.description": DESCRIPTIONS[image], RUN_ANNOTATION: run_id})
        for destination in destinations(tag):
            sources[destination] = image
            record, error = attempt(destination, pacer, lambda call: look_up(destination, digest, run_id, call))
            records[destination] = record or {"digest": digest, **error}
    save(args.output, result)
    # A repeated upload of an older run never replaces a newer publication.
    superseded = [destination for destination, record in records.items() if record.get("superseded")]
    require(not superseded, "A newer run has published " + ", ".join(superseded) + "; start a new publication instead")
    # A tag that cannot be read may be the only one that a newer run reached.
    # A first attempt still publishes to the other registry.
    unknown = [destination for destination, record in records.items() if "superseded" not in record]
    require(run_attempt == 1 or not unknown, "Cannot rule out a newer publication, re-run this job later: "
            + "; ".join(destination + ": " + records[destination]["error"] for destination in unknown))
    for destination, record in records.items():
        if record["status"] != "pending":
            continue
        image = sources[destination]
        _, error = attempt(destination, pacer, lambda call: upload(
            record, staged(image), destination, {("linux", a): d for a, d in digests[image].items()}, call))
        record.update(error or {})
        save(args.output, result)
        print(record["status"].capitalize() + ": " + destination + "@" + record["digest"], flush=True)
    failed = {destination: record["error"] for destination, record in records.items() if record["status"] != "passed"}
    result.update(status="incomplete" if failed else "passed", throttling=pacer.summary(),
                  finished_at=datetime.now(timezone.utc).isoformat())
    save(args.output, result)
    for destination, error in failed.items():
        print(destination + ": " + error, file=sys.stderr)
    require(not failed, "%d of %d tags were not published; re-run this job to upload them again"
            % (len(failed), len(records)))


def available_architectures(release):
    """The platforms each role index of a publication lists: its available cohorts."""
    return {variant: list(releases.architectures(release, variant))
            for variant in VARIANTS if releases.architectures(release, variant)}


def health(args):
    """Check the published role tags of the selected releases; an optional role
    is checked once a publication of its release has added it."""
    check_tags({releases.published_role(release, v, r): architectures
                for release in args.releases for v, architectures in releases.published_architectures(release).items()
                for r in releases.published_roles(release, v)})


def extension_health(args):
    """The same for every extension helper tag."""
    check_tags({extension_tag(extension): ARCHITECTURES for extension in extensions().EXTENSIONS})


def health_children(index, architectures):
    """Return one identified child per expected Linux platform, without collapsing duplicates."""
    require(isinstance(index, dict) and isinstance(index.get("manifests"), list),
            "expected an index with a manifests list")
    expected = "tag does not list exactly " + " and ".join("linux/" + a for a in architectures)
    children = {}
    for descriptor in index["manifests"]:
        require(isinstance(descriptor, dict) and isinstance(descriptor.get("platform"), dict),
                "expected a manifest descriptor with a platform")
        platform = descriptor["platform"]
        architecture = platform.get("architecture")
        require(platform.get("os") == "linux" and isinstance(architecture, str) and architecture in architectures,
                expected)
        key = ("linux", architecture)
        require(key not in children, "duplicate platform linux/" + architecture)
        digest = descriptor.get("digest")
        require(isinstance(digest, str) and DIGEST.fullmatch(digest),
                "missing or invalid digest for linux/" + architecture)
        children[key] = digest
    require(len(children) == len(architectures), expected)
    return children


def check_tags(architectures_by_tag):
    """Every tag is public, lists exactly its platforms, whose images are
    present, and names the same index on every registry."""
    problems = []
    checked = 0
    pacer = registry.Pacer()

    def paced(destination):
        return lambda function, *args: pacer.call(destination.split("/", 1)[0], lambda: function(*args))
    for tag, architectures in architectures_by_tag.items():
        try:
            status, digest, body = paced(tag)(registry.anonymous, tag, "GET")
            require(status == 200, "not publicly readable (HTTP %d)" % status)
            require(isinstance(digest, str) and DIGEST.fullmatch(digest), "missing or invalid index digest")
            children = health_children(json.loads(body), architectures)
        except (PublishError, ValueError) as error:
            problems.append(tag + ": " + str(error).splitlines()[0])
            continue
        for destination in destinations(tag):
            checked += 1
            try:
                registry.require_public(destination, digest, children, paced(destination))
            except PublishError as error:
                problems.append(str(error).splitlines()[0])
    for problem in problems:
        print(problem, file=sys.stderr)
    print("Published tags: %d checked, %d problems" % (checked, len(problems)))
    require(not problems, "Published tags are incomplete, not public or differ between the registries")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    stage_parser = commands.add_parser("stage", help="Keep the checked role images of one platform for publish")
    stage_parser.add_argument("--reports", type=Path, required=True,
                              help="Directory of the check-report.json files of every role")
    # One explicit release and base; no default.
    stage_parser.add_argument("--release", type=releases.single, required=True)
    stage_parser.add_argument("--variant", choices=VARIANTS, required=True)
    stage_helper = commands.add_parser("stage-extension", help="Keep a helper that passed its gate for publish")
    stage_helper.add_argument("--reports", type=Path, required=True,
                              help="Directory of the extension-report.json files of every check of the helper")
    stage_helper.add_argument("--extension", required=True)
    for command in (stage_parser, stage_helper):
        command.add_argument("--architecture", choices=ARCHITECTURES, required=True)
    publish_parser = commands.add_parser("publish", help="Publish the staged images of one subject")
    publish_parser.add_argument("--subject", required=True, help="exactly one <base>-<release> or one helper")
    publish_parser.add_argument("--candidates", type=Path, required=True)
    publish_parser.add_argument("--github-output", type=Path)
    for command in (stage_parser, stage_helper, publish_parser):
        command.add_argument("--revision", required=True)
        command.add_argument("--run-id", required=True)
        command.add_argument("--output", type=Path, required=True)
    health_parser = commands.add_parser("health", help="Check every published role tag on every registry")
    health_parser.add_argument("--release", dest="releases", action="append", choices=tuple(releases.published()))
    commands.add_parser("extension-health", help="Check every published helper tag on every registry")
    reference = commands.add_parser("published-reference", help="Print one platform of a published helper by digest")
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
    {"stage": stage, "stage-extension": stage_extension, "publish": publish}[args.command](args)


if __name__ == "__main__":
    try:
        main()
    except (PublishError, OSError, ValueError, KeyError) as error:
        print("Image publication failed: " + str(error), file=sys.stderr)
        sys.exit(1)
