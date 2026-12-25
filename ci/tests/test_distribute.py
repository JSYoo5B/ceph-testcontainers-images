import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.error

from ci import distribute
from ci import publish

RELEASE = publish.releases.DEFAULT
# The catalogue has no Debian arm64 input for this release.
UNAVAILABLE_RELEASE = "19.2.0"
REGISTRY = publish.REGISTRY


def digest(number):
    return "sha256:" + ("%064x" % number)


def index(children):
    return {"digest": None, "manifests": [{"platform": {"os": "linux", "architecture": a}, "digest": d}
                                          for a, d in children.items()]}


class Registries:
    """GHCR and Docker Hub as tags and the manifests each repository holds.
    An index copy by digest keeps the index and its platform images."""

    def __init__(self):
        self.tags = {}
        self.indexes = {}
        self.present = set()
        self.private = set()
        self.failing = set()
        self.drop = set()
        self.creates = []
        # Every registry request, as (kind, reference), and the HTTP 429
        # answers to give: per (kind, reference) a list of Retry-After values
        # (None for none), or every request to a registry in always_429.
        self.requests = []
        self.throttle = {}
        self.always_429 = set()

    def answer(self, kind, reference):
        self.requests.append((kind, reference))
        pending = self.throttle.get((kind, reference))
        if reference.split("/", 1)[0] in self.always_429 or pending:
            after = pending.pop(0) if pending else None
            if kind == "anonymous":
                raise distribute.Throttled("Anonymous read of " + reference + " throttled: HTTP 429", after)
            raise publish.PublishError("Command failed: docker buildx imagetools " + kind + " " + reference
                                       + "\nERROR: unexpected status from HEAD request: 429 Too Many Requests")

    def add_index(self, repository, tag, value, children):
        self.indexes[value] = children
        self.tags[repository + ":" + tag] = value
        self.present |= {(repository, value)} | {(repository, child) for child in children.values()}

    def resolve(self, reference):
        if "@" in reference:
            repository, value = reference.split("@", 1)
            return value if (repository, value) in self.present else None
        return self.tags.get(reference)

    def manifest(self, reference):
        self.answer("inspect", reference)
        value = self.resolve(reference)
        if value is None:
            raise publish.PublishError("ERROR: " + reference + ": not found")
        return dict(index(self.indexes[value]), digest=value)

    def run(self, command):
        self.creates.append(command)
        assert command[:5] == ["docker", "buildx", "imagetools", "create", "--tag"], command
        destination, sources = command[5], command[6:]
        self.answer("create", destination)
        if destination in self.failing:
            raise publish.PublishError("Command failed: denied: requested access to the resource is denied")
        value = self.resolve(sources[0])
        repository = destination.rsplit(":", 1)[0]
        self.tags[destination] = value
        self.present.add((repository, value))
        for architecture, child in self.indexes[value].items():
            if (destination, architecture) not in self.drop:
                self.present.add((repository, child))
        return ""

    def anonymous(self, reference, method="HEAD"):
        self.answer("anonymous", reference)
        repository = reference.split("@", 1)[0] if "@" in reference else reference.rsplit(":", 1)[0]
        if repository in self.private:
            return 401, None, b""
        value = self.resolve(reference)
        if value is None:
            return 404, None, b""
        body = json.dumps(index(self.indexes[value]) if value in self.indexes else {}).encode()
        return 200, value, body if method == "GET" else b""

    def patches(self):
        return (mock.patch.object(publish, "manifest", side_effect=self.manifest),
                mock.patch.object(publish, "run", side_effect=lambda command: self.run(command)),
                mock.patch.object(distribute, "anonymous", side_effect=self.anonymous))

    def targets(self):
        """The repositories, other than the canonical one, that were requested."""
        return {reference.split("@", 1)[0] if "@" in reference else reference
                for _, reference in self.requests if not reference.startswith(REGISTRY)}


def release_receipt(registries, release=RELEASE, start=1000, variant="official"):
    """A passed promotion of one base, published in the canonical repository."""
    if variant in publish.releases.FORMER_VARIANTS:
        architectures = publish.releases.published_architectures(release)[variant]
        roles = publish.releases.published_roles(release, variant)
    else:
        architectures, roles = publish.available_architectures(release)[variant], publish.active_roles(variant)
    images, indexes, number = {a: {} for a in architectures}, {}, start
    for role in roles:
        children = {}
        for architecture in architectures:
            number += 1
            images[architecture][role] = children[architecture] = digest(number)
        number += 1
        tag = publish.release_tag(release, variant, role)
        registries.add_index(REGISTRY, tag.split(":", 1)[1], digest(number), children)
        indexes[tag] = dict(index(children), digest=digest(number))
    return {"status": "passed", "release": release, "variant": variant, "revision": "a" * 40, "run_id": "123-1",
            "images": images, "indexes": indexes}


def extension_receipt(registries, extension="netem", start=5000):
    children = {a: digest(start + n) for n, a in enumerate(publish.ARCHITECTURES)}
    tag = publish.extension_tag(extension)
    registries.add_index(REGISTRY, tag.split(":", 1)[1], digest(start + 9), children)
    return {"status": "passed", "extension": extension, "revision": "a" * 40, "run_id": "123-1",
            "images": {extension: children}, "indexes": {tag: dict(index(children), digest=digest(start + 9))}}


def run_distribution(registries, root, subject, name="distribution.json", progress=None, source_run="123",
                     promotions=None):
    """Distribute one subject from the promotion artifact under root, as the
    distribute workflow does. Returns the error, the saved result (or None)
    and the waits the throttling bound slept."""
    args = SimpleNamespace(promotions=promotions or root / "promotions", subject=subject, source_run=source_run,
                           progress=progress, run_id="900-1", output=root / name)
    sleeps = []
    patches = registries.patches()
    with patches[0], patches[1], patches[2], mock.patch.object(distribute.time, "sleep", side_effect=sleeps.append), \
            mock.patch("sys.stdout"), mock.patch("sys.stderr"):
        try:
            distribute.distribute(args)
            error = None
        except publish.PublishError as raised:
            error = raised
    saved = json.loads(args.output.read_text()) if args.output.exists() else None
    return error, saved, sleeps


class DistributionTests(unittest.TestCase):
    def distribute(self, registries, receipt, root, name="distribution.json"):
        publish.save(root / "promotions" / distribute.subject_of(receipt) / "promotion.json", receipt)
        error, saved, _ = run_distribution(registries, root, distribute.subject_of(receipt), name)
        return error, saved

    def test_mapping_follows_the_documented_tag_scheme(self):
        self.assertEqual(distribute.release_mapping("20.2.4")[REGISTRY + ":official-20.2.4-essential"]["destinations"],
                         ["ghcr.io/jsyoo5b/ceph-testcontainers-essential:official-20.2.4",
                          "docker.io/jsyoo5b/ceph-testcontainers-essential:official-20.2.4"])
        self.assertEqual(distribute.release_mapping("20.2.4")[REGISTRY + ":debian-20.2.4-client"]["destinations"],
                         ["ghcr.io/jsyoo5b/ceph-testcontainers-client:debian-20.2.4",
                          "docker.io/jsyoo5b/ceph-testcontainers-client:debian-20.2.4"])
        self.assertEqual(distribute.extension_mapping("netem"),
                         {REGISTRY + ":extension-netem-v1": {
                             "destinations": ["ghcr.io/jsyoo5b/ceph-testcontainers-netem:v1",
                                              "docker.io/jsyoo5b/ceph-testcontainers-netem:v1"],
                             "architectures": ["amd64", "arm64"]}})
        mapping = {tag: value for v in publish.available_architectures(RELEASE) for tag, value in distribute.release_mapping(RELEASE, v).items()}
        # The optional mgr-modules role only where the catalogue publishes it.
        self.assertIn(REGISTRY + ":official-" + RELEASE + "-mgr-modules", mapping)
        self.assertNotIn(REGISTRY + ":debian12-" + RELEASE + "-mgr-modules", mapping)
        self.assertEqual(len(mapping), sum(len(publish.active_roles(v)) for v in publish.available_architectures(RELEASE)))
        # An unavailable architecture is not expected in the destination either.
        for variant, architectures in (("debian-12", ["amd64"]), ("ubuntu-22.04", ["amd64", "arm64"])):
            unavailable = distribute.release_mapping(UNAVAILABLE_RELEASE, variant)
            self.assertEqual(set(unavailable), {publish.release_tag(UNAVAILABLE_RELEASE, variant, role)
                                                for role in publish.active_roles(variant)})
            self.assertEqual([value["architectures"] for value in unavailable.values()], [architectures] * len(unavailable))
        published = distribute.published_mapping()
        helpers = {source for source in published if ":extension-" in source}
        self.assertEqual(helpers, {publish.extension_tag(e) for e in publish.extensions().EXTENSIONS})
        # Only release role and helper indexes: no candidate or platform tag.
        self.assertFalse([source for source in published if ":ci-" in source or "-linux-" in source])
        self.assertEqual(published, distribute.published_mapping())

    def test_reef_distribution_omits_unavailable_debian_inputs(self):
        first = distribute.release_mapping("18.2.0")
        self.assertEqual(set(first), {publish.release_tag("18.2.0", variant, role)
                                     for variant in ("official", "ubuntu")
                                     for role in publish.releases.published_roles("18.2.0", variant)})
        self.assertTrue(all(value["architectures"] == ["amd64", "arm64"] for value in first.values()))
        later = distribute.release_mapping("18.2.8")
        for role in publish.releases.published_roles("18.2.8", "debian"):
            self.assertEqual(later[publish.release_tag("18.2.8", "debian", role)]["architectures"], ["amd64"])

    def test_promotion_copies_each_accepted_index_by_digest_to_both_registries(self):
        registries = Registries()
        receipt = release_receipt(registries)
        canonical = dict(registries.tags)
        with tempfile.TemporaryDirectory() as temporary:
            error, saved = self.distribute(registries, receipt, Path(temporary))
        self.assertIsNone(error)
        self.assertEqual(saved["status"], "complete")
        self.assertEqual(len(saved["destinations"]), 2 * len(receipt["indexes"]))
        for command in registries.creates:
            source = receipt["indexes"][saved["destinations"][command[5]]["source"]]["digest"]
            # One source: the accepted index, by digest, never a tag or children.
            self.assertEqual(command[6:], [REGISTRY + "@" + source])
            self.assertFalse(command[5].startswith(REGISTRY + ":"))
        for destination, record in saved["destinations"].items():
            self.assertEqual((record["copy"], record["readback"], record["public"], record["status"]),
                             ("copied", "passed", "passed", "passed"))
            self.assertEqual(registries.tags[destination], record["digest"])
        self.assertEqual({d.split("/")[0] for d in saved["destinations"]}, {"ghcr.io", "docker.io"})
        self.assertEqual({tag: registries.tags[tag] for tag in canonical}, canonical)

    def test_a_failed_destination_is_recorded_and_its_retry_copies_only_it(self):
        registries = Registries()
        receipt = release_receipt(registries)
        failed = "docker.io/jsyoo5b/ceph-testcontainers-essential:official-" + RELEASE
        private = "ghcr.io/jsyoo5b/ceph-testcontainers-rgw"
        registries.failing.add(failed)
        registries.private.add(private)
        canonical = {tag: value for tag, value in registries.tags.items() if tag.startswith(REGISTRY)}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            error, saved = self.distribute(registries, receipt, root)
            self.assertIsInstance(error, publish.PublishError)
            self.assertIn("canonical publication is unchanged", str(error))
            self.assertEqual(saved["status"], "incomplete")
            self.assertEqual((saved["destinations"][failed]["copy"], saved["destinations"][failed]["readback"]),
                             ("failed", "not_run"))
            self.assertIn("denied", saved["destinations"][failed]["error"])
            # An authenticated push that reads back is not public availability.
            rgw = saved["destinations"][private + ":official-" + RELEASE]
            self.assertEqual((rgw["copy"], rgw["readback"], rgw["public"]), ("copied", "passed", "failed"))
            self.assertIn("HTTP 401", rgw["error"])
            passed = [d for d, r in saved["destinations"].items() if r["status"] == "passed"]
            self.assertEqual(len(passed), len(saved["destinations"]) - 1 - sum(
                1 for d in saved["destinations"] if d.startswith(private + ":")))
            self.assertEqual({tag: registries.tags[tag] for tag in canonical}, canonical)
            # The retry copies the failed destination only; a destination that
            # already holds the accepted index is verified, not written.
            registries.failing.clear()
            registries.private.clear()
            registries.creates.clear()
            error, retried = self.distribute(registries, receipt, root, "retry.json")
        self.assertIsNone(error)
        self.assertEqual(retried["status"], "complete")
        self.assertEqual([command[5] for command in registries.creates], [failed])
        self.assertEqual(retried["destinations"][failed]["copy"], "copied")
        self.assertEqual({r["copy"] for d, r in retried["destinations"].items() if d != failed}, {"present"})
        self.assertEqual({tag: registries.tags[tag] for tag in canonical}, canonical)

    def test_an_older_generation_is_never_copied_over_a_newer_promotion(self):
        registries = Registries()
        older = release_receipt(registries)
        newer = release_receipt(registries, start=3000)
        moved = publish.release_tag(RELEASE, "official", "client")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            error, saved = self.distribute(registries, newer, root, "newer.json")
            self.assertIsNone(error)
            distributed = dict(registries.tags)
            registries.creates.clear()
            # A retry of the older run after the newer one has moved every tag.
            error, stale = self.distribute(registries, older, root, "older.json")
            self.assertIsNone(error)
            self.assertEqual(registries.creates, [])
            self.assertEqual(registries.tags, distributed)
            self.assertEqual(set(stale["superseded"]), set(older["indexes"]))
            self.assertEqual(stale["superseded"][moved], {"accepted": older["indexes"][moved]["digest"],
                                                          "current": newer["indexes"][moved]["digest"]})
            self.assertEqual(stale["destinations"], {})
        # Only the tags a newer promotion moved are refused; the rest still copy.
        registries = Registries()
        receipt = release_receipt(registries)
        registries.add_index(REGISTRY, moved.split(":", 1)[1], digest(9999),
                             {"amd64": digest(9997), "arm64": digest(9998)})
        with tempfile.TemporaryDirectory() as temporary:
            error, saved = self.distribute(registries, receipt, Path(temporary))
        self.assertIsNone(error)
        self.assertEqual(set(saved["superseded"]), {moved})
        self.assertFalse([c for c in registries.creates if "ceph-testcontainers-client:official-" in c[5]])
        self.assertEqual(len(saved["destinations"]), 2 * (len(receipt["indexes"]) - 1))

    def test_destinations_keep_exactly_the_promoted_platforms(self):
        registries = Registries()
        receipt = release_receipt(registries, UNAVAILABLE_RELEASE, variant="debian-12")
        debian = "ghcr.io/jsyoo5b/ceph-testcontainers-all:debian12-" + UNAVAILABLE_RELEASE
        source = publish.release_tag(UNAVAILABLE_RELEASE, "debian-12", "all")
        self.assertEqual(len(receipt["indexes"][source]["manifests"]), 1)
        with tempfile.TemporaryDirectory() as temporary:
            error, saved = self.distribute(registries, receipt, Path(temporary))
        self.assertIsNone(error)
        self.assertEqual(saved["destinations"][debian]["platforms"], {"amd64": receipt["images"]["amd64"]["all"]})
        # A destination whose platform image did not arrive is not public.
        registries = Registries()
        receipt = release_receipt(registries, UNAVAILABLE_RELEASE, variant="ubuntu-22.04")
        dropped = "docker.io/jsyoo5b/ceph-testcontainers-all:ubuntu22.04-" + UNAVAILABLE_RELEASE
        registries.drop.add((dropped, "arm64"))
        with tempfile.TemporaryDirectory() as temporary:
            error, saved = self.distribute(registries, receipt, Path(temporary))
        self.assertIsInstance(error, publish.PublishError)
        self.assertEqual((saved["destinations"][dropped]["readback"], saved["destinations"][dropped]["public"]),
                         ("passed", "failed"))
        self.assertIn("linux/arm64", saved["destinations"][dropped]["error"])
        # A destination that reads back as another index fails its readback.
        registries = Registries()
        receipt = release_receipt(registries, variant="ubuntu-24.04")
        rewritten = "ghcr.io/jsyoo5b/ceph-testcontainers-cephfs:ubuntu24.04-" + RELEASE
        original = registries.run
        def rewrite(command):
            original(command)
            if command[5] == rewritten:
                registries.add_index("ghcr.io/jsyoo5b/ceph-testcontainers-cephfs", "ubuntu24.04-" + RELEASE, digest(7777),
                                     {"amd64": digest(7778), "arm64": digest(7779), "s390x": digest(7780)})
            return ""
        registries.run = rewrite
        with tempfile.TemporaryDirectory() as temporary:
            error, saved = self.distribute(registries, receipt, Path(temporary))
        self.assertIsInstance(error, publish.PublishError)
        self.assertEqual((saved["destinations"][rewritten]["readback"], saved["destinations"][rewritten]["public"]),
                         ("failed", "not_run"))

    def test_inconsistent_or_unpassed_receipts_are_refused_before_any_registry_access(self):
        registries = Registries()
        good = release_receipt(registries)
        tag = publish.release_tag(RELEASE, "official", "essential")
        mutations = (lambda r: r.update(status="promoting"),
                     lambda r: r["indexes"][tag]["manifests"].pop(),
                     lambda r: r["indexes"][tag]["manifests"][0].update(digest=digest(1)),
                     lambda r: r["indexes"][tag].update(digest="latest"),
                     lambda r: r["indexes"].pop(tag),
                     lambda r: r["images"].pop("arm64"))
        for mutation in mutations:
            receipt = json.loads(json.dumps(good)); mutation(receipt)
            with self.subTest(receipt=mutation), self.assertRaises(publish.PublishError):
                distribute.plan(receipt)
        helper = extension_receipt(registries)
        helper["images"]["netem"].pop("arm64")
        with self.assertRaises(publish.PublishError):
            distribute.plan(helper)
        helper = extension_receipt(registries)
        helper["extension"] = "unknown"
        with self.assertRaises(publish.PublishError):
            distribute.plan(helper)

    def test_a_helper_promotion_is_distributed_under_its_contract_version(self):
        registries = Registries()
        receipt = extension_receipt(registries, "capture")
        with tempfile.TemporaryDirectory() as temporary:
            error, saved = self.distribute(registries, receipt, Path(temporary))
        self.assertIsNone(error)
        self.assertEqual(set(saved["destinations"]), {"ghcr.io/jsyoo5b/ceph-testcontainers-capture:v1",
                                                      "docker.io/jsyoo5b/ceph-testcontainers-capture:v1"})
        self.assertEqual(saved["promotion"]["extension"], "capture")

    def test_health_compares_every_distributed_tag_with_its_canonical_tag(self):
        registries = Registries()
        published = [(release, variant) for release in publish.releases.published() for variant in publish.releases.published_architectures(release)]
        for n, (release, variant) in enumerate(published):
            release_receipt(registries, release, start=100000 + 100 * n, variant=variant)
        for n, extension in enumerate(publish.extensions().EXTENSIONS):
            extension_receipt(registries, extension, start=50000 + 100 * n)
        for source, value in distribute.published_mapping().items():
            for destination in value["destinations"]:
                registries.run(["docker", "buildx", "imagetools", "create", "--tag", destination,
                                REGISTRY + "@" + registries.tags[source]])
        with mock.patch.object(distribute, "anonymous", side_effect=registries.anonymous), mock.patch("sys.stdout"):
            distribute.health(SimpleNamespace())
        # A republished canonical tag whose distribution has not followed, a
        # private destination and a missing platform image are each reported.
        stale = publish.extension_tag("netem")
        registries.add_index(REGISTRY, stale.split(":", 1)[1], digest(99999), {"amd64": digest(99997),
                                                                               "arm64": digest(99998)})
        registries.private.add("docker.io/jsyoo5b/ceph-testcontainers-rgw")
        child = registries.indexes[registries.tags["ghcr.io/jsyoo5b/ceph-testcontainers-all:debian-" + RELEASE]]["arm64"]
        registries.present.discard(("ghcr.io/jsyoo5b/ceph-testcontainers-all", child))
        stderr = io.StringIO()
        with mock.patch.object(distribute, "anonymous", side_effect=registries.anonymous), mock.patch("sys.stdout"), \
                mock.patch("sys.stderr", stderr), self.assertRaises(publish.PublishError):
            distribute.health(SimpleNamespace())
        problems = stderr.getvalue().splitlines()
        self.assertEqual(len([p for p in problems if "ceph-testcontainers-netem:v1 is publicly read as" in p]), 2)
        self.assertEqual(len([p for p in problems if p.startswith("docker.io/jsyoo5b/ceph-testcontainers-rgw:")]),
                         sum(len(publish.releases.published_architectures(r)) for r in publish.releases.published()))
        self.assertIn("ghcr.io/jsyoo5b/ceph-testcontainers-all:debian-" + RELEASE
                      + ": the linux/arm64 image is not publicly readable (HTTP 404) (canonical "
                      + publish.release_tag(RELEASE, "debian", "all") + ")", problems)


class PublishedHealthTests(unittest.TestCase):
    source = REGISTRY + ":first"
    next_source = REGISTRY + ":second"
    repository = "docker.io/jsyoo5b/ceph-testcontainers-all"
    destination = repository + ":first"
    next_destination = repository + ":second"

    def bad_indexes(self):
        # The last child exists. Collapsing the two entries would hide the missing first child.
        good = index({"amd64": digest(2)})["manifests"][0]
        duplicate = dict(good, digest=digest(1))
        yield b"{"
        for value in (None, [], {}, {"manifests": None}, {"manifests": {}}, {"manifests": [None]},
                      {"manifests": [duplicate, good]}, {"manifests": [good, good]}):
            yield json.dumps(value).encode()
        for descriptor in ({}, dict(good, platform=None), dict(good, platform={"os": [], "architecture": "amd64"}),
                           dict(good, platform={"os": "linux", "architecture": []}), {"platform": good["platform"]},
                           dict(good, digest=None), dict(good, digest={}), dict(good, digest="sha256:bad")):
            yield json.dumps({"manifests": [descriptor]}).encode()

    def test_canonical_health_continues_after_each_invalid_index(self):
        tags = {self.source: ["amd64"], self.next_source: ["amd64", "arm64"]}
        responses = {self.next_source: json.dumps(index({"amd64": digest(3), "arm64": digest(4)})),
                     REGISTRY + "@" + digest(3): "{}", REGISTRY + "@" + digest(4): "{}"}
        for body in self.bad_indexes():
            responses[self.source] = body
            stderr = io.StringIO()
            with self.subTest(body=body), mock.patch.object(publish, "run", side_effect=lambda cmd: responses[cmd[-1]]) as run, \
                    mock.patch("sys.stdout"), mock.patch("sys.stderr", stderr):
                with self.assertRaises(publish.PublishError):
                    publish.check_tags(list(tags), tags)
                self.assertEqual([line.split(": ", 1)[0] for line in stderr.getvalue().splitlines()], [self.source])
                self.assertEqual([call.args[0][-1] for call in run.call_args_list],
                                 [self.source, self.next_source, REGISTRY + "@" + digest(3), REGISTRY + "@" + digest(4)])

    def test_canonical_health_keeps_counting_after_invalid_child_json(self):
        tags = {self.source: ["amd64"], self.next_source: ["amd64"]}
        responses = {self.source: json.dumps(index({"amd64": digest(1)})),
                     self.next_source: json.dumps(index({"amd64": digest(2)})),
                     REGISTRY + "@" + digest(1): "{", REGISTRY + "@" + digest(2): "{}"}
        with mock.patch.object(publish, "run", side_effect=lambda cmd: responses[cmd[-1]]), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr, self.assertRaises(publish.PublishError):
            publish.check_tags(list(tags), tags)
        self.assertIn(self.source + ": linux/amd64 image " + digest(1), stderr.getvalue())
        self.assertIn("1 present, 1 problems", stdout.getvalue())

    def test_distributed_health_reads_a_single_platform_child(self):
        registries = Registries()
        for reference in (self.source, self.destination):
            repository, tag = reference.rsplit(":", 1)
            registries.add_index(repository, tag, digest(10), {"amd64": digest(2)})
        mapping = {self.source: {"architectures": ["amd64"], "destinations": [self.destination]}}
        with mock.patch.object(distribute, "published_mapping", return_value=mapping), \
                mock.patch.object(distribute, "anonymous", side_effect=registries.anonymous), mock.patch("sys.stdout"):
            distribute.health(SimpleNamespace())
        self.assertIn(("anonymous", self.repository + "@" + digest(2)), registries.requests)

    def check_distributed(self, body, canonical=digest(10), destination=digest(10), child=digest(2)):
        mapping = {self.source: {"architectures": ["amd64"], "destinations": [self.destination]},
                   self.next_source: {"architectures": ["amd64", "arm64"], "destinations": [self.next_destination]}}
        responses = {self.source: (200, canonical, body), self.destination: (200, destination, b""),
                     self.repository + "@" + digest(1): (404, None, b""),
                     self.repository + "@" + digest(2): (200, child, b""),
                     self.next_source: (200, digest(11), json.dumps(index({"amd64": digest(3), "arm64": digest(4)})).encode()),
                     self.next_destination: (200, digest(11), b""),
                     self.repository + "@" + digest(3): (200, digest(3), b""),
                     self.repository + "@" + digest(4): (200, digest(4), b"")}
        stderr = io.StringIO()
        with mock.patch.object(distribute, "published_mapping", return_value=mapping), \
                mock.patch.object(distribute, "anonymous", side_effect=lambda ref, method="HEAD": responses[ref]) as read, \
                mock.patch("sys.stdout"), mock.patch("sys.stderr", stderr):
            with self.assertRaises(publish.PublishError):
                distribute.health(SimpleNamespace())
        self.assertEqual(len(stderr.getvalue().splitlines()), 1)
        self.assertIn(self.source, stderr.getvalue())
        read.assert_any_call(self.repository + "@" + digest(3))
        read.assert_any_call(self.repository + "@" + digest(4))
        return [call.args[0] for call in read.call_args_list]

    def test_distributed_health_continues_after_each_invalid_index(self):
        for body in self.bad_indexes():
            with self.subTest(body=body):
                self.assertNotIn(self.destination, self.check_distributed(body))

    def test_distributed_health_requires_identity_on_successful_reads(self):
        body = json.dumps(index({"amd64": digest(2)})).encode()
        for headers in ({"canonical": None, "destination": None}, {"canonical": "invalid", "destination": "invalid"},
                        {"destination": None}, {"child": None}):
            with self.subTest(headers=headers):
                self.check_distributed(body, **headers)


OTHER_RELEASE = UNAVAILABLE_RELEASE
SUBJECT, OTHER_SUBJECT = "official-" + RELEASE, "official-" + OTHER_RELEASE


def artifact(root, *receipts):
    """A promotion artifact, here with one directory for each receipt."""
    for receipt in receipts:
        publish.save(root / "promotions" / distribute.subject_of(receipt) / "promotion.json", receipt)
    return root / "promotions"


def destinations(release):
    return {d for value in distribute.release_mapping(release, "official").values() for d in value["destinations"]}


class SingleVersionTests(unittest.TestCase):
    """One base of one release per distribution, chosen from an artifact that may hold
    several, with bounded handling of registry throttling."""

    def test_bulk_empty_or_unknown_subjects_are_refused_before_any_artifact_or_registry_read(self):
        registries = Registries()
        for bad in ("", "all", "ALL", "19.2.7,20.2.5", "19.2.7 20.2.5", "19.2.*", "*", "19.2", "19.2.99",
                    " 19.2.7", "19.2.7\n", "latest", "netem,capture", "unknown",
                    RELEASE, "official", "official-", "official-all", "official-19.2.99", "alpine-3.24-" + RELEASE, "debian-" + RELEASE,
                    "debian-12-18.2.0", "official-20.2.5,20.2.6"):
            with self.subTest(subject=bad), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                # The artifact does not even exist: admission fails first.
                error, saved, _ = run_distribution(registries, root, bad, promotions=root / "absent")
                self.assertIsInstance(error, publish.PublishError)
                self.assertIsNone(saved)
        for run in ("", "latest", "123-1", "1 2", "$(true)"):
            with self.subTest(run=run), self.assertRaises(publish.PublishError):
                distribute.admit(SUBJECT, run)
            with self.subTest(progress=run), self.assertRaises(publish.PublishError):
                distribute.admit(SUBJECT, "1", run)
        self.assertEqual(distribute.admit(SUBJECT, "48452196725", "48452196725"), SUBJECT)
        self.assertEqual(distribute.admit("netem", "1"), "netem")
        self.assertEqual(registries.requests, [])
        # The command line refuses the same before reading anything.
        for argv in (["admit", "--subject", "all", "--source-run", "1"],
                     ["admit", "--subject", "19.2.7,20.2.5", "--source-run", "1"],
                     ["admit", "--subject", SUBJECT, "--source-run", "1", "--progress-run", "x"]):
            with self.subTest(argv=argv), self.assertRaises(publish.PublishError), mock.patch("sys.stdout"):
                distribute.main(argv)

    def test_one_release_is_selected_from_a_multi_release_artifact(self):
        registries = Registries()
        selected = release_receipt(registries)
        other = release_receipt(registries, OTHER_RELEASE, start=3000)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact(root, selected, other)
            error, saved, _ = run_distribution(registries, root, SUBJECT)
        self.assertIsNone(error)
        self.assertEqual(saved["status"], "complete")
        self.assertEqual((saved["promotion"]["release"], saved["promotion"]["variant"]), (RELEASE, "official"))
        self.assertEqual(saved["distribution_run"], "900-1")
        # Only the selected release's destinations are read, copied and verified.
        self.assertEqual(set(saved["destinations"]), destinations(RELEASE))
        self.assertEqual({c[5] for c in registries.creates}, destinations(RELEASE))
        self.assertEqual(registries.targets() - destinations(RELEASE),
                         {d.rsplit(":", 1)[0] for d in destinations(RELEASE)})
        self.assertFalse([r for _, r in registries.requests if "-" + OTHER_RELEASE in r or ":" + OTHER_RELEASE in r])
        self.assertFalse(destinations(OTHER_RELEASE) & set(registries.tags))

    def test_missing_ambiguous_foreign_or_unpassed_promotions_are_refused(self):
        registries = Registries()
        receipt = release_receipt(registries)
        other = release_receipt(registries, OTHER_RELEASE, start=3000)
        cases = {"missing": (lambda root: artifact(root, other), "123", "holds no promotion"),
                 "ambiguous": (lambda root: (artifact(root, receipt), publish.save(
                     root / "promotions" / "copy" / "promotion.json", receipt)), "123", "2 promotions"),
                 "another run": (lambda root: artifact(root, receipt), "124", "was made by run 123-1"),
                 "not passed": (lambda root: artifact(root, dict(receipt, status="promoting")), "123",
                                "has not passed")}
        for name, (prepare, source_run, message) in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                prepare(root)
                error, saved, _ = run_distribution(registries, root, SUBJECT, source_run=source_run)
                self.assertIsInstance(error, publish.PublishError)
                self.assertIn(message, str(error))
                self.assertIsNone(saved)
        self.assertEqual(registries.requests, [])

    def test_a_throttled_release_is_retried_alone_and_reuses_its_verified_destinations(self):
        registries = Registries()
        receipt = release_receipt(registries)
        other = release_receipt(registries, OTHER_RELEASE, start=3000)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact(root, receipt, other)
            # The other release was distributed by the same run before.
            error, other_saved, _ = run_distribution(registries, root, OTHER_SUBJECT, "other.json")
            self.assertIsNone(error)
            other_bytes = (root / "other.json").read_bytes()
            # Docker Hub answers every request with HTTP 429 and no Retry-After.
            registries.always_429.add("docker.io")
            registries.requests.clear()
            registries.creates.clear()
            error, first, sleeps = run_distribution(registries, root, SUBJECT, "first.json")
            self.assertIn("throttled", str(error))
            self.assertEqual(first["status"], "incomplete")
            hub = {d for d in destinations(RELEASE) if d.startswith("docker.io/")}
            self.assertEqual({d for d, r in first["destinations"].items() if r["status"] == "passed"},
                             destinations(RELEASE) - hub)
            self.assertEqual({(r["copy"], r["status"]) for d, r in first["destinations"].items() if d in hub},
                             {("throttled", "throttled")})
            # A throttled lookup never became a copy, and once the bound was
            # exhausted no further Docker Hub request was made.
            self.assertFalse([c for c in registries.creates if c[5].startswith("docker.io/")])
            self.assertEqual(len([r for r in registries.requests if r[1].startswith("docker.io/")]),
                             distribute.THROTTLE_RETRIES + 1)
            self.assertEqual(sleeps, [30, 60, 120, 240, 300])
            self.assertEqual(first["throttling"]["docker.io"]["waited"], 750)
            self.assertIn("exhausted", first["throttling"]["docker.io"])
            # A record of another generation names the same destinations as passed.
            foreign = json.loads(json.dumps(first))
            foreign["promotion"]["sha256"] = "0" * 64
            for record in foreign["destinations"].values():
                record.update(status="passed", copy="copied", readback="passed", public="passed")
            progress = root / "progress"
            publish.save(progress / "distributions-releases" / RELEASE / "distribution.json", first)
            publish.save(progress / "distributions-old" / RELEASE / "distribution.json", foreign)
            publish.save(progress / "distributions-releases" / OTHER_RELEASE / "distribution.json", other_saved)
            # The retry selects the same release only, after the limit cleared.
            registries.always_429.clear()
            registries.requests.clear()
            registries.creates.clear()
            error, retried, sleeps = run_distribution(registries, root, SUBJECT, "retry.json", progress)
            self.assertIsNone(error)
            self.assertEqual(sleeps, [])
            self.assertEqual(retried["status"], "complete")
            self.assertEqual(set(retried["progress"]["reused"]), destinations(RELEASE) - hub)
            self.assertEqual(sorted(retried["progress"]["ignored"]),
                             ["distributions-old/" + RELEASE + "/distribution.json",
                              "distributions-releases/" + OTHER_RELEASE + "/distribution.json"])
            # Only the throttled destinations were requested and copied; the
            # canonical tags were read again to refuse a newer generation.
            self.assertEqual(registries.targets(), {d.rsplit(":", 1)[0] for d in hub} | hub)
            self.assertEqual({c[5] for c in registries.creates}, hub)
            for destination in hub:
                self.assertEqual((retried["destinations"][destination]["copy"],
                                  retried["destinations"][destination]["public"]), ("copied", "passed"))
            for destination in destinations(RELEASE) - hub:
                self.assertEqual(retried["destinations"][destination]["reused_from"],
                                 {"distribution_run": "900-1", "started_at": first["started_at"]})
            # The other release's result is untouched.
            self.assertEqual((root / "other.json").read_bytes(), other_bytes)
            self.assertFalse(registries.targets() & destinations(OTHER_RELEASE))

    def test_reused_progress_never_crosses_a_newer_generation(self):
        registries = Registries()
        older = release_receipt(registries)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact(root, older)
            error, first, _ = run_distribution(registries, root, SUBJECT, "first.json")
            self.assertIsNone(error)
            progress = root / "progress"
            publish.save(progress / RELEASE / "distribution.json", first)
            # A newer promotion moves every canonical tag of the release.
            release_receipt(registries, start=3000)
            registries.creates.clear()
            error, stale, _ = run_distribution(registries, root, SUBJECT, "stale.json", progress)
        self.assertIsNone(error)
        self.assertEqual(registries.creates, [])
        self.assertEqual(set(stale["superseded"]), set(older["indexes"]))
        self.assertEqual((stale["destinations"], stale["progress"]["reused"]), ({}, []))
        # A same-generation record whose digest differs from the receipt is not reused.
        registries = Registries()
        receipt = release_receipt(registries)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact(root, receipt)
            error, first, _ = run_distribution(registries, root, SUBJECT, "first.json")
            altered = next(iter(first["destinations"]))
            first["destinations"][altered]["digest"] = digest(1)
            publish.save(root / "progress" / "distribution.json", first)
            error, retried, _ = run_distribution(registries, root, SUBJECT, "retry.json", root / "progress")
        self.assertIsNone(error)
        self.assertNotIn(altered, retried["progress"]["reused"])
        self.assertEqual(len(retried["progress"]["reused"]), len(destinations(RELEASE)) - 1)
        self.assertEqual(retried["destinations"][altered]["copy"], "present")

    def test_throttling_waits_as_the_registry_asks_and_then_recovers(self):
        registries = Registries()
        receipt = release_receipt(registries)
        lookup = "docker.io/jsyoo5b/ceph-testcontainers-essential:official-" + RELEASE
        readback = "docker.io/jsyoo5b/ceph-testcontainers-client:official-" + RELEASE
        registries.throttle[("anonymous", lookup)] = [7, 7]
        # The readback failure of the 19.2.7 distribution: imagetools inspect.
        registries.throttle[("inspect", readback)] = [None]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact(root, receipt)
            error, saved, sleeps = run_distribution(registries, root, SUBJECT)
        self.assertIsNone(error)
        self.assertEqual(sleeps, [7, 7, 30])
        self.assertEqual(saved["throttling"]["docker.io"], {"throttled": 3, "waited": 44})
        self.assertEqual(saved["destinations"][lookup]["copy"], "copied")
        self.assertEqual(saved["destinations"][readback]["readback"], "passed")
        # The lookup was repeated, not turned into a copy while throttled.
        self.assertEqual([r for r in registries.requests if r[1] == lookup][:4],
                         [("anonymous", lookup)] * 3 + [("create", lookup)])

    def test_a_retry_after_beyond_the_bound_or_a_spent_budget_ends_as_throttled(self):
        registries = Registries()
        receipt = release_receipt(registries)
        first = "docker.io/jsyoo5b/ceph-testcontainers-essential:official-" + RELEASE
        registries.throttle[("anonymous", first)] = [distribute.THROTTLE_WAIT + 1]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact(root, receipt)
            error, saved, sleeps = run_distribution(registries, root, SUBJECT)
        self.assertIsInstance(error, publish.PublishError)
        self.assertEqual(sleeps, [])
        self.assertIn("exceeds the 300s wait bound", saved["destinations"][first]["error"])
        hub = {d for d in saved["destinations"] if d.startswith("docker.io/")}
        self.assertEqual({saved["destinations"][d]["status"] for d in hub}, {"throttled"})
        # Only the first Docker Hub destination was requested; GHCR went on.
        self.assertEqual([r for r in registries.requests if r[1].startswith("docker.io/")], [("anonymous", first)])
        self.assertEqual({r["status"] for d, r in saved["destinations"].items() if d not in hub}, {"passed"})
        # A budget smaller than the next wait stops at once as well.
        registries = Registries()
        receipt = release_receipt(registries)
        registries.throttle[("anonymous", first)] = [60, 60]
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(distribute, "THROTTLE_BUDGET", 100):
            root = Path(temporary)
            artifact(root, receipt)
            error, saved, sleeps = run_distribution(registries, root, SUBJECT)
        self.assertEqual(sleeps, [60])
        self.assertIn("throttling budget is spent", saved["destinations"][first]["error"])
        # A throttled canonical read is unverified, never copied.
        registries = Registries()
        receipt = release_receipt(registries)
        registries.always_429.add("ghcr.io")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact(root, receipt)
            error, saved, _ = run_distribution(registries, root, SUBJECT)
        self.assertEqual(saved["status"], "incomplete")
        self.assertEqual(set(saved["unverified"]), set(receipt["indexes"]))
        self.assertEqual((registries.creates, saved["destinations"]), ([], {}))

    def test_retry_after_values(self):
        now = distribute.datetime(2026, 12, 10, 5, 25, tzinfo=distribute.timezone.utc)
        self.assertEqual(distribute.retry_after("120", now), 120)
        self.assertEqual(distribute.retry_after("Thu, 10 Dec 2026 05:26:30 GMT", now), 90)
        self.assertEqual(distribute.retry_after("Thu, 10 Dec 2026 05:20:00 GMT", now), 0)
        for value in (None, "", "soon", "-5", "1.5"):
            self.assertIsNone(distribute.retry_after(value, now))


class Response(io.BytesIO):
    def __init__(self, body=b"", headers=None, status=200):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def refused(url, challenge='Bearer realm="https://auth.example/token",service="registry.example"'):
    return urllib.error.HTTPError(url, 401, "Unauthorized", {"WWW-Authenticate": challenge}, None)


class AnonymousReadTests(unittest.TestCase):
    def setUp(self):
        distribute._tokens.clear()
        self.addCleanup(distribute._tokens.clear)

    def test_an_anonymous_token_is_requested_for_the_repository_and_reused(self):
        requests = []
        tokens = iter(["first"])
        def urlopen(request, timeout):
            if isinstance(request, str):
                requests.append(("token", request))
                return Response(json.dumps({"token": next(tokens)}).encode())
            requests.append((request.get_method(), request.full_url, request.headers.get("Authorization")))
            if request.headers.get("Authorization") is None:
                raise refused(request.full_url)
            return Response(headers={"Docker-Content-Digest": digest(1)})
        with mock.patch("urllib.request.urlopen", side_effect=urlopen):
            self.assertEqual(distribute.anonymous("docker.io/jsyoo5b/ceph-testcontainers-netem:v1")[:2], (200, digest(1)))
            self.assertEqual(distribute.anonymous("docker.io/jsyoo5b/ceph-testcontainers-netem@" + digest(1))[:2],
                             (200, digest(1)))
        self.assertEqual(requests[0], ("HEAD", "https://registry-1.docker.io/v2/jsyoo5b/ceph-testcontainers-netem/manifests/v1", None))
        self.assertEqual(requests[1], ("token", "https://auth.example/token?service=registry.example&scope="
                                       "repository%3Ajsyoo5b%2Fceph-testcontainers-netem%3Apull"))
        self.assertEqual(requests[2][2], "Bearer first")
        # The token is reused, and no credential beyond it is ever sent.
        self.assertEqual(requests[3], ("HEAD", "https://registry-1.docker.io/v2/jsyoo5b/ceph-testcontainers-netem/manifests/"
                                       + digest(1), "Bearer first"))
        self.assertEqual(len(requests), 4)

    def test_an_expired_token_is_renewed_once_and_a_private_repository_is_refused(self):
        distribute._tokens[("ghcr.io", "jsyoo5b/ceph-testcontainers-rgw")] = "expired"
        issued = []
        def urlopen(request, timeout):
            if isinstance(request, str):
                issued.append(request)
                return Response(json.dumps({"token": "renewed"}).encode())
            raise refused(request.full_url, 'Bearer realm="https://ghcr.io/token",service="ghcr.io"')
        with mock.patch("urllib.request.urlopen", side_effect=urlopen):
            self.assertEqual(distribute.anonymous("ghcr.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4"),
                             (401, None, b""))
        self.assertEqual(len(issued), 1)
        def missing(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=missing):
            self.assertEqual(distribute.anonymous("ghcr.io/jsyoo5b/ceph-testcontainers-rgw:none")[0], 404)
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")), \
                self.assertRaises(publish.PublishError):
            distribute.anonymous("ghcr.io/jsyoo5b/ceph-testcontainers-rgw:none")


    def test_http_429_is_throttling_not_a_missing_tag(self):
        def throttled(request, timeout):
            raise urllib.error.HTTPError(getattr(request, "full_url", request), 429, "Too Many Requests",
                                         {"Retry-After": "42"}, None)
        with mock.patch("urllib.request.urlopen", side_effect=throttled), \
                self.assertRaises(distribute.Throttled) as raised:
            distribute.anonymous("docker.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4")
        self.assertEqual(raised.exception.retry_after, 42)
        # The anonymous token request can be throttled too.
        def token_throttled(request, timeout):
            if isinstance(request, str):
                raise urllib.error.HTTPError(request, 429, "Too Many Requests", {}, None)
            raise refused(request.full_url)
        with mock.patch("urllib.request.urlopen", side_effect=token_throttled), \
                self.assertRaises(distribute.Throttled) as raised:
            distribute.anonymous("docker.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4")
        self.assertIsNone(raised.exception.retry_after)

    def test_a_registry_command_answering_429_is_throttling(self):
        def inspect(reference):
            raise publish.PublishError("Command failed: docker buildx imagetools inspect " + reference
                                       + "\nERROR: toomanyrequests: You have reached your pull rate limit")
        with self.assertRaises(distribute.Throttled):
            distribute.registry_command(inspect, "docker.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4")
        def denied(reference):
            raise publish.PublishError("Command failed: denied: requested access to the resource is denied")
        with self.assertRaises(publish.PublishError) as raised:
            distribute.registry_command(denied, "docker.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4")
        self.assertNotIsInstance(raised.exception, distribute.Throttled)

if __name__ == "__main__":
    unittest.main()
