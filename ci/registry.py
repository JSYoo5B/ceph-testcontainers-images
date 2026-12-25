"""Access to the image registries for ci/publish.py.

It has the registry commands, bounded waiting on HTTP 429, anonymous reads and
the local registry that holds the checked images until they are published.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import email.utils
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

# Registry hosts whose API is served under another name.
API_HOSTS = {"docker.io": "registry-1.docker.io"}
INDEX = "application/vnd.oci.image.index.v1+json"
ACCEPT = ", ".join((INDEX,
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                    "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.v2+json"))
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# The registry on the runner, which nobody else can read. Docker accepts plain
# HTTP from localhost.
LOCAL = "localhost:5000"
LOCAL_IMAGE = "registry:3.1.1@sha256:325b4b29b041e82803abeb703e201655e4e23ab83264ec1a7c9ddb0a5b14a6e0"
# Bounds of waiting on HTTP 429, per registry and publication: a request is
# retried at most THROTTLE_RETRIES times, after the delay the registry asks for
# (Retry-After) or else THROTTLE_BACKOFF seconds doubled per retry, never after
# more than THROTTLE_WAIT seconds and never beyond THROTTLE_BUDGET seconds of
# waiting in all. Past a bound the registry is left alone for the rest of the
# publication and its remaining destinations are recorded as throttled.
THROTTLE_RETRIES = 5
THROTTLE_BACKOFF = 30
THROTTLE_WAIT = 300
THROTTLE_BUDGET = 1200
THROTTLED_TEXT = re.compile(r"429 too many requests|toomanyrequests|too many requests", re.IGNORECASE)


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


def manifest(reference):
    return json.loads(run(["docker", "buildx", "imagetools", "inspect", reference,
                           "--format", "{{json .Manifest}}"] ))


def raw_manifest(reference):
    return json.loads(run(["docker", "buildx", "imagetools", "inspect", "--raw", reference]))


@contextmanager
def local(directory):
    """A registry at LOCAL that keeps its images below directory. The images
    keep their digests when another job serves the same files again."""
    directory.mkdir(parents=True, exist_ok=True)
    container = run(["docker", "run", "--detach", "--rm", "--user", "%d:%d" % (os.getuid(), os.getgid()),
                     "--publish", LOCAL.replace("localhost", "127.0.0.1") + ":5000",
                     "--volume", str(directory.resolve()) + ":/var/lib/registry", LOCAL_IMAGE]).strip()
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen("http://" + LOCAL + "/v2/", timeout=5).close()
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise PublishError("The local registry did not start")
        yield
    finally:
        run(["docker", "stop", container])


def put_index(repository, platforms, annotations):
    """Store an index of tested platform images, {architecture: digest}, in the
    local registry and return its digest. The same input always gives the same
    digest, also in a later attempt. docker buildx imagetools cannot annotate
    an index of Docker manifests, which is what the runners' engines push."""
    manifests = []
    for architecture, digest in platforms.items():
        child = manifest(repository + "@" + digest)
        manifests.append({"mediaType": child["mediaType"], "digest": digest, "size": child["size"],
                          "platform": {"architecture": architecture, "os": "linux"}})
    body = json.dumps({"schemaVersion": 2, "mediaType": INDEX, "manifests": manifests,
                       "annotations": annotations}, indent=2, sort_keys=True).encode()
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    request = urllib.request.Request("http://" + LOCAL + "/v2/" + repository.split("/", 1)[1] + "/manifests/" + digest,
                                     data=body, method="PUT", headers={"Content-Type": INDEX})
    try:
        urllib.request.urlopen(request, timeout=60).close()
    except OSError as error:
        raise PublishError("The local registry refused the index of " + repository + ": " + str(error))
    return digest


class Throttled(PublishError):
    """The registry answered HTTP 429: neither a missing tag nor a refusal."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class Exhausted(PublishError):
    """The throttling bound of a registry is exhausted for this publication."""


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
    except PublishError as error:
        if not isinstance(error, Throttled) and THROTTLED_TEXT.search(str(error)):
            raise Throttled(str(error).strip()[-2000:])
        raise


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
        raise PublishError("Anonymous read of " + reference + " failed: " + str(error))
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise PublishError("Anonymous read of " + reference + " failed: " + str(error))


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
