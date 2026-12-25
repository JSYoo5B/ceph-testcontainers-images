import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error

from ci import registry


def digest(number):
    return "sha256:" + ("%064x" % number)


class ThrottlingTests(unittest.TestCase):
    def call(self, answers, budget=registry.THROTTLE_BUDGET):
        """Answer the calls of one registry in order: a wait raises HTTP 429."""
        sleeps, answers = [], iter(answers)

        def action():
            answer = next(answers)
            if isinstance(answer, tuple):
                raise registry.Throttled("throttled", *answer)
            return answer
        pacer = registry.Pacer(sleeps.append)
        with mock.patch.object(registry, "THROTTLE_BUDGET", budget), mock.patch("sys.stdout"):
            try:
                return pacer, sleeps, pacer.call("docker.io", action)
            except registry.Exhausted as error:
                return pacer, sleeps, error

    def test_throttling_waits_as_the_registry_asks_and_then_recovers(self):
        pacer, sleeps, value = self.call([(7,), (None,), "answer"])
        self.assertEqual((sleeps, value), ([7, 60], "answer"))
        self.assertEqual(pacer.summary(), {"docker.io": {"throttled": 2, "waited": 67}})

    def test_a_bound_ends_the_registry_for_the_publication(self):
        for answers, budget, waited, reason in (
                ([(None,)] * 6, 1200, [30, 60, 120, 240, 300], "after 5 retries"),
                ([(registry.THROTTLE_WAIT + 1,)], 1200, [], "exceeds the 300s wait bound"),
                ([(60,), (60,)], 100, [60], "budget is spent")):
            with self.subTest(reason=reason):
                pacer, sleeps, error = self.call(answers, budget)
                self.assertIsInstance(error, registry.Exhausted)
                self.assertIn(reason, str(error))
                self.assertEqual(sleeps, waited)
                # No further request to it; another registry goes on.
                with self.assertRaisesRegex(registry.Exhausted, "Not attempted"):
                    pacer.call("docker.io", self.fail)
                self.assertEqual(pacer.call("ghcr.io", lambda: "answer"), "answer")

    def test_retry_after_values(self):
        now = registry.datetime(2026, 12, 10, 5, 25, tzinfo=registry.timezone.utc)
        self.assertEqual(registry.retry_after("120", now), 120)
        self.assertEqual(registry.retry_after("Thu, 10 Dec 2026 05:26:30 GMT", now), 90)
        self.assertEqual(registry.retry_after("Thu, 10 Dec 2026 05:20:00 GMT", now), 0)
        for value in (None, "", "soon", "-5", "1.5"):
            self.assertIsNone(registry.retry_after(value, now))


class LocalRegistryTests(unittest.TestCase):
    def test_it_serves_the_given_files_to_this_host_only_and_always_stops(self):
        calls = []

        def run(command):
            calls.append(command)
            return "container\n"
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(registry, "run", side_effect=run), \
                mock.patch("urllib.request.urlopen", return_value=Response()), self.assertRaisesRegex(ValueError, "stop"):
            with registry.local(Path(temporary) / "registry"):
                raise ValueError("stop")
        self.assertEqual(calls[0][calls[0].index("--publish") + 1], "127.0.0.1:5000:5000")
        self.assertTrue(calls[0][calls[0].index("--volume") + 1].endswith("/registry:/var/lib/registry"))
        self.assertRegex(calls[0][-1], r"^registry:[0-9.]+@sha256:[0-9a-f]{64}$")
        self.assertEqual(calls[1:], [["docker", "stop", "container"]])

    def test_the_same_platforms_always_give_the_same_annotated_index(self):
        sent = []

        def urlopen(request, timeout):
            sent.append((request.get_method(), request.full_url, request.data))
            return Response()
        media = "application/vnd.docker.distribution.manifest.v2+json"
        with mock.patch.object(registry, "manifest", side_effect=lambda ref: {"mediaType": media, "size": 948}), \
                mock.patch("urllib.request.urlopen", side_effect=urlopen):
            first, second = [registry.put_index("localhost:5000/x", {"amd64": digest(1), "arm64": digest(2)},
                                                {"org.opencontainers.image.description": "text"}) for _ in range(2)]
        self.assertEqual(first, second)
        self.assertEqual(sent[0], sent[1])
        self.assertEqual(sent[0][:2], ("PUT", "http://localhost:5000/v2/x/manifests/" + first))
        index = json.loads(sent[0][2])
        self.assertEqual(index["annotations"], {"org.opencontainers.image.description": "text"})
        self.assertEqual([(m["digest"], m["mediaType"], m["size"], m["platform"]) for m in index["manifests"]],
                         [(digest(1), media, 948, {"os": "linux", "architecture": "amd64"}),
                          (digest(2), media, 948, {"os": "linux", "architecture": "arm64"})])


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
        registry._tokens.clear()
        self.addCleanup(registry._tokens.clear)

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
            self.assertEqual(registry.anonymous("docker.io/jsyoo5b/ceph-testcontainers-netem:v1")[:2], (200, digest(1)))
            self.assertEqual(registry.anonymous("docker.io/jsyoo5b/ceph-testcontainers-netem@" + digest(1))[:2],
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
        registry._tokens[("ghcr.io", "jsyoo5b/ceph-testcontainers-rgw")] = "expired"
        issued = []
        def urlopen(request, timeout):
            if isinstance(request, str):
                issued.append(request)
                return Response(json.dumps({"token": "renewed"}).encode())
            raise refused(request.full_url, 'Bearer realm="https://ghcr.io/token",service="ghcr.io"')
        with mock.patch("urllib.request.urlopen", side_effect=urlopen):
            self.assertEqual(registry.anonymous("ghcr.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4"),
                             (401, None, b""))
        self.assertEqual(len(issued), 1)
        def missing(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=missing):
            self.assertEqual(registry.anonymous("ghcr.io/jsyoo5b/ceph-testcontainers-rgw:none")[0], 404)
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")), \
                self.assertRaises(registry.PublishError):
            registry.anonymous("ghcr.io/jsyoo5b/ceph-testcontainers-rgw:none")


    def test_http_429_is_throttling_not_a_missing_tag(self):
        def throttled(request, timeout):
            raise urllib.error.HTTPError(getattr(request, "full_url", request), 429, "Too Many Requests",
                                         {"Retry-After": "42"}, None)
        with mock.patch("urllib.request.urlopen", side_effect=throttled), \
                self.assertRaises(registry.Throttled) as raised:
            registry.anonymous("docker.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4")
        self.assertEqual(raised.exception.retry_after, 42)
        # The anonymous token request can be throttled too.
        def token_throttled(request, timeout):
            if isinstance(request, str):
                raise urllib.error.HTTPError(request, 429, "Too Many Requests", {}, None)
            raise refused(request.full_url)
        with mock.patch("urllib.request.urlopen", side_effect=token_throttled), \
                self.assertRaises(registry.Throttled) as raised:
            registry.anonymous("docker.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4")
        self.assertIsNone(raised.exception.retry_after)

    def test_a_registry_command_answering_429_is_throttling(self):
        def inspect(reference):
            raise registry.PublishError("Command failed: docker buildx imagetools inspect " + reference
                                       + "\nERROR: toomanyrequests: You have reached your pull rate limit")
        with self.assertRaises(registry.Throttled):
            registry.registry_command(inspect, "docker.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4")
        def denied(reference):
            raise registry.PublishError("Command failed: denied: requested access to the resource is denied")
        with self.assertRaises(registry.PublishError) as raised:
            registry.registry_command(denied, "docker.io/jsyoo5b/ceph-testcontainers-rgw:official-20.2.4")
        self.assertNotIsInstance(raised.exception, registry.Throttled)


if __name__ == "__main__":
    unittest.main()
