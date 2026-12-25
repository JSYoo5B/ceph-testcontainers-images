"""The requirement check of a role image, and the functional scenarios.

check() decides whether an image is acceptable: it inspects the image for the
components its role requires. test() runs one functional scenario on real
clusters, after the requirement check of the images it uses.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import uuid

from check.functional import suite
from check.probe import runtime_script
from roles import contract

HERE = Path(__file__).resolve().parent

ROLES = contract.ROLES + tuple(contract.OPTIONAL_ROLES) + ("all",)
# Functional topologies: the baseline roles, the aggregate image, and the
# baseline roles with their MGRs run from the mgr-modules image instead.
TOPOLOGIES = ("mixed", "all", "mgr-modules")
VERSION = re.compile(r"ceph version (\S+) \(([^)]+)\)")
MGR_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# The longest that the requirement check of one image may run, in seconds.
PROBE_TIMEOUT = 120
# A record of a probe. Diagnostics of a check share the stream and need not end
# with a newline, so a record can start within a line.
RECORD = re.compile(r"(CHECK|FAILURE|VERSION|ROLES)\t(.*)")
# What a failed check of this kind says is missing.
MISSING = {"path": "command", "version": "command", "library-present": "library", "object-class": "object class library",
           "plugins": "OSD plugin group", "mgr-module": "MGR module"}
DIAGNOSIS = re.compile(r"No module named|cannot|not found|No such|undefined symbol|has no|dependency|[Ee]rror|failed|refused")


# The engine's report that the image has no shell to run the probe with. Other
# start errors, such as a foreign architecture, are not about the image's shell.
NO_SHELL = re.compile(r'exec:? "?(?:\S*/)?sh"?: .*(?:no such file or directory|not found)')


class CheckError(Exception):
    pass


def image_arguments(values):
    images = {}
    for value in values:
        role, separator, reference = value.partition("=")
        if not separator or role not in ROLES or not reference.strip() or reference.startswith("-"):
            raise CheckError("Expected ROLE=REF with role in " + ", ".join(ROLES))
        if role in images:
            raise CheckError("Duplicate image role: " + role)
        images[role] = reference
    return images


def runtime_sets(images, scenario):
    """The images of each topology that the supplied images can run."""
    result = {}
    required = contract.required([scenario])
    if set(images) - set(ROLES):
        raise CheckError("Unknown image role")
    if required.issubset(images):
        result["mixed"] = {role: images[role] for role in contract.ROLES if role in images}
        if "mgr-modules" in images:
            result["mgr-modules"] = dict(result["mixed"], **{"mgr-modules": images["mgr-modules"]})
    if "all" in images:
        result["all"] = {role: images["all"] for role in contract.ROLES}
    if not result:
        raise CheckError("The " + scenario + " scenario needs an all image or these roles: " + ", ".join(sorted(required)))
    return result


def run(command, **kwargs):
    result = subprocess.run(command, capture_output=True, text=True, timeout=120, **kwargs)
    if result.returncode:
        raise CheckError("Command failed: " + " ".join(command) + "\n" + result.stdout + result.stderr)
    return result.stdout


def image_metadata(command):
    data = json.loads(run(command))
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise CheckError("Docker inspection returned no image metadata")
    metadata = data[0]
    if any(not isinstance(metadata.get(key), str) for key in ("Id", "Os", "Architecture")):
        raise CheckError("Docker inspection lacks image identity/platform")
    return metadata


def inspect_image(reference, platform):
    # Resolve the tag once to a runnable local ID. Containerd's platform inspect
    # may return a child manifest ID that Docker cannot create by ID directly.
    command = ["docker", "image", "inspect", reference]
    original = image_metadata(command)
    identity = original.get("Id", "")
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", identity):
        raise CheckError("Docker inspection did not return an immutable image ID")
    metadata = original
    if platform:
        try:
            metadata = image_metadata(["docker", "image", "inspect", "--platform", platform, identity])
        except CheckError as error:
            # Docker 28's classic image store exposes only the loaded platform
            # and has no inspect --platform option. Still enforce its platform.
            if "unknown flag: --platform" not in str(error):
                raise
    actual = metadata["Os"] + "/" + metadata["Architecture"]
    if actual not in ("linux/arm64", "linux/amd64") or (platform and actual != platform):
        raise CheckError("Unsupported or mismatched image platform: " + actual)
    return {"reference": reference, "image_id": identity, "platform_image_id": metadata["Id"], "platform": actual,
            "default_platform": original["Os"] + "/" + original["Architecture"],
            "repo_digests": metadata.get("RepoDigests", []),
            "runtime_env": (metadata.get("Config") or {}).get("Env", [])}


def records(output):
    """The records of a probe, each with the diagnostics printed before it."""
    diagnostics = []
    for line in output.splitlines():
        match = RECORD.search(line)
        text = line[:match.start()] if match else line
        if text.strip():
            diagnostics.append(text.strip())
        if match:
            yield match[1], match[2].split("\t", 1), diagnostics
            diagnostics = []


def diagnosis(lines):
    """The part of a failed check's output that names the cause."""
    if any(line.startswith("Traceback") for line in lines):
        return lines[-1]
    return "; ".join([line for line in lines if DIAGNOSIS.search(line)][:3] or lines[-1:])


def parse_checks(output):
    """The checks of a probe and its version lines. A failed check carries its
    failure kind, its diagnosis and, where the probe states them, its roles."""
    checks, versions, failures, roles = [], {}, {}, None
    for kind, fields, diagnostics in records(output):
        if kind == "ROLES":
            roles = fields[0]
        elif len(fields) != 2:
            continue
        elif kind == "CHECK":
            item = {"name": fields[1], "status": fields[0]}
            if item["status"] != "passed":
                item.update({"detail": diagnosis(diagnostics)} if diagnostics else {}, **({"roles": roles} if roles else {}))
            checks.append(item)
        elif kind == "FAILURE":
            failures[fields[1]] = fields[0]
        else:
            versions[fields[0]] = fields[1]
    for item in checks:
        if item["status"] != "passed":
            item.update(failure_stage="quick:" + item["name"],
                        failure_kind=failures.get(item["name"], "quick_failure"))
    return checks, versions


def result_line(item, role=None):
    """One requirement for a reader: what was checked, and what is missing."""
    if item["status"] == "passed":
        return "PASS  " + item["name"]
    prefix, _, subject = item["name"].partition(":")
    kind = item.get("failure_kind", "quick_failure")
    reason = (MISSING[prefix] + " " + subject + " is missing" if kind.startswith("missing_") and prefix in MISSING
              else kind.replace("_", " "))
    needed = item.get("roles") if role == "all" else role
    detail = item.get("detail") or item.get("error")
    return ("FAIL  " + item["name"] + ": " + reason + (", needed by " + needed if needed else "")
            + (" (" + detail + ")" if detail else ""))


def start_failure(result):
    """Why a probe container ended without any check, and the kind of failure,
    or None. The probe cannot report the absence of the shell that runs it."""
    if not result.returncode or any(kind == "CHECK" for kind, _, _ in records(result.stdout)):
        return None
    reason = " ".join(result.stderr.split())[:500] or "no error output"
    if NO_SHELL.search(reason):
        return "command sh is missing, so the probe cannot run: " + reason, "missing_file"
    return "The probe did not start (exit %d): %s" % (result.returncode, reason), "checker_failure"


def parse_probe(output):
    checks, lines = parse_checks(output)
    versions = {}
    for binary, line in lines.items():
        match = VERSION.search(line)
        if not match:
            raise CheckError("Unrecognized Ceph version: " + binary + " " + line)
        versions[binary] = {"release": match[1], "commit": match[2], "output": line}
    if not checks or (not versions and all(check["status"] == "passed" for check in checks)):
        raise CheckError("Runtime probe returned no checks or versions")
    if len({(version["release"], version["commit"]) for version in versions.values()}) > 1:
        raise CheckError("Ceph binaries within one image have different release/commit values")
    return checks, versions


def probe_image(role, image, mgr_modules, output):
    container = "ceph-image-check-" + uuid.uuid4().hex
    # Only the mgr-modules role takes requested modules beyond its baseline.
    requested = list(mgr_modules) if role == "mgr-modules" else []
    if role == "mgr-modules":
        image["requested_mgr_modules"] = requested
    try:
        run(["docker", "create", "--name", container, "--pull=never", "--network=none", "--user=0:0", "--interactive",
             "--hostname=ceph-image-check", "--add-host=ceph-image-check:127.0.0.1",
             "--platform", image["platform"], "--entrypoint=/bin/sh", image["image_id"], "-s", "--", role]
            + requested)
        result = subprocess.run(["docker", "start", "--attach", "--interactive", container],
                                input=runtime_script(), capture_output=True,
                                text=True, errors="backslashreplace", timeout=PROBE_TIMEOUT)
        log = output / (role + ".log")
        log.write_text(result.stdout + result.stderr)
        stopped = start_failure(result)
        if stopped:
            image["failure_kind"] = stopped[1]
            raise CheckError(stopped[0])
        # Preserve all failed check names even if no binary could report a version.
        checks, versions = parse_probe(result.stdout)
        image.update({"checks": checks, "versions": versions, "log": log.name,
                      "status": "passed" if result.returncode == 0 and
                      all(check["status"] == "passed" for check in checks) else "failed"})
        image["exit_code"] = result.returncode
        if "COMPLETE\t" + role not in result.stdout.splitlines():
            image.update({"status": "failed", "error": "Runtime probe did not finish all checks"})
        elif image["status"] == "failed" and all(check["status"] == "passed" for check in checks):
            image["error"] = "The check failed outside a named requirement; see " + log.name
    except subprocess.TimeoutExpired as error:
        image.update({"status": "failed", "error": "Runtime probe timed out",
                      "failure_stage": "quick-probe", "failure_kind": "timeout"})
        (output / (role + ".log")).write_bytes((error.stdout or b"") + (error.stderr or b""))
        raise CheckError("Runtime probe timed out: " + role) from error
    except CheckError as error:
        image.update({"status": "failed", "error": str(error), "log": role + ".log", "failure_stage": "quick-probe",
                      "failure_kind": image.get("failure_kind", "checker_failure")})
        raise
    finally:
        # No mounts or shared state. Remove even after a killed Docker client.
        try:
            run(["docker", "rm", "--force", container])
            image["cleanup"] = {"status": "passed", "container": container}
        except CheckError as error:
            if "No such container" not in str(error):
                image["cleanup"] = {"status": "failed", "container": container, "error": str(error)}
                image["status"] = "failed"
                raise
            image["cleanup"] = {"status": "passed", "container": container, "already_absent": True}


def functional_sha256():
    digest = hashlib.sha256()
    for path in sorted((HERE / "functional").rglob("*.py")):
        if "tests" not in path.parts:
            digest.update(path.relative_to(HERE).as_posix().encode() + b"\0" + path.read_bytes())
    digest.update(Path(contract.__file__).read_bytes())
    return digest.hexdigest()


def scenarios(name, images, output, scenario):
    results = suite.run(images, [scenario], output / ("scenarios-" + name),
                        log=lambda line: print("  " + line, flush=True))
    failed = [scenario for scenario, result in results.items() if result["status"] != "passed"]
    status = "failed" if failed else "passed"
    return {"status": status, "images": images, "scenarios": results, "failed": failed}


def save(output, report):
    (output / "check-report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


def check(role, image, platform=None, mgr_modules=(), output=None):
    """Whether a local image meets the requirements of a role."""
    invalid = [name for name in mgr_modules if not MGR_MODULE.fullmatch(name)]
    if invalid:
        raise CheckError("Invalid MGR module name: " + ", ".join(invalid))
    if mgr_modules and role != "mgr-modules":
        raise CheckError("Only the mgr-modules role takes further MGR modules")
    return run_checks(image_arguments([role + "=" + image]), platform, sorted(set(mgr_modules)), None, output)


def test(scenario, images, platform=None, output=None):
    """Run one scenario on role=image references, with every topology they form."""
    return run_checks(image_arguments(images), platform, [], scenario, output)


def run_checks(references, platform, mgr_modules, scenario, output):
    sets = runtime_sets(references, scenario) if scenario else {}
    if not shutil.which("docker"):
        raise CheckError("Docker CLI must be installed")
    output = (output or Path("artifacts") / ("image-check-" + uuid.uuid4().hex)).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise CheckError("Output directory must be empty: " + str(output))
    report = {"schema": 4, "level": "functional" if scenario else "quick", "requested_scenario": scenario,
              "requested_topologies": sorted(sets),
              "requested_mgr_modules": mgr_modules,
              "started_at": datetime.now(timezone.utc).isoformat(), "status": "running",
              "preflight": "running", "scenarios": "pending" if sets else "not_requested",
              "images": {}, "functional": {}, "contract": "roles",
              "contract_sha256": hashlib.sha256(runtime_script().encode()).hexdigest(),
              "functional_sha256": functional_sha256(),
              "checker_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    save(output, report)
    try:
        # Resolve every input before starting any checks, so tags cannot drift.
        resolved = {}
        for role, reference in references.items():
            if reference not in resolved:
                resolved[reference] = inspect_image(reference, platform)
            report["images"][role] = dict(resolved[reference])
        platforms = {image["platform"] for image in report["images"].values()}
        if len(platforms) != 1:
            raise CheckError("All supplied images must target the same platform")
        if sets and any(image.get("default_platform", image["platform"]) != image["platform"]
                        for image in report["images"].values()):
            raise CheckError("Containers use the local default platform; prepare a single-platform image for a scenario")
        for role, image in report["images"].items():
            print("Checking " + role + ": " + image["reference"], flush=True)
            probe_image(role, image, mgr_modules, output)
            save(output, report)
            # A scenario repeats the requirement check; only its failures matter.
            for item in image.get("checks", []):
                if not scenario or item["status"] != "passed":
                    print(result_line(item, role), flush=True)
            if "error" in image:
                print("FAIL  " + image["error"], flush=True)
        failed = [role for role, image in report["images"].items() if image["status"] != "passed"]
        if failed:
            raise CheckError("Requirements not met: " + ", ".join(failed))
        releases = {version["release"] for image in report["images"].values() for version in image["versions"].values()}
        if len(releases) != 1:
            raise CheckError("Supplied images have different Ceph releases")
        report["preflight"] = "passed"
        for name, selected in sets.items():
            identities = {role: report["images"]["all" if name == "all" else role]["image_id"] for role in selected}
            report["scenarios"] = "running"
            report["functional"][name] = {"status": "running"}
            save(output, report)
            print("Running " + scenario + ": " + name, flush=True)
            report["functional"][name] = scenarios(name, identities, output, scenario)
            save(output, report)
        if sets:
            failed = [name for name, result in report["functional"].items() if result["status"] != "passed"]
            if failed:
                report["scenarios"] = "failed"
                raise CheckError("The " + scenario + " scenario failed for: " + ", ".join(failed))
            report["scenarios"] = "passed"
        report["status"] = "passed"
    except (CheckError, suite.ClusterError, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        report["status"] = "failed"
        report["error"] = str(error) or type(error).__name__
        if report["preflight"] == "running":
            report["preflight"] = "failed"
        if report["scenarios"] in ("pending", "running"):
            report["scenarios"] = "failed" if report["scenarios"] == "running" else "not_run"
        for result in report["functional"].values():
            if result["status"] == "running":
                result["status"] = "failed"
    finally:
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        save(output, report)
        print("Report: " + str(output / "check-report.json"), flush=True)
        subject = scenario or ", ".join(role + " " + reference for role, reference in references.items())
        print(("PASSED: " + subject) if report["status"] == "passed"
              else "FAILED: " + subject + ": " + report.get("error", "interrupted"), flush=True)
    return 0 if report["status"] == "passed" else 1
