"""A registry's tag list comes in pages: every page is read (#TBD-image-update-checks).

Docker Hub and GHCR give 1,000 tags a page and Quay 100, oldest first, with a
Link header to the next page; the newest versions are on the last pages. The
answers here are real http.client responses parsed from raw bytes, so the
headers (several Link lines included) are read as a registry's would be.
"""
import http.client
import io
import json
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_fetch as FETCH
import homestead_update_registry as REGISTRY


class _Socket:
    def __init__(self, raw):
        self.raw = raw

    def makefile(self, mode):
        return io.BytesIO(self.raw)


def answer(tags, links=()):
    body = json.dumps({"name": "x", "tags": tags}).encode()
    head = ["HTTP/1.1 200 OK", "Content-Type: application/json", f"Content-Length: {len(body)}"]
    head += [f"Link: {link}" for link in links]
    response = http.client.HTTPResponse(_Socket(("\r\n".join(head) + "\r\n\r\n").encode() + body))
    response.begin()
    return response


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TagPagingTests(unittest.TestCase):
    def setUp(self):
        REGISTRY._CACHE.clear()
        self.addCleanup(REGISTRY._CACHE.clear)
        self.asked = []
        self.pages = {}
        self.clock = Clock()
        self.step = 0.0
        for patch in (mock.patch.object(FETCH.time, "monotonic", self.clock),
                      mock.patch.object(REGISTRY.urllib.request, "urlopen", self.urlopen)):
            patch.start()
            self.addCleanup(patch.stop)

    def urlopen(self, req, context=None, timeout=None):
        url = req.full_url
        self.asked.append(url)
        self.clock.now += self.step
        parts = urllib.parse.urlsplit(url)
        key = parts.netloc + parts.path + ("?" + parts.query if parts.query else "")
        if key not in self.pages:
            raise AssertionError("not a page this registry has: " + url)
        return self.pages[key]()

    def page(self, key, tags, nxt=None, extra=()):
        links = list(extra) + ([f'<{nxt}>; rel="next"'] if nxt else [])
        self.pages[key] = lambda: answer(tags, links)

    def test_every_page_is_read_and_the_newest_version_is_found(self):
        base = "registry-1.docker.io/v2/library/nginx/tags/list"
        self.page(base + "?n=1000", ["1.29.0", "1.30.1"], "/v2/library/nginx/tags/list?last=1.30.1&n=1000")
        self.page(base + "?last=1.30.1&n=1000", ["1.30.2", "1.31.0"], "/v2/library/nginx/tags/list?last=1.31.0&n=1000")
        self.page(base + "?last=1.31.0&n=1000", ["1.31.11", "mainline"])

        tags = REGISTRY.registry_tags("nginx:1.30.1")

        self.assertEqual(["1.29.0", "1.30.1", "1.30.2", "1.31.0", "1.31.11", "mainline"], tags)
        self.assertEqual(3, len(self.asked))
        self.assertEqual("1.31.11", REGISTRY.newer_version("1.30.1", tags))

    def test_a_registry_that_pages_at_100_is_followed_with_its_own_query(self):
        base = "quay.io/v2/prometheus/prometheus/tags/list"
        self.page(base + "?n=1000", ["v2.19.0"], "/v2/prometheus/prometheus/tags/list?n=100&last=v2.20.0-rc.1")
        self.page(base + "?n=100&last=v2.20.0-rc.1", ["v3.17.0"])

        self.assertEqual(["v2.19.0", "v3.17.0"], REGISTRY.registry_tags("quay.io/prometheus/prometheus:v2.19.0"))

    def test_a_full_next_link_on_the_same_registry_is_followed(self):
        base = "ghcr.io/v2/example/app/tags/list"
        self.page(base + "?n=1000", ["1.0.0"], "https://ghcr.io/v2/example/app/tags/list?last=1.0.0&n=1000",
                  extra=['<https://example.com/docs>; rel="help"'])
        self.page(base + "?last=1.0.0&n=1000", ["1.1.0"])

        self.assertEqual(["1.0.0", "1.1.0"], REGISTRY.registry_tags("ghcr.io/example/app:1.0.0"))

    def test_a_next_page_elsewhere_is_not_followed_and_the_check_says_so(self):
        for elsewhere in ("https://198.51.100.7/v2/example/app/tags/list?last=1.0.0",
                          "/v2/example/other/tags/list?last=1.0.0",
                          "http://ghcr.io/v2/example/app/tags/list?last=1.0.0"):
            REGISTRY._CACHE.clear()
            self.asked.clear()
            self.page("ghcr.io/v2/example/app/tags/list?n=1000", ["1.0.0"], elsewhere)
            with self.assertRaisesRegex(ValueError, "continues somewhere Homestead does not follow"):
                REGISTRY.registry_tags("ghcr.io/example/app:1.0.0")
            self.assertEqual(1, len(self.asked), elsewhere)

    def test_a_list_longer_than_the_page_cap_is_a_failed_read_not_a_short_list(self):
        base = "ghcr.io/v2/example/app/tags/list"
        self.page(base + "?n=1000", ["1.0.0"], "/v2/example/app/tags/list?last=1")
        for n in range(1, 10):
            self.page(base + f"?last={n}", [f"1.0.{n}"], f"/v2/example/app/tags/list?last={n + 1}")
        with mock.patch.object(REGISTRY, "TAG_PAGES", 3), self.assertRaisesRegex(ValueError, "too many tags"):
            REGISTRY.registry_tags("ghcr.io/example/app:1.0.0")
        self.assertEqual(3, len(self.asked))

    def test_all_pages_share_one_deadline(self):
        base = "ghcr.io/v2/example/app/tags/list"
        self.page(base + "?n=1000", ["1.0.0"], "/v2/example/app/tags/list?last=1")
        for n in range(1, 10):
            self.page(base + f"?last={n}", [f"1.0.{n}"], f"/v2/example/app/tags/list?last={n + 1}")
        self.step = REGISTRY.READ_DEADLINE / 4 + 0.1
        with self.assertRaises(TimeoutError):
            REGISTRY.registry_tags("ghcr.io/example/app:1.0.0")
        self.assertLessEqual(len(self.asked), 4)

    def test_a_repeated_page_ends_the_read_and_says_so(self):
        base = "ghcr.io/v2/example/app/tags/list"
        self.page(base + "?n=1000", ["1.0.0"], "/v2/example/app/tags/list?last=1.0.0")
        self.page(base + "?last=1.0.0", ["1.0.1"], "/v2/example/app/tags/list?last=1.0.0")
        with self.assertRaisesRegex(ValueError, "repeated a page"):
            REGISTRY.registry_tags("ghcr.io/example/app:1.0.0")
        self.assertEqual(2, len(self.asked))

    def test_a_list_that_could_not_be_read_is_not_read_again_for_a_while(self):
        base = "ghcr.io/v2/example/app/tags/list"
        self.page(base + "?n=1000", ["1.0.0"], "/v2/example/app/tags/list?last=1")
        for n in range(1, 10):
            self.page(base + f"?last={n}", [f"1.0.{n}"], f"/v2/example/app/tags/list?last={n + 1}")
        with mock.patch.object(REGISTRY, "TAG_PAGES", 3):
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "too many tags"):
                    REGISTRY.registry_tags("ghcr.io/example/app:1.0.0")
            self.assertEqual(3, len(self.asked), "the second check reuses the outcome")
            with self.assertRaisesRegex(ValueError, "too many tags"):
                REGISTRY.registry_tags("ghcr.io/example/app:1.0.0", force=True)
            self.assertEqual(6, len(self.asked), "Check images asks again")

    def test_a_deadline_failure_is_remembered_too(self):
        base = "ghcr.io/v2/example/app/tags/list"
        self.page(base + "?n=1000", ["1.0.0"], "/v2/example/app/tags/list?last=1")
        for n in range(1, 10):
            self.page(base + f"?last={n}", [f"1.0.{n}"], f"/v2/example/app/tags/list?last={n + 1}")
        self.step = REGISTRY.READ_DEADLINE / 4 + 0.1
        with self.assertRaises(TimeoutError):
            REGISTRY.registry_tags("ghcr.io/example/app:1.0.0")
        asked = len(self.asked)
        with self.assertRaises(TimeoutError):
            REGISTRY.registry_tags("ghcr.io/example/app:1.0.0")
        self.assertEqual(asked, len(self.asked))

    def test_a_relation_that_only_starts_with_next_is_not_followed(self):
        self.page("ghcr.io/v2/example/app/tags/list?n=1000", ["1.0.0"], None,
                  extra=['</v2/example/app/tags/list?last=1.0.0>; rel="nextfoo"'])
        self.assertEqual(["1.0.0"], REGISTRY.registry_tags("ghcr.io/example/app:1.0.0"))
        self.assertEqual(1, len(self.asked))

    def test_a_single_page_with_no_link_is_read_once(self):
        self.page("ghcr.io/v2/example/app/tags/list?n=1000", ["1.0.0", "1.0.1"])
        self.assertEqual(["1.0.0", "1.0.1"], REGISTRY.registry_tags("ghcr.io/example/app:1.0.0"))
        self.assertEqual(1, len(self.asked))


if __name__ == "__main__":
    unittest.main()
