"""What the source images of a user's own Ceph share: the two passes of their
Docker build, the report and the image name. The images stay local."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from distros.source import HERE

PROJECT = HERE.parent


class Refused(ValueError):
    """An input that cannot become a source image."""


def command(dockerfile, target, output, platform, contexts, arguments):
    words = ["docker", "buildx", "build", "--platform", platform, "--provenance=false", "--target", target, *output]
    for name, directory in contexts.items():
        words += ["--build-context", name + "=" + str(directory)]
    for name, value in arguments.items():
        words += ["--build-arg", name + "=" + value]
    return words + ["--file", str(HERE / dockerfile), str(HERE)]


def run(words, execute):
    try:
        execute(words, check=True)
    except subprocess.CalledProcessError as error:
        raise Refused("The source image was not built. The reason is in the build output above.") from error


def new_report():
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return PROJECT / "artifacts" / ("source-" + timestamp + "-" + uuid.uuid4().hex[:8]) / "report.json"


def listed(paths, limit=40):
    """The paths, or the number below each directory when there are many: the
    deepest directories that fit into the limit."""
    if len(paths) <= limit:
        return ["  " + path for path in paths]
    parents = [path.split("/")[:-1] for path in paths]
    for depth in range(max(map(len, parents)), 1, -1):
        counts = {}
        for parent in parents:
            directory = "/".join(parent[:depth])
            counts[directory] = counts.get(directory, 0) + 1
        if len(counts) <= limit:
            break
    return ["  %s/ (%d)" % (directory, count) for directory, count in sorted(counts.items())]


def refusal(record, report):
    """The message for a record that own-place.py refused, or None."""
    lines = list(record.get("problems", []))
    unassigned = record.get("unassigned", [])
    if unassigned:
        lines += ["%d new files belong to no package, so no role would receive them:" % len(unassigned), *listed(unassigned),
                  "Name the roles of each with --assign ROLE[,ROLE]=PATH, or leave it out with --leave-out PATH. "
                  "PATH can be a file, a directory or a pattern."]
    return "\n".join(lines + ["Report: " + str(report)]) if lines else None


def default_name(base, ceph_version):
    release = re.match(r"ceph version (\S+)", ceph_version)[1]
    return "ceph-source:" + base + "-" + re.sub(r"[^\w.-]", "-", release) + "-own"


def build(dockerfile, target, platform, contexts, arguments, base, name=None, execute=subprocess.run, report=None):
    """Build the report first and the image only when nothing is refused. The
    second pass takes every step from the build cache."""
    report = report or new_report()
    with tempfile.TemporaryDirectory(prefix="ceph-source-") as directory:
        output = ["--output", "type=local,dest=" + directory]
        run(command(dockerfile, "report", output, platform, contexts, arguments), execute)
        record = json.loads((Path(directory) / "supplied.json").read_text())
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(record, indent=2) + "\n")
    message = refusal(record, report)
    if message:
        raise Refused(message)
    name = name or default_name(base, record["ceph_version"])
    run(command(dockerfile, target, ["--load", "-t", name], platform, contexts, arguments), execute)
    return name, record, report
