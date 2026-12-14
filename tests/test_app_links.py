"""Links between apps: which app's settings name which other app's Service.

The values the links come from (env values and ConfigMap values) stay on the
server: only names leave homestead_app_links, and no Secret is read."""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import homestead_app_links as LINKS
import homestead_kube as K
import homestead_priority as PRIORITY
import homestead_routes as ROUTER
import homestead_start_order as START
import homestead_workloads as WORKLOADS
from fakes.kube import Kube, no_cluster

# A value planted where a person keeps settings. Not shaped like any token;
# matched in any case, since host names are lower-cased on the way.
PLANT = "PLANTED-7f3a"


def setUpModule():
    unittest.enterModuleContext(no_cluster())


def wl(ns, name, env=(), env_from=(), image="example/app:1", labels=None, inits=()):
    """A Deployment or StatefulSet as the API server lists it: no kind."""
    labels = labels or {"app": name}
    container = {"name": "main", "image": image, "env": list(env), "envFrom": list(env_from)}
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"replicas": 1, "selector": {"matchLabels": labels},
                     "template": {"metadata": {"labels": labels},
                                  "spec": {"containers": [container], "initContainers": list(inits)}}},
            "status": {"readyReplicas": 1}}


def svc(ns, name, app, *ports, **spec):
    return {"metadata": {"name": name, "namespace": ns},
            "spec": {"selector": {"app": app} if app else {}, "ports": [{"port": p, "protocol": "TCP"} for p in ports],
                     **spec}}


def env(name, value):
    return {"name": name, "value": value}


def pairs(env_name, value):
    """The (host, port) pairs a value may name, as links() reads them."""
    out = []
    for host, port, _ in LINKS._candidates(env_name, value):
        if (host, port) not in out:
            out.append((host, port))
    return out


class SystemNamespaces(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(WORKLOADS, "SYS_NS", {"kube-system"})
        patch.start()
        self.addCleanup(patch.stop)


class HostTests(unittest.TestCase):
    def test_a_value_gives_its_hosts_and_ports(self):
        self.assertEqual([("db.lab.svc.cluster.local", 5432)],
                         LINKS._hosts_in("postgres://u:pw@db.lab.svc.cluster.local:5432/app?sslmode=disable"))
        self.assertEqual([("db", None)], LINKS._hosts_in("jdbc:postgresql://db/app"))
        self.assertEqual([("redis", 6379)], LINKS._hosts_in("redis:6379"))
        self.assertEqual([("a", 6379), ("b", 6379)], LINKS._hosts_in("a:6379, b:6379"))
        self.assertEqual([("db.lab", None)], LINKS._hosts_in("DB.Lab."), "lower case, trailing dot dropped")
        for skipped in ("[fd00::1]:5432", "fd00::1", "192.0.2.10:5432", "x" * 1025, "", "db:notaport", "%%%",
                        "db:99999", "db:0"):
            self.assertEqual([], LINKS._hosts_in(skipped), skipped)

    def test_the_parser_never_raises_whatever_the_value(self):
        odd = [None, 5, b"db:5432", ["db"], {"h": 1}, "://", "@", "@@@", ":::", "a::", "://@:/?#", "[", "]:5432",
               "user:pw@", "x://y://z", "db:" + "9" * 50, "\x00\x01db", "ü.example.com", "\ud800", "." * 300,
               "a." * 200, "db\n:5432", " , , ", "x" * 1024, "x" * 1023 + "/"]
        for value in odd:
            with self.subTest(value=repr(value)[:40]):
                self.assertIsInstance(LINKS._hosts_in(value), list)
                self.assertIsInstance(pairs("DB_HOST", value), list)
                self.assertIsInstance(pairs(None, value), list)
        import random
        rng = random.Random(1746)
        alphabet = "ab0:/@?#[],. \t-_%:.=\u00e9"
        for _ in range(3000):
            value = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
            LINKS._hosts_in(value)
            pairs("X", value)

    def test_a_bare_word_counts_only_under_a_host_like_name(self):
        for name in ("DB_HOST", "HOST", "REDIS_HOSTNAME", "DATABASE_URL", "MONGO_URI", "SENTRY_DSN",
                     "CACHE_ADDR", "SMTP_SERVER", "MQTT_BROKER", "ES_ENDPOINT", "db_host"):
            self.assertTrue(LINKS.names_host(name), name)
        for name in ("POSTGRES_USER", "DB_NAME", "REDIS_PASSWORD", "GHOST", "HOST_HEADER"):
            self.assertFalse(LINKS.names_host(name), name)
        self.assertEqual([], pairs("POSTGRES_USER", "postgres"))
        self.assertEqual([("postgres", None)], pairs("DB_HOST", "postgres"))
        self.assertEqual([("postgres", 5432)], pairs("ANYTHING", "postgres:5432"))
        self.assertEqual([("postgres.lab", None)], pairs("ANYTHING", "postgres.lab"))


class ServiceTests(unittest.TestCase):
    SVCS = [svc("lab", "db", "db", 5432), svc("data", "db", "db2", 5432),
            svc("lab", "db-hl", "db", 5432, clusterIP="None")]

    def named(self, host):
        return [(s["metadata"]["namespace"], s["metadata"]["name"]) for s in LINKS.service_named(host, "lab", self.SVCS)]

    def test_the_names_cluster_dns_answers(self):
        self.assertEqual([("lab", "db")], self.named("db"))
        for host in ("db.data", "db.data.svc", "db.data.svc.cluster.local", "db.data.svc.example.internal"):
            self.assertEqual([("data", "db")], self.named(host), host)
        self.assertEqual([("lab", "db-hl")], self.named("db-0.db-hl.lab.svc.cluster.local"))
        for host in ("db-0.db.lab.svc.cluster.local", "db.example.com", "nope", "db-0.db-hl"):
            self.assertEqual([], self.named(host), host)


class LinkTests(SystemNamespaces):
    def found(self, workloads, services, configmaps=None):
        return LINKS.links(START.targets(workloads, []), services, configmaps or {})

    def test_env_and_configmaps_link_with_names_and_sources_only(self):
        app = wl("lab", "web", env=[env("DATABASE_URL", "postgres://u:pw@db:5432/web"),
                                    {"name": "MQ", "valueFrom": {"configMapKeyRef": {"name": "web-config", "key": "mq"}}},
                                    {"name": "PW", "valueFrom": {"secretKeyRef": {"name": "web-secret", "key": "pw"}}}],
                 env_from=[{"configMapRef": {"name": "web-env"}, "prefix": "APP_"}])
        got = self.found([app, wl("lab", "db", image="docker.io/library/postgres:17"), wl("lab", "mq", image="eclipse-mosquitto:2"),
                          wl("lab", "cache")],
                         [svc("lab", "db", "db", 5432), svc("lab", "mq", "mq", 1883), svc("lab", "cache", "cache", 6379)],
                         {("lab", "web-config"): {"mq": "mq:1883"}, ("lab", "web-env"): {"CACHE_HOST": "cache"}})
        self.assertEqual([
            {"ns": "lab", "app": "cache", "workload": "Deployment", "service": "cache", "owners": 1, "user_kind": "Deployment", "provides": "cache",
             "via": [{"env": "APP_CACHE_HOST", "from": "configmap", "configmap": "web-env"}], "gate": {"service": "cache", "port": 6379}},
            {"ns": "lab", "app": "db", "workload": "Deployment", "service": "db", "owners": 1, "user_kind": "Deployment", "provides": "database",
             "via": [{"env": "DATABASE_URL", "from": "env"}], "gate": {"service": "db", "port": 5432}},
            {"ns": "lab", "app": "mq", "workload": "Deployment", "service": "mq", "owners": 1, "user_kind": "Deployment", "provides": "broker",
             "via": [{"env": "MQ", "from": "configmap", "configmap": "web-config"}], "gate": {"service": "mq", "port": 1883}},
        ], got[("lab", "web")])

    def test_a_secret_is_never_named_as_a_configmap_to_read(self):
        app = wl("lab", "web", env=[{"name": "PW", "valueFrom": {"secretKeyRef": {"name": "web-secret", "key": "pw"}}}],
                 env_from=[{"secretRef": {"name": "web-secret-env"}}, {"configMapRef": {"name": "web-env"}}])
        self.assertEqual([("lab", "web-env")], LINKS.wanted_configmaps(START.targets([app], [])))

    def test_no_link_to_itself_an_external_name_or_a_service_with_no_app(self):
        app = wl("lab", "web", env=[env("SELF_URL", "http://web:80"), env("EXT_HOST", "db.example.com"),
                                    env("ALIAS_HOST", "alias"), env("BARE_HOST", "bare")])
        got = self.found([app], [svc("lab", "web", "web", 80),
                                 svc("lab", "alias", None, 5432, type="ExternalName", externalName="db.example.com"),
                                 svc("lab", "bare", None, 5432)])
        self.assertEqual({}, {k: v for k, v in got.items() if v})

    def test_kind_by_image_first_then_by_port_and_exact_image_names_only(self):
        app = wl("lab", "web", env=[env("A_HOST", "pgx"), env("B_HOST", "exporter"), env("C_HOST", "api")])
        got = {link["app"]: link["provides"] for link in self.found(
            [app, wl("lab", "pgx", image="example/pgvecto-rs:pg14"), wl("lab", "exporter", image="example/postgres-exporter:1"),
             wl("lab", "api", image="example/api:1")],
            [svc("lab", "pgx", "pgx", 5432), svc("lab", "exporter", "exporter", 9187), svc("lab", "api", "api", 8080)])[("lab", "web")]}
        self.assertEqual({"pgx": "database", "exporter": "", "api": ""}, got)

    def test_the_gate_uses_a_service_that_can_show_readiness(self):
        app = wl("lab", "web", env=[env("DB_HOST", "db-0.db-hl.data.svc.cluster.local:5432")])
        db = wl("data", "db", image="postgres:17")
        got = LINKS.links(START.targets([app], [db]), [svc("data", "db-hl", "db", 5432, clusterIP="None", publishNotReadyAddresses=True),
                                                      svc("data", "db", "db", 5432)], {})[("lab", "web")]
        self.assertEqual(("db-hl", "StatefulSet", {"service": "db", "port": 5432}), (got[0]["service"], got[0]["workload"], got[0]["gate"]))
        got = LINKS.links(START.targets([app], [db]), [svc("data", "db-hl", "db", 5432, clusterIP="None", publishNotReadyAddresses=True)], {})
        self.assertIsNone(got[("lab", "web")][0]["gate"], "linked and drawn, but no rule could be saved")

    def test_the_gate_falls_back_to_the_apps_own_service_before_one_shared_with_other_apps(self):
        """The named Service cannot show readiness, so the first that can is used: the one only this app selects,
        though a shared one sorts first by name."""
        app = wl("lab", "web", env=[env("DB_HOST", "shop-hl.lab.svc.cluster.local:5432")])
        db = wl("lab", "shop-db", labels={"app": "shop", "tier": "db"})
        cache = wl("lab", "shop-cache", labels={"app": "shop", "tier": "cache"})
        own = svc("lab", "shop-db", "shop", 5432)
        own["spec"]["selector"] = {"app": "shop", "tier": "db"}
        hl = svc("lab", "shop-hl", "shop", 5432, clusterIP="None", publishNotReadyAddresses=True)
        hl["spec"]["selector"] = {"app": "shop", "tier": "db"}
        got = LINKS.links(START.targets([app], [db, cache]), [svc("lab", "shop-all", "shop", 9100), own, hl], {})[("lab", "web")]
        self.assertEqual({"service": "shop-db", "port": 5432}, got[0]["gate"])

    def test_the_start_gate_and_never_gated_apps_are_not_scanned(self):
        gate = {"name": START.GATE, "image": "x", "env": [env("HS_AFTER", "db.lab.svc:5432")]}
        got = self.found([wl("lab", "web", inits=[gate]), wl("kube-system", "dns", env=[env("DB_HOST", "db.lab")]), wl("lab", "db")],
                         [svc("lab", "db", "db", 5432)])
        self.assertEqual([], got.get(("lab", "web"), []))
        self.assertEqual([], got.get(("kube-system", "dns"), []))

    def test_at_most_three_env_names_per_link(self):
        app = wl("lab", "web", env=[env(f"DB{i}_HOST", "db") for i in range(5)])
        got = self.found([app, wl("lab", "db")], [svc("lab", "db", "db", 5432)])
        self.assertEqual(["DB0_HOST", "DB1_HOST", "DB2_HOST"], [v["env"] for v in got[("lab", "web")][0]["via"]])

    TARGETS = [wl("lab", "postgres", image="postgres:17"), wl("lab", "redis", image="redis:7"), wl("lab", "db"),
               wl("monitoring", "grafana"), wl("kube-system", "traefik"), wl("lab", "web2")]
    SVCS = [svc("lab", "postgres", "postgres", 5432), svc("lab", "redis", "redis", 6379), svc("lab", "db", "db", 5432),
            svc("monitoring", "grafana", "grafana", 3000), svc("kube-system", "traefik", "traefik", 80),
            {**svc("lab", "web2", "web2", 80), "spec": {"selector": {"app": "web2"},
                                                         "ports": [{"port": 80, "targetPort": 8080, "protocol": "TCP"}]}}]

    def linked(self, *envs):
        got = self.found([wl("lab", "web", env=list(envs)), *self.TARGETS], self.SVCS)
        return [link["app"] for link in got.get(("lab", "web"), [])]

    def test_image_references_and_allow_lists_make_no_link(self):
        for item in (env("DB_IMAGE", "postgres:16"), env("REDIS_IMAGE", "redis:7"), env("PG_VERSION", "postgres:16"),
                     env("APP_TAG", "redis:7"), env("NO_PROXY", "localhost,grafana.monitoring,db.lab.svc"),
                     env("no_proxy", "db.lab.svc:5432"), env("TRUSTED_PROXIES", "traefik.kube-system"),
                     env("DJANGO_ALLOWED_HOSTS", "db.lab,web2.lab"), env("CSRF_TRUSTED_ORIGINS", "https://db.lab:5432"),
                     env("CORS_ORIGIN", "https://web2.lab:80"), env("ALLOWED_ORIGIN", "http://db.lab:5432"),
                     env("CORS_ALLOW_ORIGIN", "http://web2.lab"), env("NEXTCLOUD_TRUSTED_DOMAINS", "db.lab web2.lab")):
            with self.subTest(env=item["name"]):
                self.assertEqual([], self.linked(item))

    def test_a_port_given_without_a_scheme_must_be_one_the_service_has(self):
        self.assertEqual([], self.linked(env("UPSTREAM", "postgres:16")), "an image tag, not a port")
        self.assertEqual([], self.linked(env("CACHE", "redis:7")))
        self.assertEqual(["postgres"], self.linked(env("UPSTREAM", "postgres:5432")))
        self.assertEqual(["web2"], self.linked(env("UPSTREAM", "web2:8080")), "a target port counts")
        self.assertEqual(["web2"], self.linked(env("UPSTREAM", "web2.lab:80")))
        self.assertEqual(["db"], self.linked(env("DB_URL", "postgres://u@db:6543/app")), "a URL is a URL whatever its port")
        self.assertEqual(["db"], self.linked(env("DB_HOST", "db")), "no port: the env-name rule")

    def test_a_keyword_dsn_links_by_its_host_and_port(self):
        self.assertEqual(["db"], self.linked(env("DATABASE_DSN", "host=db port=5432 user=app dbname=app sslmode=disable")))
        self.assertEqual(["db"], self.linked(env("PG_CONN", "host=db.lab port=5432 user=app")))
        self.assertEqual([], self.linked(env("PG_CONN", "host=db port=16 user=app")), "a port the Service does not have")
        self.assertEqual([], self.linked(env("PG_CONN", "user=db dbname=db")), "no host= part")

    def test_a_shared_service_calls_only_its_provider_by_image_a_database(self):
        """A database StatefulSet and its exporter (a pooler, a backup job)
        share the label the Service selects: both are linked and drawn, but
        only the one that runs a database image is called a database."""
        app = wl("lab", "web", env=[env("DB_HOST", "postgres")])
        exporter = wl("lab", "postgres-exporter", image="example/postgres-exporter:1", labels={"app": "postgres"})
        db = wl("lab", "postgres", image="postgres:17", labels={"app": "postgres"})
        got = LINKS.links(START.targets([app, exporter], [db]), [svc("lab", "postgres", "postgres", 5432)], {})
        self.assertEqual([("postgres", "database", 2, "StatefulSet"), ("postgres-exporter", "", 2, "Deployment")],
                         [(l["app"], l["provides"], l["owners"], l["workload"]) for l in got[("lab", "web")]])
        alone = LINKS.links(START.targets([app, exporter], []), [svc("lab", "postgres", "postgres", 5432)], {})
        self.assertEqual([("postgres-exporter", "database", 1)],
                         [(l["app"], l["provides"], l["owners"]) for l in alone[("lab", "web")]],
                         "the Service's port names what its only owner provides")

    def test_each_link_says_what_kind_of_app_uses_it(self):
        user = wl("lab", "web", env=[env("DB_HOST", "db")])
        got = LINKS.links(START.targets([wl("lab", "db")], [user]), [svc("lab", "db", "db", 5432)], {})
        self.assertEqual("StatefulSet", got[("lab", "web")][0]["user_kind"], "drawn, but Starts after cannot gate it")


def listed(obj, kind, api="apps/v1"):
    return {**obj, "apiVersion": api, "kind": kind}


def cm(ns, name, data):
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "namespace": ns}, "data": data}


def leaks(text):
    return PLANT.lower() in str(text).lower()


class ReadingTests(SystemNamespaces):
    def kube(self, *objects):
        return self.enterContext(Kube(*objects))

    def test_only_named_configmaps_are_read_one_by_one(self):
        app = wl("lab", "web", env_from=[{"configMapRef": {"name": "web-env"}}])
        kube = self.kube(listed(app, "Deployment"), listed(wl("lab", "db"), "Deployment"),
                         listed(svc("lab", "db", "db", 5432), "Service", "v1"), cm("lab", "web-env", {"DB_HOST": "db"}),
                         cm("lab", "unrelated", {"DB_HOST": "db"}))
        got = LINKS.reading(K.kget)
        self.assertEqual(["db"], [link["app"] for link in got["links"][("lab", "web")]])
        paths = [p for p, _ in kube.reads]
        self.assertIn("/api/v1/namespaces/lab/configmaps/web-env", paths)
        self.assertFalse(any(p.endswith("/configmaps") or "unrelated" in p for p in paths))
        self.assertFalse(any("/secrets" in p for p in paths), "no Secret is read")
        self.assertEqual(0, got["not_read"])
        self.assertEqual("read", LINKS.uses_state(got))

    def test_a_missing_or_unreadable_configmap_is_counted_and_env_still_links(self):
        app = wl("lab", "web", env=[env("DB_HOST", "db")], env_from=[{"configMapRef": {"name": "gone", "optional": True}},
                                                                     {"configMapRef": {"name": "locked"}}])
        kube = self.kube(listed(app, "Deployment"), listed(wl("lab", "db"), "Deployment"),
                         listed(svc("lab", "db", "db", 5432), "Service", "v1"), cm("lab", "locked", {"X_HOST": "db"}))
        kube.fail("/api/v1/namespaces/lab/configmaps/locked", 403)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = LINKS.reading(K.kget)
        self.assertEqual(["db"], [link["app"] for link in got["links"][("lab", "web")]])
        self.assertEqual(1, got["not_read"], "a 404 is no ConfigMap; a 403 is one not read")
        self.assertEqual("partial", LINKS.uses_state(got))
        self.assertEqual("app links: ConfigMap lab/locked not read (HTTP 403)", out.getvalue().strip())

    def test_long_values_and_configmaps_over_the_limit_are_skipped_and_counted(self):
        names = [f"cm-{i:03d}" for i in range(LINKS.MAX_CONFIGMAPS + 5)]
        app = wl("lab", "web", env_from=[{"configMapRef": {"name": n}} for n in names])
        kube = self.kube(listed(app, "Deployment"), listed(wl("lab", "db"), "Deployment"),
                         listed(svc("lab", "db", "db", 5432), "Service", "v1"),
                         *[cm("lab", n, {"CONFIG": "db.lab:5432\n" + "x" * 2000}) for n in names])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = LINKS.reading(K.kget)
        self.assertEqual([], got["links"].get(("lab", "web"), []), "a value over HOST_VALUE_MAX is skipped whole")
        self.assertEqual(5, got["not_read"])
        self.assertEqual(LINKS.MAX_CONFIGMAPS, sum(1 for p, _ in kube.reads if "/configmaps/" in p))
        self.assertEqual("app links: 5 ConfigMaps not read (at most 100 are read)", out.getvalue().strip())

    def test_a_failed_list_is_none_and_one_log_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(LINKS.ROUTER, "cached", lambda key, s, fn: fn()):
            self.assertIsNone(LINKS.cached_links(mock.Mock(side_effect=RuntimeError(PLANT))))
        self.assertEqual("app links: not read (RuntimeError)", out.getvalue().strip())
        self.assertEqual("unread", LINKS.uses_state(None))
        self.assertIsNone(LINKS.links_of(None))
        self.assertEqual([], LINKS.flow_uses(None, "lab", "web"))

    def test_the_reading_is_kept_under_its_key_for_a_minute(self):
        seen = []
        with mock.patch.object(LINKS.ROUTER, "cached", lambda key, s, fn: seen.append((key, s)) or {"links": {}, "not_read": 0}):
            LINKS.cached_links(K.kget)
        self.assertEqual([("applinks", 60)], seen)

    def test_a_reading_that_keeps_failing_is_not_served_past_twice_its_keep_time(self):
        """The cache serves the last reading kept, of any age, while new ones
        fail: past twice LINKS_SECONDS the links count as not read."""
        import homestead_cache as CACHE
        self.kube(listed(wl("lab", "web", env=[env("DB_HOST", "db")]), "Deployment"),
                  listed(wl("lab", "db", image="postgres:17"), "Deployment"),
                  listed(svc("lab", "db", "db", 5432), "Service", "v1"))
        CACHE.forget_where(lambda key: key == LINKS.CACHE_KEY)
        self.addCleanup(CACHE.forget_where, lambda key: key == LINKS.CACHE_KEY)
        clock = [1.8e9]
        self.enterContext(mock.patch.object(CACHE.time, "time", lambda: clock[0]))
        self.enterContext(mock.patch.object(LINKS.ROUTER, "cached", CACHE.cached))
        found = LINKS.cached_links(K.kget)
        self.assertEqual(["db"], [link["app"] for link in LINKS.links_of(found)[("lab", "web")]])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(LINKS, "reading", side_effect=RuntimeError("down")):
            clock[0] += LINKS.LINKS_SECONDS + 1
            self.assertEqual("read", LINKS.uses_state(LINKS.cached_links(K.kget)), "a short failure keeps the last reading")
            clock[0] += LINKS.LINKS_SECONDS
            stale = LINKS.cached_links(K.kget)
        self.assertIsNone(stale, "older than twice its keep time: not read")
        self.assertEqual("unread", LINKS.uses_state(stale))
        self.assertEqual([], LINKS.flow_uses(stale, "lab", "web"))
        self.assertIn("app links: not read (the last reading is too old)", out.getvalue())

    def test_only_short_values_and_referenced_keys_are_kept(self):
        app = wl("lab", "web", env=[{"name": "MQ", "valueFrom": {"configMapKeyRef": {"name": "web-config", "key": "mq"}}}],
                 env_from=[{"configMapRef": {"name": "web-env"}}])
        self.kube(listed(app, "Deployment"), listed(wl("lab", "db"), "Deployment"),
                  listed(svc("lab", "db", "db", 5432), "Service", "v1"),
                  cm("lab", "web-env", {"DB_HOST": "db", "BIG": "x" * 2000}),
                  cm("lab", "web-config", {"mq": "db:5432", "other": "zzz", "big": "y" * 5000}))
        kept = {}
        real = LINKS.links

        def spy(workloads, services, configmaps):
            kept.update(configmaps)
            return real(workloads, services, configmaps)
        with mock.patch.object(LINKS, "links", spy):
            LINKS.reading(K.kget)
        self.assertEqual({("lab", "web-env"): {"DB_HOST": "db"}, ("lab", "web-config"): {"mq": "db:5432"}}, kept)

    def test_a_reading_cut_short_by_the_request_deadline_is_not_kept(self):
        import homestead_cache as CACHE
        import homestead_read_deadline as DEADLINE
        app = wl("lab", "web", env=[env("DB_HOST", "db")], env_from=[{"configMapRef": {"name": "web-env"}}])
        kube = self.kube(listed(app, "Deployment"), listed(wl("lab", "db"), "Deployment"),
                         listed(svc("lab", "db", "db", 5432), "Service", "v1"), cm("lab", "web-env", {"X_HOST": "db"}))
        kube.fail("/api/v1/namespaces/lab/configmaps/web-env", DEADLINE.Spent(DEADLINE.MESSAGE))
        CACHE.forget_where(lambda key: key == LINKS.CACHE_KEY)
        self.addCleanup(CACHE.forget_where, lambda key: key == LINKS.CACHE_KEY)
        with self.assertRaises(DEADLINE.Spent):
            CACHE.cached(LINKS.CACHE_KEY, LINKS.LINKS_SECONDS, lambda: LINKS.reading(K.kget))
        self.assertIsNone(CACHE._last(LINKS.CACHE_KEY), "not kept as a reading with that ConfigMap missing")

    def test_a_reading_that_fails_after_the_lists_carries_no_text(self):
        """The cache prints an error no one waited for (homestead_cache._fly,
        background): what the reading raises must say nothing of a value."""
        import homestead_cache as CACHE
        self.kube(listed(wl("lab", "web", env=[env("DB_HOST", "db")]), "Deployment"))
        CACHE.forget_where(lambda key: key == LINKS.CACHE_KEY)
        self.addCleanup(CACHE.forget_where, lambda key: key == LINKS.CACHE_KEY)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(LINKS, "links", side_effect=ValueError(PLANT)):
            self.assertTrue(CACHE._background.acquire(blocking=False))
            flight = CACHE._Flight(0)
            CACHE._fly(LINKS.CACHE_KEY, lambda: LINKS.reading(K.kget), flight, True)
        self.assertIsNotNone(flight.error)
        self.assertIn("cache: applinks not read in the background", out.getvalue(), "the background path ran")
        self.assertFalse(leaks(out.getvalue()))
        self.assertFalse(leaks(repr(flight.error)) or leaks(str(flight.error)))


class ValuesStayOnTheServerTests(SystemNamespaces):
    """Acceptance: a value planted in an env, in a URL's user and password and
    in a ConfigMap never appears in an answer, in what is cached, or in a log
    line, on the failure paths too (a ConfigMap that cannot be read, a value
    that cannot be parsed, a value too long to be an address)."""

    def planted(self):
        app = wl("lab", "web", env=[env("DATABASE_URL", f"postgres://{PLANT}:{PLANT}@db.lab.svc:5432/{PLANT}?sslmode={PLANT}"),
                                    env("EXT_HOST", f"{PLANT}.example.com"), env("BAD_HOST", f"db:{PLANT}"),
                                    env("NOTE", PLANT), env("WEIRD_URL", f"://@{PLANT}@:/?#[{PLANT}"),
                                    env("LONG", f"db.lab:5432/{PLANT}" + "x" * 2000)],
                 env_from=[{"configMapRef": {"name": "web-env"}}, {"configMapRef": {"name": "locked"}},
                           {"configMapRef": {"name": "broken"}}])
        pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "web-0", "namespace": "lab", "labels": {"app": "web"},
               "ownerReferences": [{"kind": "StatefulSet", "name": "web", "controller": True}]},
               "spec": app["spec"]["template"]["spec"], "status": {"phase": "Running"}}
        # A Deployment user too, so it has an Apps row and an Edit form. Its values are all in
        # ConfigMaps: Edit itself has always shown an app's own literal env values.
        api = wl("lab", "api", env=[{"name": "API_DATABASE_URL", "valueFrom": {"configMapKeyRef": {"name": "api-config", "key": "url"}}}],
                 env_from=[{"configMapRef": {"name": "api-config"}, "prefix": "API_"}])
        kube = self.enterContext(Kube(listed(app, "StatefulSet"), listed(wl("lab", "db", image="postgres:17"), "Deployment"),
                                      listed(svc("lab", "db", "db", 5432), "Service", "v1"), pod, listed(api, "Deployment"),
                                      cm("lab", "web-env", {"REDIS_URL": f"redis://{PLANT}@db.lab:5432", "NOTE": PLANT,
                                                            "BIG": f"db.lab:5432 {PLANT}" + "y" * 2000}),
                                      cm("lab", "api-config", {"url": f"postgres://{PLANT}:{PLANT}@db:5432/{PLANT}?x={PLANT}",
                                                               "NOTE": PLANT, "BAD_HOST": f"db:{PLANT}"}),
                                      cm("lab", "locked", {"X": PLANT}), cm("lab", "broken", {"Y": PLANT})))
        kube.fail("/api/v1/namespaces/lab/configmaps/locked", 403)
        kube.fail("/api/v1/namespaces/lab/configmaps/broken", OSError(f"read failed near {PLANT}"))
        # The rows read the tiers' PriorityClasses from this fake (none) and keep them for
        # LADDER_TTL seconds: put the cache back when the test ends, so the next file reads its own.
        self.enterContext(mock.patch.dict(PRIORITY._LADDER, at=0.0, value=None))
        return kube

    def test_no_planted_value_reaches_the_reading_or_a_log(self):
        self.planted()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            found = LINKS.reading(K.kget)
        link = found["links"][("lab", "web")]
        self.assertEqual([("db", ["DATABASE_URL", "REDIS_URL"])], [(l["app"], [v["env"] for v in l["via"]]) for l in link],
                         "the test is not vacuous")
        self.assertEqual(2, found["not_read"])
        self.assertFalse(leaks(repr(found)), "what is cached holds no value")
        self.assertFalse(leaks(out.getvalue()))
        self.assertIn("app links: ConfigMap lab/broken not read (OSError)", out.getvalue())

    def test_only_this_module_parses_values(self):
        """The parser's results are pieces of values: nothing else calls it."""
        server = Path(__file__).resolve().parents[1] / "server"
        for path in server.glob("*.py"):
            if path.name == "homestead_app_links.py":
                continue
            text = path.read_text(encoding="utf-8")
            for name in ("_hosts_in", "_candidates", "_pieces", "_host_port", "_keyword_dsn", "_env_values"):
                self.assertNotIn(f".{name}(", text, f"{path.name} calls {name}")

    def test_no_planted_value_reaches_an_answer_or_a_log(self):
        import server
        ROUTER.forget("applinks")
        self.addCleanup(ROUTER.forget, "applinks")
        self.planted()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(server.FLOW, "kget", K.kget):
            flow = server.FLOW.get_flow2()
        card = next(w for w in flow["workloads"] if w["id"] == "w:lab/web")
        self.assertEqual(["w:lab/db"], [u["id"] for u in card["uses"]], "the test is not vacuous")
        self.assertEqual("partial", flow["uses_state"])
        self.assertFalse(leaks(json.dumps(flow, default=str)))
        self.assertFalse(leaks(out.getvalue()))
        answer = json.dumps(flow, default=str)
        for name in ("DATABASE_URL", "REDIS_URL", "web-env", "via"):
            self.assertNotIn(name, answer, "no env name or source reaches the page until something shows it")

    def test_no_planted_value_env_name_or_configmap_name_reaches_the_rows_or_the_form(self):
        """The Starts after hint (Apps rows, Edit, its form): no value
        anywhere, and no env name or ConfigMap name in any answer the hint
        adds to (Edit's own payload has always shown the app's own env)."""
        import server
        import homestead_lifecycle as LC
        ROUTER.forget("applinks")
        self.addCleanup(ROUTER.forget, "applinks")
        self.planted()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(server.KUBE_HELPERS, "kget", K.kget), \
                mock.patch.object(LC, "kget", K.kget), mock.patch.object(server.FLOW, "kget", K.kget):
            rows = server.WORKLOADS.get_workloads()
            form = START.form("lab", "api")   # after the rows: it uses only a reading already kept
            edit = server.WORKLOADS.workload_edit_payload("lab", "api", K.kget("/apis/apps/v1/namespaces/lab/deployments/api"))
            flow = server.FLOW.get_flow2()
        row = next(w for w in rows if (w["ns"], w["name"]) == ("lab", "api"))
        self.assertEqual([{"ns": "lab", "app": "db", "provides": "database"}], row["start_hint"], "the test is not vacuous")
        self.assertEqual(["db"], [h["app"] for h in form["hint"]], "the form's hint: not vacuous either")
        for name, answer in (("rows", rows), ("form", form), ("edit", edit), ("flow", flow), ("log", out.getvalue())):
            self.assertFalse(leaks(json.dumps(answer, default=str)), f"a value reached the {name}")
        for name, answer in (("rows", rows), ("form", form), ("flow", flow), ("log", out.getvalue())):
            text = json.dumps(answer, default=str)
            for env_name in ("API_DATABASE_URL", "API_url", "api-config", "DATABASE_URL", "REDIS_URL", "web-env", "via"):
                self.assertNotIn(env_name, text, f"{env_name} reached the {name}")


if __name__ == "__main__":
    unittest.main()
