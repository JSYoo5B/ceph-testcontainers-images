"""Publish staged images to a fake GHCR and Docker Hub."""
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from ci import publish, registry
from ci.tests.test_publish import RELEASE, UNAVAILABLE_RELEASE, candidates, digest
from ci.tests.test_publish_extension import extension_candidates

GHCR, HUB = publish.releases.NAMESPACES


class Registries:
    """The registry on the runner, GHCR and Docker Hub: the tags of each, the
    manifests that each repository holds and the content of every index."""

    def __init__(self):
        self.tags, self.indexes, self.present = {}, {}, set()
        # Registries or tags that refuse an upload, private repositories, and
        # registries that answer every request with HTTP 429.
        self.failing, self.private, self.throttled = set(), set(), set()
        self.uploads, self.requests, self.verified = [], [], []

    def answer(self, reference):
        self.requests.append(reference)
        if reference.split("/", 1)[0] in self.throttled:
            raise registry.Throttled("HTTP 429")

    def put_index(self, repository, platforms, annotations):
        value = digest(sum(map(ord, repository + json.dumps([platforms, annotations]))) + 10 ** 6)
        self.indexes[value] = {"annotations": annotations, "manifests": [
            {"platform": {"os": "linux", "architecture": a}, "digest": d} for a, d in platforms.items()]}
        self.present |= {(repository, value)} | {(repository, d) for d in platforms.values()}
        return value

    def resolve(self, reference):
        if "@" in reference:
            return reference.split("@")[1] if tuple(reference.split("@")) in self.present else None
        return self.tags.get(reference)

    def run(self, command):
        assert command[:5] == ["docker", "buildx", "imagetools", "create", "--tag"], command
        destination, source = command[5:]
        self.answer(destination)
        if self.failing & {destination, destination.split("/", 1)[0]}:
            raise publish.PublishError("denied: requested access to the resource is denied")
        self.uploads.append((destination, source))
        value, repository = self.resolve(source), destination.rsplit(":", 1)[0]
        self.tags[destination] = value
        self.present |= {(repository, value)} | {(repository, m["digest"]) for m in self.indexes[value]["manifests"]}
        return ""

    def manifest(self, reference):
        self.answer(reference)
        return {"digest": self.resolve(reference)}

    def raw_manifest(self, reference):
        self.answer(reference)
        return self.indexes[self.resolve(reference)]

    def anonymous(self, reference, method="HEAD"):
        self.answer(reference)
        value = self.resolve(reference)
        if self.private & {reference.split("@")[0], reference.rsplit(":", 1)[0]}:
            return 401, None, b""
        if value is None:
            return 404, None, b""
        return 200, value, json.dumps(self.indexes[value]).encode() if method == "GET" else b""

    def patched(self):
        patches = mock.patch.multiple(publish, run=self.run, manifest=self.manifest, raw_manifest=self.raw_manifest,
                                      verify_image=lambda entry: self.verified.append(entry["digest"]))
        access = mock.patch.multiple(registry, anonymous=self.anonymous, put_index=self.put_index, local=mock.MagicMock())
        return patches, access, mock.patch.object(registry.time, "sleep")


def stage(root, subject, run_id="123-1"):
    """The downloaded artifacts of the stage jobs of one subject."""
    variant, release = publish.admit(subject)
    if release:
        candidates(root, release, variant, publish.releases.architectures(release, variant))
    else:
        extension_candidates(root, extension=subject)
    for path in root.rglob("*candidate.json"):
        publish.save(path, dict(json.loads(path.read_text()), run_id=run_id))
        blob = path.parent / "registry" / path.parent.name
        blob.parent.mkdir()
        blob.write_text("layer")


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.registries = Registries()

    def publish(self, subject, run_id="123-1", candidates_of=None):
        """Returns the error, if any, and the saved result."""
        directory = self.root / "candidates" / (candidates_of or run_id)
        if not directory.exists():
            stage(directory, subject, run_id)
        args = SimpleNamespace(subject=subject, candidates=directory, revision="a" * 40, run_id=run_id,
                               output=self.root / run_id / "publication.json", github_output=self.root / run_id / "outputs")
        first, second, third = self.registries.patched()
        with first, second, third, mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            try:
                publish.publish(args)
                error = None
            except publish.PublishError as raised:
                error = str(raised)
        return error, json.loads(args.output.read_text())

    def test_every_role_is_published_by_digest_in_its_own_repository_on_both_registries(self):
        error, saved = self.publish("official-" + RELEASE)
        self.assertIsNone(error)
        self.assertEqual(saved["status"], "passed")
        expected = {namespace + "/ceph-testcontainers-" + role + ":official-" + RELEASE
                    for namespace in (GHCR, HUB) for role in publish.active_roles("official")}
        # Nothing else is written: no combined package, candidate or platform tag.
        self.assertEqual({destination for destination, _ in self.registries.uploads}, expected)
        self.assertEqual(set(self.registries.tags), expected)
        for destination, source in self.registries.uploads:
            self.assertEqual(source, "localhost:5000/" + destination.rsplit("/", 1)[1].split(":")[0] + "@"
                             + saved["destinations"][destination]["digest"])
        for role in publish.active_roles("official"):
            tag = "/ceph-testcontainers-" + role + ":official-" + RELEASE
            self.assertEqual(self.registries.tags[GHCR + tag], self.registries.tags[HUB + tag])
            index = self.registries.indexes[self.registries.tags[GHCR + tag]]
            self.assertEqual({m["platform"]["architecture"]: m["digest"] for m in index["manifests"]}, saved["images"][role])
            self.assertEqual(index["annotations"]["org.opencontainers.image.description"], publish.DESCRIPTIONS[role])
        # Each staged image is compared with the tested one before any upload.
        self.assertEqual(len(self.registries.verified), 2 * len(publish.active_roles("official")))
        # The files of both platforms are served together.
        self.assertEqual(sorted(p.name for p in (self.root / "123-1" / "registry").iterdir()),
                         ["official-amd64", "official-arm64"])

    def test_a_helper_is_published_under_its_contract_version(self):
        error, saved = self.publish("capture")
        self.assertIsNone(error)
        self.assertEqual(set(self.registries.tags), {GHCR + "/ceph-testcontainers-capture:v1",
                                                     HUB + "/ceph-testcontainers-capture:v1"})
        output = (self.root / "123-1" / "outputs").read_text()
        self.assertEqual(json.loads(output.split("=", 1)[1]), {"capture": saved["images"]["capture"]})
        self.assertIn(saved["images"]["capture"]["arm64"],
                      publish.published_reference("capture", "arm64", output.split("=", 1)[1]))

    def test_an_unavailable_platform_is_not_listed(self):
        error, saved = self.publish("debian-12-" + UNAVAILABLE_RELEASE)
        self.assertIsNone(error)
        self.assertEqual({tuple(platforms) for platforms in saved["images"].values()}, {("amd64",)})
        self.assertIn(GHCR + "/ceph-testcontainers-all:debian12-" + UNAVAILABLE_RELEASE, self.registries.tags)

    def test_a_failed_registry_is_repeated_alone_from_the_same_images(self):
        for broken in ("failing", "throttled"):
            with self.subTest(broken=broken):
                self.setUp()
                getattr(self.registries, broken).add("docker.io")
                error, saved = self.publish("official-" + RELEASE)
                self.assertIn("7 of 14 tags were not published", error)
                self.assertEqual(saved["status"], "incomplete")
                self.assertEqual({d.split("/")[0]: r["status"] for d, r in saved["destinations"].items()},
                                 {"ghcr.io": "passed", "docker.io": "failed" if broken == "failing" else "throttled"})
                if broken == "throttled":
                    # The bound of the first request ends the registry.
                    self.assertEqual(len([r for r in self.registries.requests if r.startswith("docker.io/")]),
                                     registry.THROTTLE_RETRIES + 1)
                published = dict(self.registries.tags)
                getattr(self.registries, broken).clear()
                self.registries.uploads.clear()
                # The next attempt of the job reads the artifacts of the first.
                error, saved = self.publish("official-" + RELEASE, "123-2", "123-1")
                self.assertIsNone(error)
                self.assertEqual({d.split("/")[0] for d, _ in self.registries.uploads}, {"docker.io"})
                self.assertEqual({r["upload"] for d, r in saved["destinations"].items() if d.startswith(GHCR)}, {"present"})
                for tag, value in published.items():
                    self.assertEqual((self.registries.tags[tag], self.registries.tags[tag.replace(GHCR, HUB)]), (value, value))

    def test_one_refused_tag_or_private_repository_does_not_stop_the_others(self):
        refused = HUB + "/ceph-testcontainers-rgw:official-" + RELEASE
        self.registries.failing.add(refused)
        self.registries.private.add(GHCR + "/ceph-testcontainers-all")
        error, saved = self.publish("official-" + RELEASE)
        self.assertIn("2 of 14", error)
        record = saved["destinations"][refused]
        self.assertEqual((record["upload"], record["readback"]), ("failed", "not_run"))
        self.assertIn("denied", record["error"])
        # Nothing is uploaded where an anonymous client is refused.
        private = GHCR + "/ceph-testcontainers-all:official-" + RELEASE
        self.assertIn("HTTP 401", saved["destinations"][private]["error"])
        self.assertNotIn(private, self.registries.tags)

    def test_a_retry_of_an_older_run_never_replaces_a_newer_publication(self):
        self.registries.failing.add("docker.io")
        self.publish("netem", "123-1")
        self.registries.failing.clear()
        self.assertIsNone(self.publish("netem", "124-1")[0])
        published = dict(self.registries.tags)
        # One registry with the newer index is enough to refuse both.
        del self.registries.tags[HUB + "/ceph-testcontainers-netem:v1"]
        self.registries.uploads.clear()
        error, _ = self.publish("netem", "123-2", "123-1")
        self.assertIn("A newer run has published " + GHCR + "/ceph-testcontainers-netem:v1", error)
        self.assertEqual(self.registries.uploads, [])
        self.assertEqual(self.registries.tags[GHCR + "/ceph-testcontainers-netem:v1"],
                         published[GHCR + "/ceph-testcontainers-netem:v1"])
        # A tag from before the runs were recorded is replaced.
        self.setUp()
        old = self.registries.put_index("old", {"amd64": digest(1)}, {})
        self.registries.tags[GHCR + "/ceph-testcontainers-netem:v1"] = old
        error, saved = self.publish("netem")
        self.assertIsNone(error)
        self.assertEqual(saved["destinations"][GHCR + "/ceph-testcontainers-netem:v1"]["previous"], old)

    def test_only_a_missing_tag_is_absent_and_an_unreadable_one_is_never_replaced(self):
        tags = [namespace + "/ceph-testcontainers-netem:v1" for namespace in (GHCR, HUB)]
        self.publish("netem", "123-1")
        self.assertIsNone(self.publish("netem", "124-1")[0])
        published, anonymous = dict(self.registries.tags), self.registries.anonymous
        for answer in ((503, None, b""), (403, None, b""), (200, None, b""), (200, "sha256:bad", b"")):
            for run_id in ("123-2", "125-1"):
                with self.subTest(answer=answer, run_id=run_id):
                    self.registries.uploads.clear()
                    # Only the first read of each tag fails; its readback would pass.
                    broken = set(tags)

                    def read(reference, method="HEAD"):
                        if reference in broken:
                            broken.remove(reference)
                            return answer
                        return anonymous(reference, method)
                    with mock.patch.object(self.registries, "anonymous", read):
                        error, saved = self.publish("netem", run_id, run_id.split("-")[0] + "-1")
                    self.assertIsNotNone(error)
                    self.assertEqual({record["status"] for record in saved["destinations"].values()}, {"failed"})
                    self.assertEqual((self.registries.uploads, self.registries.tags), ([], published))

    def test_a_retry_writes_nothing_while_one_registry_can_hide_a_newer_run(self):
        self.registries.failing.add("docker.io")
        self.publish("netem", "123-1")
        self.publish("netem", "124-1")
        self.registries.failing.clear()
        self.registries.uploads.clear()
        self.registries.throttled.add("ghcr.io")
        error, _ = self.publish("netem", "123-2", "123-1")
        self.assertIn("Cannot rule out a newer publication", error)
        self.assertEqual(self.registries.uploads, [])
        # The newer run completes once both registries answer.
        self.registries.throttled.clear()
        self.assertIsNone(self.publish("netem", "124-2", "124-1")[0])
        self.assertEqual(len(set(self.registries.tags.values())), 1)

    def test_a_subject_is_exactly_one_base_of_a_release_or_one_helper(self):
        self.assertEqual(publish.admit("ubuntu-24.04-" + RELEASE), ("ubuntu-24.04", RELEASE))
        self.assertEqual(publish.admit("netem"), ("netem", None))
        for bad in ("", "all", "19.2.7", "official", "official-", "official-all", "official-19.2.99", "official-19.2.*",
                    "official-20.2.5,20.2.6", "official-19.2.7\n", "netem,capture", "unknown",
                    "alpine-3.24-" + RELEASE, "debian-" + RELEASE, "debian-12-18.2.0"):
            with self.subTest(subject=bad), self.assertRaises(publish.PublishError):
                publish.admit(bad)

    def test_every_repository_has_a_description_that_docker_hub_accepts(self):
        self.assertEqual(set(publish.DESCRIPTIONS),
                         {*publish.releases.ROLES, *publish.releases.OPTIONAL_ROLES, *publish.extensions().EXTENSIONS})
        for name, text in publish.DESCRIPTIONS.items():
            with self.subTest(repository=name):
                self.assertLessEqual(len(text), 100)


class PublishedHealthTests(unittest.TestCase):
    first, second = GHCR + "/ceph-testcontainers-all:first", GHCR + "/ceph-testcontainers-all:second"

    def setUp(self):
        self.registries = Registries()
        for n, tag in enumerate((self.first, self.second)):
            for namespace in (GHCR, HUB):
                repository = namespace + "/ceph-testcontainers-all"
                self.registries.tags[tag.replace(GHCR, namespace)] = self.registries.put_index(
                    repository, {"amd64": digest(2 * n + 1), "arm64": digest(2 * n + 2)}, {})
        # One content has one digest on both registries.
        for tag in (self.first, self.second):
            value = self.registries.tags[tag]
            self.registries.tags[tag.replace(GHCR, HUB)] = value
            self.registries.present.add((HUB + "/ceph-testcontainers-all", value))

    def problems(self, **answers):
        """The problems of both tags; answers replace that of one reference."""
        anonymous, stderr = self.registries.anonymous, io.StringIO()

        def read(reference, method="HEAD"):
            return answers.get("answers", {}).get(reference) or anonymous(reference, method)
        with mock.patch.object(registry, "anonymous", side_effect=read), mock.patch("sys.stdout"), \
                mock.patch("sys.stderr", stderr):
            try:
                publish.check_tags({self.first: ("amd64", "arm64"), self.second: ("amd64", "arm64")})
            except publish.PublishError:
                pass
        return stderr.getvalue().splitlines()

    def test_complete_public_tags_with_one_index_on_both_registries_pass(self):
        self.assertEqual(self.problems(), [])
        self.assertIn(HUB + "/ceph-testcontainers-all@" + digest(4), self.registries.requests)

    def test_each_defect_of_a_tag_is_reported_without_stopping_the_others(self):
        hub = self.first.replace(GHCR, HUB)
        child = HUB + "/ceph-testcontainers-all@" + digest(2)
        for name, answers, expected in (
                ("another index", {hub: (200, digest(99), b"")}, hub + " is publicly read as " + digest(99)),
                ("no digest", {hub: (200, None, b"")}, hub + " is publicly read as None"),
                ("missing tag", {hub: (404, None, b"")}, hub + " is not publicly readable (HTTP 404)"),
                ("private", {self.first: (401, None, b"")}, self.first + ": not publicly readable (HTTP 401)"),
                ("missing platform image", {child: (404, None, b"")}, hub + ": the linux/arm64 image is not")):
            with self.subTest(name):
                found = self.problems(answers=answers)
                self.assertEqual(len(found), 1)
                self.assertTrue(found[0].startswith(expected), found)

    def test_an_invalid_index_is_reported_without_stopping_the_others(self):
        good = {"platform": {"os": "linux", "architecture": "amd64"}, "digest": digest(1)}
        arm = {"platform": {"os": "linux", "architecture": "arm64"}, "digest": digest(2)}
        bad = [None, [], {}, {"manifests": None}, {"manifests": {}}, {"manifests": [None]}, {"manifests": [good]},
               {"manifests": [good, good]}, {"manifests": [good, dict(good, digest=digest(3)), arm]}]
        bad += [{"manifests": [good, descriptor]} for descriptor in (
            {}, dict(arm, platform=None), dict(arm, platform={"os": [], "architecture": "arm64"}),
            dict(arm, platform={"os": "linux", "architecture": []}), {"platform": arm["platform"]},
            dict(arm, digest=None), dict(arm, digest={}), dict(arm, digest="sha256:bad"))]
        for body in [b"{", *(json.dumps(value).encode() for value in bad)]:
            with self.subTest(body=body):
                found = self.problems(answers={self.first: (200, digest(9), body)})
                self.assertEqual([line.split(": ", 1)[0] for line in found], [self.first])


if __name__ == "__main__":
    unittest.main()
