"""The alert webhook keeps what it could not send (#1732): a failed call is
tried again for up to an hour, the rest of its round is not lost, an alert
counts as sent only once its call went through, an alert that cleared before
its raise went out sends neither, and ten minutes of failed calls is an alert
of its own in the bell."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_alert_webhook as H
from test_alert_webhook import Store, entry

T0 = 1_000_000.0


class Receiver:
    """Stands in for OUTAGE.post: takes calls while up, fails them while down
    (with `down`, "connection refused" or an HTTP status), refuses some."""

    def __init__(self):
        self.up, self.got, self.refuse, self.down, self.during = True, [], None, "connection refused", None

    def __call__(self, url, data, fmt, lan, shown):
        if self.during:
            self.during()
        if self.refuse and shown["title"] in self.refuse:
            raise OSError("HTTP 400")
        if not self.up:
            raise OSError(self.down)
        self.got.append(shown["title"])


class RetryTests(Store):
    def setUp(self):
        super().setUp()
        self.set(webhook="https://ntfy.example.com/t", format="ntfy", min_severity="info")
        self.receiver = Receiver()
        patch = mock.patch.object(H.OUTAGE, "post", side_effect=self.receiver)
        patch.start()
        self.addCleanup(patch.stop)

    def round(self, fresh, at):
        return H.deliver(fresh, start=lambda run: run(), now=T0 + at)

    def test_a_call_that_failed_is_sent_on_a_later_round(self):
        self.receiver.up = False
        self.round([entry(title="disk failing", key="k1")], 0)
        self.receiver.up = True
        self.round([], 120)
        self.assertEqual(["disk failing"], self.receiver.got)

    def test_the_rest_of_a_round_after_a_failure_is_not_lost(self):
        self.receiver.up = False
        self.round([entry(id=i, title=f"a{i}", key=f"k{i}") for i in range(3)], 0)
        self.receiver.up = True
        self.round([entry(id=9, title="later", key="k9")], 120)
        self.assertEqual(["a0", "a1", "a2", "later"], self.receiver.got)

    def test_a_round_soon_after_a_failure_waits_its_turn(self):
        self.receiver.up = False
        self.round([entry(title="first", key="k1")], 0)
        self.receiver.up = True
        self.round([entry(id=2, title="second", key="k2")], 10)
        self.assertEqual([], self.receiver.got)       # backing off: nothing overtakes
        self.round([], 120)
        self.assertEqual(["first", "second"], self.receiver.got)

    def test_what_could_not_be_sent_within_an_hour_is_dropped(self):
        self.receiver.up = False
        self.round([entry(title="old", key="k1")], 0)
        self.receiver.up = True
        self.round([entry(id=2, title="new", key="k2")], H.RETRY_FOR + 1)
        self.assertEqual(["new"], self.receiver.got)

    def test_at_most_fifty_wait_and_the_oldest_are_dropped_first(self):
        self.receiver.up = False
        for r in range(6):
            self.round([entry(id=r * 10 + i, title=f"a{r * 10 + i}", key=f"k{r * 10 + i}")
                        for i in range(H.MAX_PER_ROUND)], r)
        self.receiver.up = True
        for r in range(10):
            self.round([], 700 + r * 60)
        self.assertEqual([f"a{i}" for i in range(10, 60)], self.receiver.got)

    def test_an_alert_that_cleared_before_its_raise_went_out_sends_neither(self):
        self.receiver.up = False
        self.round([entry(title="raised", key="k")], 0)
        self.receiver.up = True
        self.round([entry(id=2, phase="resolved", title="cleared", key="k")], 120)
        self.round([], 300)
        self.assertEqual([], self.receiver.got)

    def test_a_raise_never_delivered_gets_no_clear(self):
        self.receiver.up = False
        self.round([entry(title="raised", key="k")], 0)
        self.receiver.up = True
        self.round([entry(id=2, title="other", key="k2")], H.RETRY_FOR + 1)
        self.round([entry(id=3, phase="resolved", title="cleared", key="k")], H.RETRY_FOR + 200)
        self.assertEqual(["other"], self.receiver.got)

    def test_a_clear_that_failed_is_sent_again(self):
        self.round([entry(title="raised", key="k")], 0)
        self.receiver.up = False
        self.round([entry(id=2, phase="resolved", title="cleared", key="k")], 60)
        self.receiver.up = True
        self.round([], 200)
        self.assertEqual(["raised", "cleared"], self.receiver.got)

    def test_a_call_the_receiver_refuses_is_dropped_and_the_round_goes_on(self):
        self.receiver.refuse = {"bad"}
        self.round([entry(id=1, title="bad", key="k1"), entry(id=2, title="good", key="k2")], 0)
        self.round([], 300)
        self.assertEqual(["good"], self.receiver.got)

    def test_the_bell_says_so_after_ten_minutes_of_failed_calls(self):
        self.receiver.up = False
        self.round([entry(title="raised", key="k")], 0)
        self.assertEqual([], H.alert_facts(now=T0 + 60))
        for at in range(60, 700, 60):
            self.round([], at)
        facts = H.alert_facts(now=T0 + 700)
        self.assertEqual(["alert-webhook:failing"], [f["key"] for f in facts])
        self.assertEqual("degraded", facts[0]["severity"])
        self.assertIn("connection refused", facts[0]["body"])
        self.receiver.up = True
        self.round([], 1400)
        self.assertEqual([], H.alert_facts(now=T0 + 1400))

    def test_a_wrong_token_or_a_missing_route_is_tried_again(self):
        for status in ("HTTP 401", "HTTP 403", "HTTP 404", "HTTP 503"):
            with self.subTest(status=status):
                self.receiver.got.clear()
                self.receiver.up, self.receiver.down = False, status
                self.round([entry(title=f"after {status}", key=status)], 0)
                self.receiver.up = True
                self.round([], 120)
                self.assertEqual([f"after {status}"], self.receiver.got)

    def test_a_refused_call_is_counted_and_raises_nothing(self):
        self.receiver.refuse = {"bad"}
        self.round([entry(title="bad", key="k1")], 0)
        self.assertIn("1 alert refused and dropped", H.public()["last"]["error"])
        for at in range(60, 1200, 60):
            self.round([], at)
        self.assertEqual([], H.alert_facts(now=T0 + 1200))

    def test_the_bell_alert_says_what_waits(self):
        self.receiver.up = False
        self.round([entry(title="a", key="k1"), entry(id=2, title="b", key="k2")], 0)
        for at in range(60, 700, 60):
            self.round([], at)
        body = H.alert_facts(now=T0 + 700)[0]["body"]
        self.assertIn("2 alerts wait", body)
        self.assertIn("connection refused", body)

    def test_the_bell_alert_ends_when_nothing_is_left_to_try(self):
        self.receiver.up = False
        self.round([entry(title="a", key="k1")], 0)
        for at in range(60, H.RETRY_FOR + 600, 60):
            self.round([], at)
        self.assertEqual([], H.alert_facts(now=T0 + H.RETRY_FOR + 600))
        self.assertIn("1 alert could not be sent within an hour", H.public()["last"]["error"])
        self.receiver.up = True
        self.round([entry(id=2, title="later", key="k2")], H.RETRY_FOR + 700)
        self.assertEqual(["later"], self.receiver.got)

    def test_off_and_on_again_during_a_round_starts_afresh(self):
        self.receiver.up = False
        self.round([entry(title="a", key="k1")], 0)

        def off_and_on():
            self.receiver.during = None
            self.set(webhook="")
            self.set(webhook="https://ntfy.example.com/t", format="ntfy", min_severity="info")
        self.receiver.during = off_and_on
        self.round([], 120)
        self.receiver.up = True
        self.round([], 300)
        self.assertEqual([], self.receiver.got, "what waited for the webhook before it was turned off is gone")

    def test_a_new_address_starts_afresh_and_gets_nothing_of_the_old_one(self):
        seen = []
        self.receiver.up = False
        self.round([entry(title="a", key="k1")], 0)
        self.set(webhook="https://gotify.example.com/t", format="ntfy", min_severity="info")
        self.receiver.up = True
        with mock.patch.object(H.OUTAGE, "post", side_effect=lambda url, *a: seen.append(url)):
            self.round([], 120)
            self.round([entry(id=2, title="b", key="k2")], 180)
        self.assertEqual(["https://gotify.example.com/t"], seen)

    def test_a_new_address_during_a_round_sends_nothing_twice(self):
        seen = []
        self.round([entry(title="a", key="k1")], 0)
        self.receiver.up = False
        self.round([entry(id=2, title="b", key="k2")], 60)

        def post(url, data, fmt, lan, shown):
            seen.append((url, shown["title"]))
            if len(seen) == 1:
                self.set(webhook="https://gotify.example.com/t", format="ntfy", min_severity="info")
        with mock.patch.object(H.OUTAGE, "post", side_effect=post):
            self.round([], 200)
            self.round([], 400)
        self.assertEqual([("https://ntfy.example.com/t", "b")], seen)

    def test_a_refused_call_and_an_expired_one_are_both_counted(self):
        self.receiver.up = False
        self.round([entry(title="old", key="k1")], 0)
        self.receiver.up, self.receiver.refuse = True, {"bad"}
        self.round([entry(id=2, title="bad", key="k2")], H.RETRY_FOR + 1)
        line = H.public()["last"]["error"]
        self.assertIn("1 alert refused and dropped", line)
        self.assertIn("1 alert could not be sent within an hour", line)

    def test_calls_over_the_cap_are_said_to_be_dropped_for_it(self):
        self.receiver.up = False
        for r in range(6):
            self.round([entry(id=r * 10 + i, title=f"a{r * 10 + i}", key=f"k{r * 10 + i}")
                        for i in range(H.MAX_PER_ROUND)], r)
        line = H.public()["last"]["error"]
        self.assertIn(f"more than {H.MAX_WAITING} were waiting", line)
        self.assertNotIn("within an hour", line)

    def test_turning_the_webhook_off_during_a_round_keeps_it_off(self):
        self.receiver.up = False
        self.round([entry(title="a", key="k1")], 0)
        self.receiver.during = lambda: self.set(webhook="")
        self.round([], 120)
        self.receiver.during, self.receiver.up = None, True
        self.assertEqual([], H.alert_facts(now=T0 + 3000))
        self.set(webhook="https://ntfy.example.com/t", format="ntfy", min_severity="info")
        self.round([], 300)
        self.assertEqual([], self.receiver.got, "nothing of before it was turned off is sent")

    def test_the_bell_alert_goes_when_the_webhook_is_turned_off(self):
        self.receiver.up = False
        self.round([entry(title="a", key="k1")], 0)
        for at in range(60, 700, 60):
            self.round([], at)
        self.assertTrue(H.alert_facts(now=T0 + 700))
        with mock.patch.object(H, "load", return_value=None):
            self.assertEqual([], H.alert_facts(now=T0 + 700))

    def test_clears_sent_in_a_summary_are_not_sent_again(self):
        n = H.MAX_PER_ROUND + 2
        self.round([entry(id=i, title=f"r{i}", key=f"k{i}") for i in range(n)], 0)
        self.round([entry(id=100 + i, phase="resolved", title=f"c{i}", key=f"k{i}") for i in range(n)], 60)
        self.receiver.got.clear()
        self.round([entry(id=200, phase="resolved", title="c again", key=f"k{n - 1}")], 120)
        self.assertEqual([], self.receiver.got)

    def test_the_webhooks_own_alert_is_not_sent_to_it(self):
        self.round([entry(title="The alert webhook is not taking alerts", key="alert-webhook:failing")], 0)
        self.round([entry(id=2, phase="resolved", title="taking again", key="alert-webhook:failing")], 60)
        self.assertEqual([], self.receiver.got)

    def test_turning_the_webhook_off_forgets_what_waits(self):
        self.receiver.up = False
        self.round([entry(title="raised", key="k")], 0)
        self.set(webhook="")
        self.assertEqual([], H.alert_facts(now=T0 + 3000))
        self.set(webhook="https://ntfy.example.com/t", format="ntfy", min_severity="info")
        self.receiver.up = True
        self.round([], 120)
        self.assertEqual([], self.receiver.got)


class LoopTests(unittest.TestCase):
    def test_the_alert_loop_lets_the_webhook_retry_on_a_quiet_round(self):
        import homestead_overview_server as OV
        with mock.patch.object(OV.ALERT_WEBHOOK, "deliver") as deliver:
            OV.push_alerts([])
        deliver.assert_called_once_with([])


if __name__ == "__main__":
    unittest.main()
