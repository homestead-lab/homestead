import re
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import server
import source_scan as SS


class SpaRouteTests(unittest.TestCase):
    def test_known_routes_and_trailing_slashes_serve_the_app(self):
        for path in server.WEB_PATHS.SPA_ROUTES:
            self.assertTrue(server.WEB_PATHS.is_spa_route(path), path)
            if path != "/":
                self.assertTrue(server.WEB_PATHS.is_spa_route(path + "/"), path)

    def test_api_and_unknown_paths_are_not_spa_routes(self):
        for path in ("/api/overview", "/api/not-found", "/unknown", "/style.css"):
            self.assertFalse(server.WEB_PATHS.is_spa_route(path), path)

    def test_a_mistyped_page_address_gets_the_app_to_say_so(self):
        """A typo used to answer with raw JSON; the app now lands on the dashboard."""
        for path in ("/protection", "/containers/extra", "/Volumes"):
            self.assertTrue(server.WEB_PATHS.is_page_path(path), path)

    def test_api_and_file_paths_keep_their_plain_not_found(self):
        for path in ("/api/not-found", "/api", "/missing.js", "/js/nope.js", "/favicon.ico", "/../etc/passwd"):
            self.assertFalse(server.WEB_PATHS.is_page_path(path), path)

    def test_an_unknown_page_serves_the_app_before_authentication(self):
        handler = object.__new__(server.H)
        handler.path = "/protection"
        handler.command = "GET"
        handler.headers = {}
        served = []
        handler._file = lambda path, content_type: served.append((path, content_type))
        handler.do_GET()
        self.assertEqual([(f"{server.WEBROOT}/index.html", "text/html; charset=utf-8")], served)

    def test_browser_and_server_route_allowlists_match(self):
        source = SS.text(ROOT / "web" / "js" / "router.js")
        browser_paths = set(re.findall(r'path:\s*"([^"]+)"', source))
        self.assertEqual(set(server.WEB_PATHS.SPA_ROUTES), browser_paths)

    def test_sidebar_links_use_canonical_routes(self):
        html = SS.text(ROOT / "web" / "index.html")
        # The sidebar and the phone's bottom bar link pages by their canonical
        # route; a page left out of them is a tab of one that is, in router.js.
        hrefs = set(re.findall(r'<a href="([^"]+)" data-view=', html))
        router = SS.text(ROOT / "web" / "js" / "router.js")
        routed = set(re.findall(r'path: "([^"]+)"', router))
        self.assertLessEqual(hrefs, set(server.WEB_PATHS.SPA_ROUTES))
        self.assertEqual(set(server.WEB_PATHS.SPA_ROUTES), routed)
        tabbed = {path for path in routed - hrefs if re.search(r'path: "%s",[^\n]*parent: "' % re.escape(path), router)}
        self.assertEqual(routed - hrefs, tabbed, "every page is in the sidebar or a tab of a page that is")
        self.assertIn('<script src="/js/router.js?v=page" defer></script>', html)

    def test_the_page_names_its_files_by_one_placeholder_not_a_release(self):
        # The server puts the running build's name in its place when it serves the
        # page, and the demo site build does the same, so no release rewrites them.
        html = SS.text(ROOT / "web" / "index.html")
        names = re.findall(r'\?v=([^"\s]*)', html)
        self.assertGreater(len(names), 100)
        self.assertEqual({"page"}, set(names))

    def test_bundled_svg_assets_are_public_without_allowing_traversal(self):
        self.assertTrue(server.WEB_PATHS.is_asset_path("/assets/homestead-mark.svg"))
        self.assertTrue(server.WEB_PATHS.is_public_path("/assets/homestead-mark.svg"))
        for path in ("/assets/../server.py", "/assets/nested/mark.svg", "/assets/mark.png"):
            self.assertFalse(server.WEB_PATHS.is_asset_path(path), path)
            self.assertFalse(server.WEB_PATHS.is_public_path(path), path)

    def test_bundled_svg_asset_is_served_with_svg_mime_type(self):
        handler = object.__new__(server.H)
        handler.path = "/assets/homestead-mark.svg?v=2.1.0"
        handler.command = "GET"
        handler.headers = {}
        served = []
        handler._file = lambda path, content_type: served.append((path, content_type))
        handler.do_GET()
        self.assertEqual(
            [(f"{server.WEBROOT}/assets/homestead-mark.svg", "image/svg+xml")],
            served,
        )

    def test_browser_script_path_matches_source_and_container_layout(self):
        handler = object.__new__(server.H)
        handler.path = "/js/router.js"
        handler.command = "GET"
        handler.headers = {}
        served = []
        handler._file = lambda path, content_type: served.append((path, content_type))
        handler.do_GET()
        self.assertEqual(
            [(f"{server.WEBROOT}/js/router.js", "application/javascript")],
            served,
        )

    def test_direct_route_returns_app_shell_before_authentication(self):
        handler = object.__new__(server.H)
        handler.path = "/containers?from=bookmark"
        handler.command = "GET"
        handler.headers = {}
        served = []
        handler._file = lambda path, content_type: served.append((path, content_type))
        handler.do_GET()
        self.assertEqual([(f"{server.WEBROOT}/index.html", "text/html; charset=utf-8")], served)


if __name__ == "__main__":
    unittest.main()
