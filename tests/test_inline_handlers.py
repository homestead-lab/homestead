"""A ratchet: how many inline handlers (onclick="…" and the like) the pages have.

A page can only stop allowing inline scripts (homestead_response_headers) once no
control needs one, so the count goes down and never up. A new control listens in
JavaScript (addEventListener, or one listener for a list) instead.

It counts the attributes written in web/, the demo's files included; web/vendor is
not ours. Not seen: handler text handed to a shared helper (UI.button's onclick
option), whose one attribute is counted where the helper writes it.
"""
import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
# Only lowered: to the new count, in the commit that takes some away. One above the 920
# there are, for a change on its way that adds one: the two can merge in either order.
MAX_HANDLERS = 921
# How far below MAX_HANDLERS the count may fall before MAX_HANDLERS has to come down,
# so two changes that each take a few away can both merge.
RATCHET_SLACK = 20
# An attribute in markup: on…= and a quote (escaped or not) or a ${value}, after a space or
# at the start of a string that is put into a tag. A selector ([onclick="…"]) is not one.
HANDLER = re.compile(r"""(?<=[\s"'`])on(?!ly=)[a-z]+=(?:\\?["']|\$\{)""")


def handlers(text):
    return len(HANDLER.findall(text))


def counted():
    files = [WEB / "index.html", *sorted((WEB / "js").rglob("*.js"))]
    return {path.name: handlers(path.read_text(encoding="utf-8")) for path in files}


class InlineHandlers(unittest.TestCase):
    def test_the_count_only_falls(self):
        total = sum(counted().values())
        self.assertLessEqual(total, MAX_HANDLERS, "a new inline handler: listen in JavaScript instead (addEventListener)")
        self.assertGreaterEqual(total, MAX_HANDLERS - RATCHET_SLACK, f"{total} are left: lower MAX_HANDLERS to {total}")

    def test_what_counts_as_one(self):
        for text, count in (('<button onclick="go()">', 1), ("<input oninput='a()' onchange='b()'>", 2),
                            ('"<img onerror=\\"x()\\">"', 1), ("<a onclick=${run}>", 1),
                            ('<b ${on ? `onclick="x()"` : ""}>', 1), ('''$('[onclick="x()"]')''', 0),
                            ('<i data-tip="only=1" class="only="></i>', 0), ("button.onclick = () => go();", 0),
                            ("el.onclick='x'", 0), ('<b data-onclick="x">', 0)):
            with self.subTest(text=text):
                self.assertEqual(count, handlers(text))


if __name__ == "__main__":
    unittest.main()
