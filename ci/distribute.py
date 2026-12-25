"""Distribute accepted publications to the role and helper repositories.

ghcr.io/jsyoo5b/ceph-testcontainers-images remains the canonical publication:
every release, helper, candidate and other project image is uploaded there
first. After a release or helper promotion passes, this copies each index it
promoted, by the exact digest in its receipt, to one repository per role or
helper on GHCR and Docker Hub:

  <variant>-<release>-<role>  ->  ceph-testcontainers-<role>:<variant>-<release>
  extension-<helper>-v<N>     ->  ceph-testcontainers-<helper>:v<N>

Nothing is rebuilt or checked again: a copy is correct when each destination
reads back as the accepted index with exactly its tested platform images, and
available when an anonymous client reads the same. Candidate (ci-*), platform
and other tags of the canonical repository are never distributed.

One distribution handles one subject, a single base of a single release
(<variant>-<release>) or a single helper, selected from a promotion artifact that may hold others. A destination that an
earlier distribution of the same accepted generation verified is reused, not
read again. HTTP 429 is registry throttling: the request waits within a bound
and the distribution stops as incomplete when the bound is exhausted.
"""
import argparse
from datetime import datetime, timezone
import email.utils
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from ci import publish
from catalog import releases

NAMESPACES = ("ghcr.io/jsyoo5b", "docker.io/jsyoo5b")
PREFIX = "ceph-testcontainers-"
# Registry hosts whose API is served under another name.
API_HOSTS = {"docker.io": "registry-1.docker.io"}
ACCEPT = ", ".join(("application/vnd.oci.image.index.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                    "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.v2+json"))
require = publish.require
RUN = re.compile(r"[0-9]+\Z")
# Bounds of waiting on HTTP 429, per registry and distribution: a request is
# retried at most THROTTLE_RETRIES times, after the delay the registry asks for
# (Retry-After) or else THROTTLE_BACKOFF seconds doubled per retry, never after
# more than THROTTLE_WAIT seconds and never beyond THROTTLE_BUDGET seconds of
# waiting in all. Past a bound the registry is left alone for the rest of the
# distribution and its remaining destinations are recorded as throttled.
THROTTLE_RETRIES = 5
THROTTLE_BACKOFF = 30
THROTTLE_WAIT = 300
THROTTLE_BUDGET = 1200
THROTTLED_TEXT = re.compile(r"429 too many requests|toomanyrequests|too many requests", re.IGNORECASE)


class Throttled(publish.PublishError):
    """The registry answered HTTP 429: neither a missing tag nor a refusal."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class Exhausted(publish.PublishError):
    """The throttling bound of a registry is exhausted for this distribution."""


def retry_after(value, now=None):
    """The seconds a Retry-After header asks for, or None without a usable one."""
    value = (value or "").strip()
    if value.isdigit():
        return int(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, int(-(-(when - (now or datetime.now(timezone.utc))).total_seconds() // 1)))


class Pacer:
    """Retries throttled registry requests within the bounds above."""

    def __init__(self, sleep=None):
        self.sleep = sleep or time.sleep
        self.state = {}

    def summary(self):
        return {registry: dict(value) for registry, value in sorted(self.state.items())}

    def call(self, registry, action):
        state = self.state.setdefault(registry, {"throttled": 0, "waited": 0})
        if "exhausted" in state:
            raise Exhausted("Not attempted: " + state["exhausted"])
        for retry in range(THROTTLE_RETRIES + 1):
            try:
                return action()
            except Throttled as throttled:
                state["throttled"] += 1
                asked = throttled.retry_after
                wait = max(1, asked) if asked is not None else min(THROTTLE_WAIT, THROTTLE_BACKOFF * 2 ** retry)
                if retry == THROTTLE_RETRIES:
                    reason = "still throttled after %d retries" % THROTTLE_RETRIES
                elif wait > THROTTLE_WAIT:
                    reason = "Retry-After %ds exceeds the %ds wait bound" % (wait, THROTTLE_WAIT)
                elif state["waited"] + wait > THROTTLE_BUDGET:
                    reason = "the %ds throttling budget is spent" % THROTTLE_BUDGET
                else:
                    state["waited"] += wait
                    print("Throttled (HTTP 429) by %s, retry %d in %ds: %s"
                          % (registry, retry + 1, wait, str(throttled).splitlines()[0]), flush=True)
                    self.sleep(wait)
                    continue
                state["exhausted"] = registry + " throttled (HTTP 429): " + reason
                raise Exhausted(state["exhausted"] + "; last: " + str(throttled).splitlines()[0])


def registry_command(function, *args):
    """A docker registry command whose HTTP 429 failure is throttling."""
    try:
        return function(*args)
    except publish.PublishError as error:
        if not isinstance(error, Throttled) and THROTTLED_TEXT.search(str(error)):
            raise Throttled(str(error).strip()[-2000:])
        raise


def release_destinations(release, variant, role):
    return [namespace + "/" + PREFIX + role + ":" + releases.tag_name(variant) + "-" + release for namespace in NAMESPACES]


def extension_destinations(extension):
    contract = publish.extensions().EXTENSIONS[extension]["contract"]
    return [namespace + "/" + PREFIX + extension + ":v" + contract for namespace in NAMESPACES]


def release_mapping(release, variant=None):
    """{canonical index tag: {destinations, architectures}} for a release: every
    contract role of the given variant (what a promotion publishes), or without
    one the roles of every variant that the catalogue records as published."""
    if variant:
        platforms, roles = {variant: publish.available_architectures(release)[variant]}, publish.active_roles
    else:
        platforms = {name: list(arches) for name, arches in releases.published_architectures(release).items()}

        def roles(name):
            return releases.published_roles(release, name)
    return {publish.release_tag(release, variant, role): {
                "destinations": release_destinations(release, variant, role), "architectures": platforms[variant]}
            for variant in platforms for role in roles(variant)}


def extension_mapping(extension):
    return {publish.extension_tag(extension): {"destinations": extension_destinations(extension),
                                               "architectures": list(publish.ARCHITECTURES)}}


def published_mapping():
    """The mapping of every published release role and every published helper."""
    mapping = {}
    for release in releases.published():
        mapping.update(release_mapping(release))
    for extension in publish.extensions().EXTENSIONS:
        mapping.update(extension_mapping(extension))
    return mapping


def plan(receipt):
    """The accepted generation of a passed promotion: for each promoted index,
    its digest, its tested platform digests and its destinations."""
    if "extension" in receipt:
        identities = publish.extension_promotion_identities(receipt)
        mapping = extension_mapping(receipt["extension"])
    else:
        identities = publish.promotion_identities(receipt)
        mapping = release_mapping(receipt["release"], receipt["variant"])
    require(set(identities) == set(mapping), "Promotion indexes differ from the distribution mapping")
    subjects = []
    for tag, children in identities.items():
        index = receipt["indexes"][tag]
        listed = {(m.get("platform", {}).get("os"), m.get("platform", {}).get("architecture")): m.get("digest")
                  for m in index.get("manifests", [])}
        require(isinstance(index.get("digest"), str) and publish.DIGEST.fullmatch(index["digest"]) is not None,
                "The promoted index of " + tag + " has no digest")
        require(listed == children and len(index["manifests"]) == len(children),
                "The promoted index of " + tag + " differs from its tested platforms")
        subjects.append({"source": tag, "digest": index["digest"], "children": children,
                         "destinations": mapping[tag]["destinations"]})
    return subjects


# Anonymous registry reads: no stored credential is used, so a read that
# passes shows that anyone can pull the reference. HEAD requests carry the
# manifest digest and do not count as pulls against registry rate limits.
_tokens = {}


def _split(reference):
    registry, rest = reference.split("/", 1)
    repository, separator, ref = rest.partition("@")
    if not separator:
        repository, ref = rest.rsplit(":", 1)
    return API_HOSTS.get(registry, registry), repository, ref


def _token(challenge, repository):
    scheme, _, parameters = challenge.partition(" ")
    require(scheme.lower() == "bearer", "Unsupported registry challenge: " + challenge)
    fields = dict(re.findall(r'(\w+)="([^"]*)"', parameters))
    require("realm" in fields, "Registry challenge without a realm: " + challenge)
    query = urllib.parse.urlencode({"service": fields.get("service", ""), "scope": "repository:" + repository + ":pull"})
    with urllib.request.urlopen(fields["realm"] + "?" + query, timeout=60) as response:
        value = json.load(response)
    token = value.get("token") or value.get("access_token")
    require(isinstance(token, str) and token, "The registry issued no anonymous token")
    return token


def anonymous(reference, method="HEAD"):
    """(HTTP status, manifest digest, body) of an anonymous manifest read."""
    host, repository, ref = _split(reference)
    url = "https://" + host + "/v2/" + repository + "/manifests/" + ref
    try:
        # A cached token may have expired: a refused read fetches a fresh
        # token once, and a read refused with a fresh token is not public.
        for fresh in (False, True):
            headers = {"Accept": ACCEPT}
            if (host, repository) in _tokens:
                headers["Authorization"] = "Bearer " + _tokens[(host, repository)]
            try:
                with urllib.request.urlopen(urllib.request.Request(url, method=method, headers=headers),
                                            timeout=60) as response:
                    return (response.status, response.headers.get("Docker-Content-Digest"),
                            response.read() if method == "GET" else b"")
            except urllib.error.HTTPError as error:
                if error.code == 429:
                    raise
                if error.code != 401 or fresh:
                    return error.code, None, b""
                _tokens[(host, repository)] = _token(error.headers.get("WWW-Authenticate", ""), repository)
    except urllib.error.HTTPError as error:
        # The manifest read or its token request was throttled.
        if error.code == 429:
            raise Throttled("Anonymous read of " + reference + " throttled: HTTP 429",
                            retry_after((error.headers or {}).get("Retry-After")))
        raise publish.PublishError("Anonymous read of " + reference + " failed: " + str(error))
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise publish.PublishError("Anonymous read of " + reference + " failed: " + str(error))


def children_of(index):
    return {(m.get("platform", {}).get("os"), m.get("platform", {}).get("architecture")): m.get("digest")
            for m in index.get("manifests", [])}


def require_public(destination, digest, children, call=None):
    """An anonymous client reads the destination tag as the accepted index and
    every platform image it lists from the destination repository."""
    call = call or (lambda function, *args: function(*args))
    status, observed, _ = call(anonymous, destination)
    require(status == 200, destination + " is not publicly readable (HTTP %d)" % status)
    require(observed and observed == digest, f"{destination} is publicly read as {observed}, not {digest}")
    repository = destination.rsplit(":", 1)[0]
    for (_, architecture), child in sorted(children.items()):
        status, observed, _ = call(anonymous, repository + "@" + child)
        require(status == 200 and observed == child,
                destination + ": the linux/" + architecture + " image is not publicly readable (HTTP %d)" % status)


def platforms_of(subject):
    return {architecture: digest for (_, architecture), digest in sorted(subject["children"].items())}


def copy(subject, destination, pacer):
    """Copy one accepted index to one destination and verify it. The record
    names the step that failed; a failure never stops another destination."""
    record = {"source": subject["source"], "digest": subject["digest"], "platforms": platforms_of(subject),
              "copy": "not_run", "readback": "not_run", "public": "not_run", "status": "failed"}
    registry = destination.split("/", 1)[0]

    def call(function, *args):
        return pacer.call(registry, lambda: function(*args))

    step = "copy"
    try:
        # A throttled lookup waits or ends as throttled: it never counts as
        # an absent tag that would lead to a copy.
        status, previous, _ = call(anonymous, destination)
        record["previous"] = previous if status == 200 else None
        if previous == subject["digest"]:
            record["copy"] = "present"
        else:
            # One source index by digest: the registry copy keeps its exact
            # bytes, so it cannot mix platforms from another promotion.
            call(registry_command, publish.run, ["docker", "buildx", "imagetools", "create", "--tag", destination,
                                                 publish.REGISTRY + "@" + subject["digest"]])
            record["copy"] = "copied"
        step = "readback"
        index = call(registry_command, publish.manifest, destination)
        require(index.get("digest") == subject["digest"], destination + " reads back as " + str(index.get("digest")))
        require(children_of(index) == subject["children"] and len(index.get("manifests", [])) == len(subject["children"]),
                destination + " does not list exactly the accepted platform images")
        record["readback"] = "passed"
        step = "public"
        require_public(destination, subject["digest"], subject["children"], call)
        record.update(public="passed", status="passed")
    except Exhausted as error:
        record.update({step: "throttled", "status": "throttled", "error": str(error).strip()[-2000:]})
    except publish.PublishError as error:
        record[step] = "failed"
        record["error"] = str(error).strip()[-2000:]
    return record


def admit(subject, source_run, progress_run=None):
    """One subject of a distribution: exactly one base of one catalogued
    release or one published helper, and the runs it is read from, refused
    before any artifact or registry is read."""
    require(isinstance(subject, str) and subject, "Select exactly one release base or helper to distribute")
    variant, separator, release = subject.rpartition("-")
    if separator and variant in publish.VARIANTS:
        try:
            releases.single(release)
        except ValueError as error:
            raise publish.PublishError(str(error))
        require(variant in publish.available_architectures(release),
                "The catalogue has no " + variant + " inputs for " + release)
    else:
        require(subject in publish.extensions().EXTENSIONS,
                "Neither <base>-<release> nor a published helper: " + repr(subject))
    for name, run in (("promotion", source_run), ("progress", progress_run)):
        require(run is None or (isinstance(run, str) and RUN.fullmatch(run) is not None),
                "The " + name + " run must be a workflow run ID, not " + repr(run))
    return subject


def subject_of(receipt):
    return receipt["extension"] if "extension" in receipt else "%s-%s" % (receipt.get("variant"), receipt.get("release"))


def select(directory, subject, source_run):
    """The one passed promotion of the subject in a promotion artifact of the
    given run, as its exact bytes and receipt. A missing, repeated, foreign or
    unfinished promotion is refused."""
    found = []
    for path in sorted(Path(directory).rglob("promotion.json")):
        receipt_bytes = path.read_bytes()
        receipt = json.loads(receipt_bytes)
        if subject_of(receipt) == subject:
            found.append((path, receipt_bytes, receipt))
    require(found, "The promotion artifact holds no promotion of " + subject)
    require(len(found) == 1, "The promotion artifact holds %d promotions of %s: %s" % (
        len(found), subject, ", ".join(str(path.relative_to(directory)) for path, _, _ in found)))
    path, receipt_bytes, receipt = found[0]
    require(str(receipt.get("run_id", "")).split("-", 1)[0] == source_run,
            "The promotion of " + subject + " was made by run " + str(receipt.get("run_id")) + ", not " + source_run)
    require(receipt.get("status") == "passed", "The promotion of " + subject + " has not passed")
    return receipt_bytes, receipt


def progress(directory, sha256):
    """The destinations that earlier distributions of the same accepted
    generation (the same promotion receipt) verified, and the records of
    other generations, which are never used."""
    reusable, ignored = {}, []
    if directory is None:
        return reusable, ignored
    for path in sorted(Path(directory).rglob("distribution.json")):
        record = json.loads(path.read_text())
        if record.get("schema") != 1 or record.get("promotion", {}).get("sha256") != sha256:
            ignored.append(str(path.relative_to(directory)))
            continue
        for destination, value in record.get("destinations", {}).items():
            if value.get("status") == "passed":
                origin = value.get("reused_from") or {"distribution_run": record.get("distribution_run"),
                                                      "started_at": record.get("started_at")}
                reusable.setdefault(destination, dict(value, reused_from=origin))
    return reusable, ignored


def distribute(args):
    subject_name = admit(args.subject, args.source_run)
    receipt_bytes, receipt = select(args.promotions, subject_name, args.source_run)
    subjects = plan(receipt)
    sha256 = hashlib.sha256(receipt_bytes).hexdigest()
    reusable, ignored = progress(args.progress, sha256)
    pacer = Pacer()
    result = {"schema": 1, "status": "distributing",
              "promotion": {"sha256": sha256, "run_id": receipt.get("run_id"), "revision": receipt.get("revision"),
                            **({"extension": receipt["extension"]} if "extension" in receipt
                               else {"release": receipt["release"], "variant": receipt["variant"]})},
              "distribution_run": args.run_id, "started_at": datetime.now(timezone.utc).isoformat(),
              "progress": {"reused": [], "ignored": ignored}, "superseded": {}, "unverified": {}, "destinations": {}}
    publish.save(args.output, result)
    print("Distributing " + subject_name + ": promotion " + str(receipt.get("run_id")) + " of "
          + str(receipt.get("revision")) + ", receipt sha256 " + sha256, flush=True)
    for subject in subjects:
        # A newer promotion has moved the canonical tag: this generation is
        # never copied over it; that promotion's distribution copies its own.
        try:
            current = pacer.call(publish.REGISTRY.split("/", 1)[0],
                                 lambda: registry_command(publish.manifest, subject["source"])).get("digest")
        except publish.PublishError as error:
            result["unverified"][subject["source"]] = str(error).strip()[-2000:]
            publish.save(args.output, result)
            print("Canonical tag unreadable, not distributed: " + subject["source"], flush=True)
            continue
        if current != subject["digest"]:
            result["superseded"][subject["source"]] = {"accepted": subject["digest"], "current": current}
            publish.save(args.output, result)
            print("Superseded, not distributed: " + subject["source"], flush=True)
            continue
        for destination in subject["destinations"]:
            prior = reusable.get(destination)
            if prior and (prior.get("source"), prior.get("digest"), prior.get("platforms")) == (
                    subject["source"], subject["digest"], platforms_of(subject)):
                # Verified by an earlier distribution of this generation.
                record = prior
                result["progress"]["reused"].append(destination)
                print("Reused: " + destination, flush=True)
            else:
                record = copy(subject, destination, pacer)
                print({"passed": "Distributed: ", "throttled": "Throttled: "}.get(
                    record["status"], "Distribution failed: ") + destination + " <- " + subject["source"] + "@"
                    + subject["digest"], flush=True)
            result["destinations"][destination] = record
            publish.save(args.output, result)
    failed = sorted(d for d, record in result["destinations"].items() if record["status"] != "passed")
    incomplete = failed or result["unverified"]
    result.update(status="incomplete" if incomplete else "complete", throttling=pacer.summary(),
                  finished_at=datetime.now(timezone.utc).isoformat())
    publish.save(args.output, result)
    for destination in failed:
        print(destination + ": " + result["destinations"][destination].get("error", ""), file=sys.stderr)
    for source, error in sorted(result["unverified"].items()):
        print(source + ": " + error, file=sys.stderr)
    require(not incomplete, "Distribution of %s incomplete: %d of %d destinations failed or were throttled, %d "
            "canonical tags unread; the canonical publication is unchanged"
            % (subject_name, len(failed), len(result["destinations"]), len(result["unverified"])))


def health(args):
    """Every distributed tag of the published releases and helpers is publicly
    readable as exactly the index its canonical tag names now, with every
    platform image present in the destination repository."""
    problems = []
    checked = 0
    pacer = Pacer()
    for source, value in published_mapping().items():
        try:
            status, digest, body = pacer.call(source.split("/", 1)[0], lambda: anonymous(source, "GET"))
            require(status == 200, "canonical tag is not publicly readable (HTTP %d)" % status)
            require(isinstance(digest, str) and publish.DIGEST.fullmatch(digest),
                    "missing or invalid canonical index digest")
            children = publish.health_children(json.loads(body), value["architectures"])
        except (publish.PublishError, ValueError) as error:
            problems.append(source + ": " + str(error).splitlines()[0])
            continue
        for destination in value["destinations"]:
            checked += 1
            registry = destination.split("/", 1)[0]
            try:
                require_public(destination, digest, children,
                               lambda function, *a: pacer.call(registry, lambda: function(*a)))
            except publish.PublishError as error:
                problems.append(str(error).splitlines()[0] + " (canonical " + source + ")")
    for problem in problems:
        print(problem, file=sys.stderr)
    print("Distributed tags: %d checked, %d problems" % (checked, len(problems)))
    require(not problems, "Distributed tags differ from the canonical publication or are not public")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("admit", help="Refuse anything but one subject and workflow run IDs")
    check.add_argument("--subject", required=True, help="<base>-<release>, or one published helper")
    check.add_argument("--source-run", required=True, help="the run whose promotion artifact is distributed")
    check.add_argument("--progress-run", help="the run whose distribution records are reused")
    run = commands.add_parser("distribute", help="Copy the indexes of one passed promotion to its destinations")
    run.add_argument("--promotions", type=Path, required=True, help="a downloaded promotion artifact")
    run.add_argument("--subject", required=True, help="the one <base>-<release> or helper to distribute")
    run.add_argument("--source-run", required=True, help="the run that made the promotion artifact")
    run.add_argument("--progress", type=Path, help="earlier distribution records of the subject to reuse")
    run.add_argument("--run-id", help="this distribution's run and attempt, recorded in its result")
    run.add_argument("--output", type=Path, required=True)
    commands.add_parser("health", help="Check every distributed tag of the published releases and helpers")
    commands.add_parser("map", help="Print the destinations of every published release role and helper")
    args = parser.parse_args(argv)
    if args.command == "map":
        print(json.dumps({source: value["destinations"] for source, value in published_mapping().items()}, indent=2))
    elif args.command == "admit":
        print("Admitted: " + admit(args.subject, args.source_run, args.progress_run or None))
    elif args.command == "health":
        health(args)
    else:
        distribute(args)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (publish.PublishError, OSError, ValueError, KeyError) as error:
        print("Image distribution failed: " + str(error), file=sys.stderr)
        sys.exit(1)
