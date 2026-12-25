"""Build the five baseline roles and the all image from official or distribution images.
The official source also supplies the optional mgr-modules role.

Only Docker and Python 3.9+ are required on the host. After the source pull,
package inspection and assembly run offline inside the source image.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unicodedata
import uuid

from check.probe import runtime_script
from roles import ceph_license, contract

ROLES = contract.ROLES + ("all",)
MGR_MODULES_LABEL = "io.ceph-testcontainers.mgr-modules"
# The packaged modules that cannot run in the source image either.
MGR_MODULES_CANNOT_RUN_LABEL = "io.ceph-testcontainers.mgr-modules-source-cannot-run"
MGR_MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
HERE = Path(__file__).resolve().parent
PROJECT_URL = "https://github.com/JSYoo5B/ceph-testcontainers-images"
NOTICE = "/usr/share/ceph-testcontainers/SOURCES.txt"
PROJECT = HERE.parent
# The official arm64 builds of these releases crash in tcmalloc's default
# stack unwinder; frame-pointer unwinding avoids it. The amd64 daemons need
# the default.
FRAME_POINTER_UNWINDING = ("18.2.4", "18.2.5", "18.2.6", "18.2.7", "18.2.8")
BACKENDS = {"apk": "apk", "dpkg": "deb", "rpm": "rpm"}
# What the extraction needs to know about a source image, one fact per line.
DESCRIBE = """for kind in apk dpkg rpm; do
    if command -v "$kind" > /dev/null; then echo "packages $kind"; break; fi
done
. /etc/os-release
echo "system $ID $VERSION_ID"
echo "ceph $(ceph --version)"
for path in %s; do
    if [ -f "$path" ]; then echo "license $path"; fi
done
if [ -f /usr/share/ceph-testcontainers/supplied.json ]; then echo "own yes"; fi
""" % " ".join(ceph_license.CANDIDATES)


class BuildError(RuntimeError):
    pass


def run(args, log=None, stdin=None, capture=False, env=None, cwd=None):
    """Never interpolate image names or paths into a host shell."""
    if capture:
        result = subprocess.run(args, check=False, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, cwd=cwd)
        if result.returncode:
            raise BuildError("Command failed: " + " ".join(args) + "\n" + result.stderr.strip())
        return result.stdout.strip()
    with open(log, "w") if log else tempfile.TemporaryFile(mode="w+") as output:
        with open(stdin, "rb") if stdin else tempfile.TemporaryFile() as input_file:
            with subprocess.Popen(args, stdin=input_file, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, errors="replace",
                                  env=env, cwd=cwd) as proc:
                try:
                    for line in proc.stdout:
                        print(line, end="", flush=True)
                        output.write(line)
                    code = proc.wait()
                except BaseException:
                    proc.terminate()
                    try:
                        proc.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                    raise
            if code:
                raise BuildError("Command failed (%d): %s; log: %s" % (code, " ".join(args), log))
    return ""


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def inspect_image(image, platform=None):
    original = json.loads(run(["docker", "image", "inspect", image], capture=True))[0]
    inspected = original
    if platform:
        try:
            inspected = json.loads(run(["docker", "image", "inspect", "--platform", platform,
                                         original["Id"]], capture=True))[0]
        except BuildError as error:
            if "unknown flag: --platform" not in str(error):
                raise
        actual = inspected["Os"] + "/" + inspected["Architecture"]
        if actual != platform:
            raise BuildError("Image platform differs from requested platform: " + actual)
    return inspected


def local_image(image, platform, log):
    """The metadata of a source image, which is pulled when the engine does
    not have it for the platform."""
    try:
        return inspect_image(image, platform)
    except BuildError:
        run(["docker", "pull", *(["--platform", platform] if platform else []), image], log=log)
        return inspect_image(image, platform)


def describe_source(image, platform):
    """The package format, base system, Ceph version and license state of a
    source image, as the image itself reports them."""
    lines = run(["docker", "run", "--rm", "--network=none", "--platform", platform, "--entrypoint", "/bin/sh",
                 image, "-c", DESCRIBE], capture=True).splitlines()
    facts = dict(line.split(" ", 1) for line in lines if " " in line)
    version = re.match(r"ceph version (\S+)", facts.get("ceph", ""))
    if facts.get("packages") not in BACKENDS or not version:
        raise BuildError("The source image must hold an installed Ceph with its rpm, deb or apk package database")
    backend = BACKENDS[facts["packages"]]
    name, _, number = facts.get("system", "").partition(" ")
    # The official image is the only rpm source.
    base = "official" if backend == "rpm" else name + ".".join(number.split(".")[:2])
    return {"backend": backend, "base": base, "ceph_version": facts["ceph"], "release": version[1],
            "has_license": "license" in facts, "own": "own" in facts}


def archive_path(value, prefix):
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or len(path.parts) != 2:
        raise BuildError("Invalid archive path in assembly plan: " + value)
    if path.parts[0] != prefix or path.suffix != ".tar":
        raise BuildError("Invalid archive path in assembly plan: " + value)
    return path.as_posix()


def validate_runtime_env_entry(name, value):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise BuildError("Invalid runtime environment name: " + str(name))
    if not isinstance(value, str) or any(unicodedata.category(char) in ("Cc", "Cf", "Cs") or
                                         char in "\u2028\u2029" for char in value):
        raise BuildError("Runtime environment values cannot contain control characters: " + name)


def runtime_env_lines(supplied):
    lines = []
    for name, value in supplied.items():
        validate_runtime_env_entry(name, value)
        # Dockerfile ENV has its own lexer/variable expansion, not JSON string
        # semantics. Escape backslash first, then quote and dollar explicitly.
        encoded = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
        lines.append('ENV ' + name + '="' + encoded + '"')
    return lines


def check_runtime_env(image, supplied):
    if not supplied:
        return {}
    config = image.get("Config")
    entries = config.get("Env") if isinstance(config, dict) else None
    if not isinstance(entries, list):
        raise BuildError("Built image has no inspectable runtime environment")
    observed = {}
    for entry in entries:
        if not isinstance(entry, str):
            raise BuildError("Malformed built image runtime environment")
        name, separator, value = entry.partition("=")
        if name in supplied:
            if not separator or name in observed:
                raise BuildError("Ambiguous built image runtime environment: " + name)
            observed[name] = value
    for name, expected in supplied.items():
        if name not in observed or observed[name] != expected:
            raise BuildError("Built image runtime environment differs from requested value: " + name)
    return observed


def plan_roles(plan):
    """The image targets of an assembly plan: the baseline roles, the optional
    roles the plan built, then all."""
    known = contract.ROLES + tuple(contract.OPTIONAL_ROLES)
    built = tuple(role for role in known if role in plan["roles"])
    if set(plan["roles"]) != set(built) | {"all"} or not set(contract.ROLES) <= set(built):
        raise BuildError("Assembly plan roles differ from the role contract")
    return built + ("all",)


def mgr_modules(plan, role):
    """The MGR module inventory a role's image carries, or None."""
    modules = plan["roles"][role].get("mgr_modules")
    if modules is None:
        return None
    if not modules or any(not isinstance(m, str) or not MGR_MODULE_NAME.fullmatch(m) for m in modules):
        raise BuildError("Invalid MGR module inventory for role " + role)
    return sorted(modules)


def source_cannot_run(plan, role):
    """The packaged modules of a role that cannot run in the source image, by
    the reason the source gives; None for a role without an inventory."""
    modules = mgr_modules(plan, role)
    if modules is None:
        return None
    cannot = plan["roles"][role].get("mgr_modules_source_cannot_run")
    if not isinstance(cannot, dict) or not set(cannot) <= set(modules) or set(cannot) == set(modules) \
            or any(not isinstance(reason, str) or not reason for reason in cannot.values()):
        raise BuildError("Invalid source cannot-run MGR modules for role " + role)
    return dict(sorted(cannot.items()))


def checked_mgr_modules(plan, role):
    """The packaged modules the requirement check of a role must require: every
    module that can run in the source image."""
    cannot = source_cannot_run(plan, role)
    return None if cannot is None else [m for m in mgr_modules(plan, role) if m not in cannot]


def probe_source_mgr_modules(image, platform, modules, log):
    """Run the requirement probe of the mgr-modules role in the source image
    with every packaged module requested, and return {module: reason} for the
    modules that cannot run there. The extraction keeps a module as the
    source ships it, so a module that cannot run in the source is recorded,
    not checked; every other check, including each such module's files and
    import closure, must pass in the source.

    A module is recorded only when the completed probe reports its own
    can_run() refusal: its mgr-module-run check failed as a loading_failure
    with exactly one "cannot run" reason. Every other outcome fails the build:
    a probe that timed out, exited other than 0 or 1, or did not finish; a
    module without a run result; a run check that timed out or was
    inconclusive (timeout, checker_failure); a module that failed to load;
    and a reason that does not match its check."""
    container = "ceph-roles-source-probe-" + uuid.uuid4().hex
    command = ["docker", "run", "--rm", "--name", container, "--pull=never", "--network=none",
               "--user=0:0", "--interactive", "--hostname=ceph-image-check",
               "--add-host=ceph-image-check:127.0.0.1", "--platform", platform,
               "--entrypoint=/bin/sh", image, "-s", "--", "mgr-modules", *modules]
    try:
        result = subprocess.run(command, input=runtime_script(),
                                capture_output=True, text=True, errors="backslashreplace", timeout=1800)
    except subprocess.TimeoutExpired as error:
        subprocess.run(["docker", "rm", "--force", container], capture_output=True)
        raise BuildError("The source MGR module probe timed out") from error
    log.write_text(result.stdout + result.stderr)
    lines = result.stdout.splitlines()
    if result.returncode not in (0, 1) or "COMPLETE\tmgr-modules" not in lines:
        raise BuildError("The source MGR module probe did not finish (exit %d); log: %s"
                         % (result.returncode, log))
    checks, kinds, reasons = {}, {}, {}
    for line in lines:
        fields = line.split("\t")
        if len(fields) == 3 and fields[0] == "CHECK":
            checks[fields[2]] = fields[1]
        elif len(fields) == 3 and fields[0] == "FAILURE":
            kinds[fields[2]] = fields[1]
        match = re.fullmatch(r"MGR module (\S+) cannot run: (.+)", line)
        if match:
            reasons.setdefault(match[1], []).append(match[2])
    # The probe runs a module only after its files and import closure pass.
    unreported = sorted(m for m in modules if checks.get("mgr-module-run:" + m) not in ("passed", "failed")
                        and checks.get("mgr-module:" + m) == "passed" and checks.get("mgr-module-load:" + m) == "passed")
    inconclusive = sorted(name for name, status in checks.items() if status == "failed" and
                          name.startswith("mgr-module-run:") and kinds.get(name) != "loading_failure")
    if unreported or inconclusive:
        raise BuildError("The source MGR module probe is inconclusive for " +
                         ", ".join(["no run result: " + m for m in unreported] + inconclusive) + "; log: " + str(log))
    failed = sorted(name for name, status in checks.items() if status != "passed")
    cannot = {name.split(":", 1)[1] for name in failed if name.startswith("mgr-module-run:")}
    refused = {m for m in cannot if m in modules and len(reasons.get(m, ())) == 1}
    other = sorted(name for name in failed if name.split(":", 1)[-1] not in refused or
                   not name.startswith("mgr-module-run:"))
    if other or set(reasons) != refused or bool(failed) != bool(result.returncode):
        raise BuildError("The source image fails the mgr-modules requirement check beyond modules that "
                         "refuse to run: " + (", ".join(other) or "the reported reasons and exit status "
                         "disagree with the checks") + "; log: " + str(log))
    return {name: reasons[name][0] for name in sorted(refused)}


def dockerfile(plan, runtime_env=None, roles=None):
    """Reuse identical independent tar layers across every target, including all."""
    groups = plan["groups"]
    ordered = plan["ordered_groups"]
    if not ordered or ordered[0] != "common" or set(ordered) != set(groups):
        raise BuildError("Assembly plan must start with a single common group")
    for name in ordered:
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
            raise BuildError("Invalid group name: " + name)
    common_tar = archive_path(groups["common"]["archive"], "groups")
    lines = [
        "# Generated by roles/extract.py; input paths are Linux-created tar archives.",
        "FROM scratch AS common",
        "ADD --link %s /" % common_tar,
        'ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8',
        'CMD ["/bin/bash"]',
        "LABEL org.opencontainers.image.base.name=" + json.dumps(plan["source_image"]),
        "LABEL org.opencontainers.image.source=" + json.dumps(PROJECT_URL),
        "LABEL org.opencontainers.image.description=" + json.dumps(
            "Ceph role image extracted from the official image; packages keep their own licenses, "
            "see " + NOTICE + " for licenses and corresponding source"),
        "LABEL io.ceph-testcontainers.source-notice=" + json.dumps(NOTICE),
    ]
    lines += runtime_env_lines(runtime_env or {})
    for role in roles or plan_roles(plan):
        selected = plan["roles"][role]["groups"]
        if selected != [group for group in ordered if group in selected] or selected[0] != "common":
            raise BuildError("Invalid group ordering for role " + role)
        lines += ["", "FROM common AS " + role]
        for group in selected[1:]:
            lines.append("ADD --link %s /" % archive_path(groups[group]["archive"], "groups"))
        lines.append("ADD --link %s /" % archive_path(plan["roles"][role]["manifest_archive"], "manifests"))
        lines += [
            "LABEL org.opencontainers.image.title=" + json.dumps("Ceph testcontainers " + role),
            "LABEL org.opencontainers.image.version=" + json.dumps(plan["ceph_version"]),
            "LABEL io.ceph-testcontainers.role=" + json.dumps(role),
        ]
        modules = mgr_modules(plan, role)
        if modules is not None:
            # The packaged inventory, which the publication gate requires the
            # image requirement check to have requested.
            lines.append("LABEL " + MGR_MODULES_LABEL + "=" + json.dumps(" ".join(modules)))
            # The packaged modules that the check does not require because
            # they cannot run in the source image either.
            lines.append("LABEL " + MGR_MODULES_CANNOT_RUN_LABEL + "=" +
                         json.dumps(" ".join(source_cannot_run(plan, role))))
    return "\n".join(lines) + "\n"


def check_layers(plan, images):
    by_group = {}
    uses = {}
    for role in images:
        selected = plan["roles"][role]["groups"]
        layers = images[role]["rootfs_diff_ids"]
        if len(layers) != len(selected) + 1:
            raise BuildError("Unexpected filesystem layer count for " + role)
        for group, diff_id in zip(selected, layers):
            if group in by_group and by_group[group] != diff_id:
                raise BuildError("Common payload layer was not reused: " + group)
            by_group[group] = diff_id
        for diff_id in layers:
            uses.setdefault(diff_id, []).append(role)
    return {
        "group_diff_ids": by_group,
        "diff_id_roles": uses,
        "unique_diff_id_count": len(uses),
        "shared_payload_group_count": sum(len(g["members"]) > 1 for g in plan["groups"].values()),
        "note": "DiffID verifies identical unpacked layer content; local snapshot usage and registry transfer are not measured",
    }


def inspect_source(args, output, report):
    run(["docker", "version"], log=output / "docker-version.log")
    run(["docker", "buildx", "version"], log=output / "buildx-version.log")
    source = local_image(args.source_image, args.platform, output / "source-pull.log")
    immutable = args.source_image if "@sha256:" in args.source_image else next(iter(source.get("RepoDigests", [])), source["Id"])
    platform = args.platform or "linux/" + source["Architecture"]
    if source["Os"] != "linux":
        raise BuildError("The source must be a Linux Ceph image")
    report["source"] = {"resolved_image": immutable, "image_id": source["Id"], "platform": platform,
                        "architecture": source["Architecture"], "local_size_bytes": source["Size"]}
    save_json(output / "source-image.json", source)
    facts = describe_source(immutable, platform)
    report["source"].update(facts)
    if facts["backend"] == "rpm" and source["Architecture"] == "arm64" and facts["release"] in FRAME_POINTER_UNWINDING:
        args.runtime_env["TCMALLOC_STACKTRACE_METHOD"] = "generic_fp"
    # A source without Ceph's COPYING gets it only for a verified build.
    if not facts["has_license"]:
        report["ceph_license"], _ = ceph_license.load_record(facts["release"], facts["ceph_version"], HERE)
    save_json(output / "build-report.json", report)
    return source


@contextmanager
def assembly_container(create, report):
    # A failed create may have reached the daemon without returning its ID.
    container = "ceph-roles-" + uuid.uuid4().hex
    try:
        identity = run([*create[:2], "--name", container, *create[2:]], capture=True)
        container = identity or container
        yield container
        run(["docker", "rm", container])
    except BaseException:
        try:
            run(["docker", "rm", "-f", container], capture=True)
        except (BuildError, OSError) as cleanup:
            report["assembly_container_cleanup_error"] = str(cleanup)
        raise


def prepare_plan(args, context, output, report):
    source = report["source"]
    immutable = source["resolved_image"]
    plan = json.loads((context / "plan.json").read_text())
    if plan["source_image"] != immutable or plan["oci_architecture"] != source["architecture"]:
        raise BuildError("Assembly source/architecture differs from the inspected source image")
    # Roles of a user's own Ceph never take the name of the released ones.
    name = args.output_name or "ceph-testcontainers:" + source["base"] + "-" + re.sub(
        r"[^\w.-]", "-", source["release"]) + ("-own" if source["own"] else "")
    repository, _, tag = name.rpartition(":")
    if not repository or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}", tag):
        raise BuildError("The output name must be REPOSITORY:TAG, not " + repr(name))
    roles = plan_roles(plan)
    if args.role:
        if args.role not in roles:
            raise BuildError("This source image has no role " + args.role + "; choose from " + ", ".join(roles))
        roles = (args.role,)
    tags = {}
    for role in roles:
        suffix = tag + "-" + role
        if len(suffix) > 128:
            raise BuildError("Output tag exceeds 128 characters for " + role)
        tags[role] = repository + ":" + suffix
    report.update({"ceph_version": plan["ceph_version"], "tags": tags})
    save_json(output / "plan.json", plan)
    return plan, tags


def assemble(args, work, context, output, report):
    source = report["source"]
    immutable = source["resolved_image"]
    platform = source["platform"]
    license_record = report.get("ceph_license")
    scripts = work / "ceph-roles"
    scripts.mkdir()
    for name in ("assemble.py", "analyze.py", "package_roles.py", "runtime.py", "contract.py", "backend.py", "ceph_license.py"):
        shutil.copy2(HERE / name, scripts / name)
    if license_record is not None:
        save_json(scripts / "ceph-licenses.json", {"schema": 1, "releases": {
            source["release"]: license_record}})
        (scripts / "licenses").mkdir()
        shutil.copy2(HERE / license_record["asset"], scripts / license_record["asset"])
    create = ["docker", "create", "--network=none", "--platform", platform,
              "--label", "io.ceph-testcontainers.role-build=" + report["started_at_utc"],
              "-e", "SOURCE_IMAGE=" + immutable, "-e", "SOURCE_IMAGE_ID=" + source["image_id"]]
    create += ["-e", "PACKAGE_BACKEND=" + source["backend"]]
    if license_record is not None:
        create += ["-e", "RESTORE_CEPH_LICENSE=" + source["release"]]
    create += ["--entrypoint", "python3", immutable, "/tmp/ceph-roles/runtime.py"]
    with assembly_container(create, report) as container_id:
        run(["docker", "cp", str(scripts), container_id + ":/tmp/ceph-roles"], log=output / "source-copy.log")
        print("Assembling package closures and shared file groups...", flush=True)
        run(["docker", "start", "-a", container_id], log=output / "assembly.log")
        exit_code = run(["docker", "inspect", "--format", "{{.State.ExitCode}}", container_id], capture=True)
        if exit_code != "0":
            raise BuildError("Source assembly failed with exit code " + exit_code)
        run(["docker", "cp", container_id + ":/role-output/plan.json", str(context / "plan.json")])
        plan, tags = prepare_plan(args, context, output, report)
        archives = {archive_path(plan["groups"][name]["archive"], "groups")
                    for role in tags for name in plan["roles"][role]["groups"]}
        archives.update(archive_path(plan["roles"][role]["manifest_archive"], "manifests") for role in tags)
        for archive in sorted(archives):
            target = context / archive
            target.parent.mkdir(exist_ok=True)
            run(["docker", "cp", container_id + ":/role-output/" + archive, str(target)])
    return plan, tags


def prepare_context(args, source, plan, context, output, report):
    immutable = report["source"]["resolved_image"]
    platform = report["source"]["platform"]
    modules = mgr_modules(plan, "mgr-modules") if "mgr-modules" in report["tags"] else None
    if modules is not None:
        print("Probing the packaged MGR modules in the source image...", flush=True)
        cannot = probe_source_mgr_modules(immutable, platform, modules, output / "source-mgr-modules.log")
        plan["roles"]["mgr-modules"]["mgr_modules_source_cannot_run"] = cannot
        report["mgr_modules_source_cannot_run"] = cannot
        save_json(output / "plan.json", plan)
        save_json(output / "build-report.json", report)
    # The Ceph runtime environment of a distribution source stays with it.
    for entry in source.get("Config", {}).get("Env", []):
        name, sep, value = entry.partition("=")
        if sep and name in ("CEPH_ARGS", "TCMALLOC_STACKTRACE_METHOD"):
            args.runtime_env.setdefault(name, value)
    if args.runtime_env:
        report["checks"]["runtime_env"] = "pending"
    generated = dockerfile(plan, args.runtime_env, tuple(report["tags"]))
    (context / "Dockerfile").write_text(generated)
    (output / "Dockerfile.generated").write_text(generated)


def build_roles(args, plan, tags, context, output, report):
    platform = report["source"]["platform"]
    report["images"] = {}
    if args.runtime_env:
        report["checks"]["runtime_env"] = "running"
    for role in tags:
        print("Building " + tags[role], flush=True)
        run(["docker", "buildx", "build", "--load", "--network=none", "--platform", platform,
             "--provenance=false", "--target", role, "-t", tags[role], str(context)], log=output / ("build-" + role + ".log"))
        built = inspect_image(tags[role], platform)
        observed_runtime_env = check_runtime_env(built, args.runtime_env)
        report["images"][role] = {"tag": tags[role], "image_id": built["Id"], "architecture": built["Architecture"],
                                   "local_size_bytes": built["Size"], "rootfs_diff_ids": built["RootFS"]["Layers"],
                                   "runtime_env": observed_runtime_env,
                                   "logical_regular_file_bytes": plan["roles"][role]["logical_regular_file_bytes"]}
        save_json(output / "build-report.json", report)
    if args.runtime_env:
        report["checks"]["runtime_env"] = "passed"
    report["layer_sharing"] = check_layers(plan, report["images"])


def size_lines(report):
    """The size of each role image next to that of its source image."""
    source = report["source"]["local_size_bytes"]
    sizes = [("source", source), *((role, image["local_size_bytes"]) for role, image in report["images"].items())]
    return ["%-12s %8.1f MB %5.1f%%" % (name, size / 1e6, 100 * size / source) for name, size in sizes]


def verify_roles(tags, output, report):
    report["checks"]["smoke"] = "running"
    save_json(output / "build-report.json", report)
    for role in tags:
        print("Smoke testing " + role, flush=True)
        run(["docker", "run", "--rm", "-i", "--network=none", "--platform", report["source"]["platform"],
             "--entrypoint", "/bin/sh", tags[role], "-s", "--", role],
            stdin=HERE / "smoke-role.sh", log=output / ("smoke-" + role + ".log"))
    report["checks"]["smoke"] = "passed"


def extract(source_image, platform=None, output_name=None, output_dir=None, role=None):
    """Extract the role images of a source image, all or one, and return their tags."""
    if not shutil.which("docker"):
        raise BuildError("docker is required")
    args = SimpleNamespace(source_image=source_image, platform=platform, output_name=output_name, role=role, runtime_env={})
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = (output_dir or PROJECT / "artifacts" / ("roles-" + timestamp + "-" + uuid.uuid4().hex[:8])).resolve()
    if output.exists() and any(output.iterdir()):
        raise BuildError("Output directory must be empty: " + str(output))
    output.mkdir(parents=True, exist_ok=True)
    report = {"status": "running", "source_input": source_image, "started_at_utc": timestamp,
              "runtime_env": args.runtime_env, "output_directory": str(output),
              "checks": {"runtime_env": "not_requested", "smoke": "pending"}}
    save_json(output / "build-report.json", report)
    try:
        source = inspect_source(args, output, report)
        with tempfile.TemporaryDirectory(prefix="ceph-roles-") as directory:
            work = Path(directory)
            context = work / "context"
            context.mkdir()
            plan, tags = assemble(args, work, context, output, report)
            prepare_context(args, source, plan, context, output, report)
            build_roles(args, plan, tags, context, output, report)
        verify_roles(tags, output, report)
        report["status"] = "passed"
        print("\n".join(size_lines(report)), flush=True)
        print("Report: " + str(output / "build-report.json"), flush=True)
        print("\n".join(tags.values()), flush=True)
    except BaseException as error:
        report["status"] = "failed"
        report["error"] = str(error)
        for check, state in report["checks"].items():
            if state in ("running", "pending"):
                report["checks"][check] = "failed" if state == "running" else "not_run"
        raise
    finally:
        save_json(output / "build-report.json", report)
    return tags
