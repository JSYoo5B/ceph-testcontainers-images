#!/usr/bin/env python3
"""Build, quick-check and explicitly publish fixed-target Desktop module images."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from contract import PILOT, SETS


def run(args, **kwargs):
    try:
        return subprocess.run(args, check=True, **kwargs)
    except subprocess.CalledProcessError as error:
        detail = error.stderr or error.stdout
        raise ValueError(detail.strip() if isinstance(detail, str) and detail.strip() else "image command failed") from None


def revision(inputs):
    pilot = json.loads((inputs / "pilot.json").read_text())
    if not all(pilot.get("checks", {}).get(key) is True for key in (
            "local_macos_arm64", "desktop", "engine", "kernel", "architecture", "vmm_operator_confirmed")):
        raise ValueError("exported pilot prerequisites are not confirmed")
    if pilot.get("vmm_evidence") != "operator-confirmed selection":
        raise ValueError("actual pilot VMM selection is unverified")
    fingerprint = json.loads((inputs / "fingerprint.json").read_text())
    if (fingerprint.get("architecture"), fingerprint.get("release")) != (PILOT["architecture"], PILOT["release"]):
        raise ValueError("unqualified exported target")
    return hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:16]


def quick(docker, image):
    # No privileges, engine input mount or state volume: this is the image gate.
    result = run(docker + ["run", "--pull=never", "--rm", "--network=none", "--read-only", "--cap-drop=ALL", image,
                           "quick-check"], capture_output=True, text=True)
    report = json.loads(result.stdout)
    if report.get("contract") != 1 or report.get("passed") is not True or report.get("set") not in SETS:
        raise ValueError("invalid quick requirement report")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "check", "publish"))
    parser.add_argument("--context")
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--repository")
    parser.add_argument("--image")
    args = parser.parse_args()
    docker = ["docker"] + (["--context", args.context] if args.context else [])
    if args.command == "build":
        if not args.inputs or not args.repository:
            parser.error("build requires --inputs and --repository")
        input_revision = revision(args.inputs)
        tag = "desktop-modules-" + input_revision + "-arm64-"
        for target in SETS:
            image = args.repository + ":" + tag + target + "-v1"
            run(docker + ["buildx", "build", "--load", "--platform=linux/arm64", "--provenance=false",
                          "--build-arg", "INPUT_REVISION=" + input_revision, "--build-context", "inputs=" + str(args.inputs.resolve()), "--target", target,
                          "-t", image, str(Path(__file__).parent.resolve())])
            print(json.dumps({"image": image, "quick": quick(docker, image)}), flush=True)
        source_image = args.repository + ":" + tag + "source-v1"
        run(docker + ["buildx", "build", "--load", "--platform=linux/arm64", "--provenance=false",
                      "--build-arg", "INPUT_REVISION=" + input_revision, "--build-context", "inputs=" + str(args.inputs.resolve()), "--target", "sources",
                      "-t", source_image, str(Path(__file__).parent.resolve())])
    else:
        if not args.image:
            parser.error("check/publish requires --image")
        identity = run(docker + ["image", "inspect", "--format", "{{.Id}}", args.image], capture_output=True, text=True).stdout.strip()
        report = quick(docker, identity)
        print(json.dumps(report), flush=True)
        if args.command == "publish":
            # Refuse a moving local tag; the quick gate admitted this image ID.
            current = run(docker + ["image", "inspect", "--format", "{{.Id}}", args.image], capture_output=True, text=True).stdout.strip()
            if current != identity:
                raise ValueError("image tag changed after quick check")
            run(docker + ["push", args.image])
            run(docker + ["pull", "--platform=linux/arm64", args.image])
            pulled = run(docker + ["image", "inspect", "--format", "{{.Id}}", args.image], capture_output=True, text=True).stdout.strip()
            if pulled != identity:
                raise ValueError("published image differs from checked image")
            quick(docker, pulled)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
