"""Build a source image by placing the user's own files over another one."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from distros import own
from roles import contract, extract


def assignments(values, backend):
    """{path: roles} of the ROLE[,ROLE]=PATH arguments."""
    known, assigned = contract.roles(backend), {}
    for value in values:
        names, separator, path = value.partition("=")
        roles = names.split(",")
        unknown = [role for role in roles if role not in known]
        if not separator or not path.startswith("/"):
            raise own.Refused("Write ROLE[,ROLE]=PATH with an absolute path as in the image, not " + repr(value))
        if unknown:
            raise own.Refused("Unknown role " + ", ".join(unknown) + "; choose from " + ", ".join(known))
        assigned[path] = sorted(set(assigned.get(path, [])) | set(roles))
    return assigned


def build(source, directory, platform=None, name=None, assign=(), leave_out=(), keep_debug=False, execute=subprocess.run,
          facts=None):
    """The files of the directory have the paths of an installation."""
    directory = Path(directory).resolve()
    if not directory.is_dir() or not any(path.is_symlink() or path.is_file() for path in directory.rglob("*")):
        raise own.Refused(str(directory) + " is not a directory with files")
    if facts is None:
        image = extract.local_image(source, platform, None)
        platform = platform or "linux/" + image["Architecture"]
        facts = extract.describe_source(source, platform)
    relative = [path for path in leave_out if not path.startswith("/")]
    if relative:
        raise own.Refused("--leave-out needs an absolute path as in the image, not " + repr(relative[0]))
    request = {"assign": assignments(assign, facts["backend"]), "leave_out": list(leave_out)}
    with tempfile.TemporaryDirectory(prefix="ceph-source-request-") as scratch:
        (Path(scratch) / "request.json").write_text(json.dumps(request))
        shutil.copyfile(own.HERE / "own-place.py", Path(scratch) / "own-place.py")
        return own.build("own-files.Dockerfile", "own-files", platform, {"files": directory, "request": scratch},
                         {"SOURCE": source, "STRIP": "" if keep_debug else "yes"}, facts["base"], name, execute)


def summary(record):
    files = record["files"]
    count = {status: sum(entry["status"] == status for entry in files) for status in ("replaced", "new")}
    return "%d files replaced, %d new, %d left out" % (count["replaced"], count["new"], len(record["left_out"]))
