"""Notification addresses as a role below reveal sees them.

- A host named for a notification service under any of its labels
  (push.ntfy.example.com, alerts.gotify.example.com) shows no path, so a
  self-hosted topic or app token stays hidden however short it is.
- On a push receiver (a host labelled push, notify, uptime or kuma, or a
  path through a /push/ segment) a segment of 8 or more letters and digits,
  mixed, hides the rest: the push tokens such monitors hand out are short.
- Everywhere else nothing changes: ordinary addresses stay readable."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_value_masks as MASKS

strip = MASKS.strip_url_secrets
HIDDEN = MASKS.HIDDEN


class ANotificationServiceUnderAnyLabel(unittest.TestCase):
    def test_a_topic_on_a_deeper_ntfy_host_is_hidden(self):
        self.assertEqual(f"https://push.ntfy.example.com/{HIDDEN}", strip("https://push.ntfy.example.com/mytopic"))

    def test_a_gotify_host_with_a_port_hides_its_path(self):
        self.assertEqual(f"https://alerts.gotify.example.com:8443/{HIDDEN}",
                         strip("https://alerts.gotify.example.com:8443/message?token=abc"))

    def test_the_first_label_still_counts(self):
        self.assertEqual(f"https://ntfy.example.com/{HIDDEN}", strip("https://ntfy.example.com/backups"))

    def test_a_label_that_only_contains_the_name_is_not_one(self):
        for text in ("https://myntfy.example.com/topic", "https://example.com/ntfy-guide"):
            self.assertEqual(text, strip(text))


class AShortPushToken(unittest.TestCase):
    def test_on_a_push_receivers_host_it_is_hidden(self):
        for host in ("uptime.example.com", "kuma.example.com", "push.example.com", "notify.example.com"):
            self.assertEqual(f"https://{host}/api/{HIDDEN}", strip(f"https://{host}/api/AbCd1234Xy?status=up"), host)

    def test_after_a_push_segment_it_is_hidden_on_any_host(self):
        self.assertEqual(f"https://status.example.com/api/push/{HIDDEN}",
                         strip("https://status.example.com/api/push/Xy12AbCd?status=up&msg=OK"))

    def test_words_on_such_a_host_stay_readable(self):
        for text in ("https://uptime.example.com/dashboard/overview", "https://notify.example.com/docs",
                     "https://status.example.com/api/push"):
            self.assertEqual(text, strip(text))


class OrdinaryAddresses(unittest.TestCase):
    def test_stay_readable(self):
        for text in ("https://example.com/docs/v2", "https://example.com/release/abc12345",
                     "https://git.example.com/team/app2024x/tree/main", "http://192.0.2.10:8080/status"):
            self.assertEqual(text, strip(text))

    def test_masking_twice_changes_nothing(self):
        for text in ("https://push.ntfy.example.com/mytopic", "https://uptime.example.com/api/push/AbCd1234Xy"):
            once = strip(text)
            self.assertEqual(once, strip(once))
            self.assertTrue(MASKS.has_stripped(once), once)


if __name__ == "__main__":
    unittest.main()
