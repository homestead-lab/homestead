"""Links between apps: which app's settings name which other app's Service.

An app's env values, and the values of the ConfigMaps it takes env from,
often name the database, cache or broker it uses ("db.lab.svc:5432",
"postgres://...@db:5432/app"). Here each value is searched for host names,
the host names are matched against Services, and each match becomes a link
from the app to the Deployment or StatefulSet behind that Service.

- No Secret is read: secretKeyRef and envFrom.secretRef are skipped. A
  Secret's values are shown to admins only (docs/security.md), and this is
  read for every role.
- Values never leave this module. They live in local variables while hosts
  are matched and are then dropped: a link carries only names (the env name,
  the ConfigMap's name, the Service, the app) and ports. No value is cached,
  logged or put in an error text; a log line carries counts, ns/name, the
  error's type and its HTTP code, never str(error).
- The bound: only the ConfigMaps an app names, in its own namespace, each
  read by name (never a list), data only, at most MAX_CONFIGMAPS a reading.
  A value longer than HOST_VALUE_MAX is a file, not an address, and is
  skipped whole.
"""
import re
import time
import urllib.parse

import homestead_kube as KUBE
import homestead_read_deadline as DEADLINE
import homestead_routes as ROUTER
import homestead_start_order as START_ORDER

# F5: an env name that says its value is an address, alone or after "_".
HOST_NAMES = ("HOST", "HOSTNAME", "HOSTS", "URL", "URI", "DSN", "ADDR", "ADDRESS", "SERVER", "SERVERS",
              "ENDPOINT", "BROKER")
HOST_VALUE_MAX = 1024
# Env names whose values name hosts the app does not use: an image or a
# version ("postgres:16"), or an allow list (NO_PROXY, ALLOWED_HOSTS).
NOT_HOST_SUFFIXES = ("_IMAGE", "_TAG", "_VERSION")
NOT_HOST_NAMES = ("NO_PROXY", "TRUSTED_PROXIES", "TRUSTED_PROXY", "ALLOWED_HOSTS", "ALLOWED_ORIGINS",
                  "ALLOWED_ORIGIN", "TRUSTED_ORIGINS", "TRUSTED_HOSTS", "TRUSTED_DOMAINS", "CORS_ORIGIN",
                  "CORS_ALLOW_ORIGIN")
# F8: what a target provides, by the base name of an image it runs, else by a port of its Service.
PROVIDER_IMAGES = {
    **dict.fromkeys(("postgres", "postgresql", "postgis", "timescaledb", "mariadb", "mysql", "mongo", "mongodb",
                     "couchdb", "influxdb", "clickhouse-server", "elasticsearch", "opensearch"), "database"),
    **dict.fromkeys(("redis", "valkey", "keydb", "dragonfly", "memcached"), "cache"),
    **dict.fromkeys(("mosquitto", "eclipse-mosquitto", "emqx", "rabbitmq", "nats"), "broker"),
}
PROVIDER_PORTS = {5432: "database", 3306: "database", 27017: "database", 6379: "cache", 11211: "cache",
                  1883: "broker", 8883: "broker", 5672: "broker", 4222: "broker"}
MAX_CONFIGMAPS = 100
MAX_VIA = 3
LINKS_SECONDS = 60
# While new readings fail, the last one kept is used up to this age, then none.
KEPT_AT_MOST = 2 * LINKS_SECONDS
CACHE_KEY = "applinks"

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")
_PORT = re.compile(r"[0-9]{1,5}")
_SPLIT = re.compile(r"[,\s]+")
_CUT = re.compile(r"[/?#]")


def _meta(obj):
    return obj.get("metadata") or {} if isinstance(obj, dict) else {}


def _ref(obj):
    meta = _meta(obj)
    return meta.get("namespace", ""), meta.get("name", "")


def _template(obj):
    return ((obj.get("spec") or {}).get("template") or {}) if isinstance(obj, dict) else {}


def names_host(env_name):
    """Whether an env name says its value is an address: one of HOST_NAMES,
    or one after "_" (DB_HOST, not GHOST or HOST_HEADER)."""
    if not isinstance(env_name, str):
        return False
    upper = env_name.upper()
    return any(upper == name or upper.endswith("_" + name) for name in HOST_NAMES)


def not_a_host_name(env_name):
    """Whether an env name says its value is not an address the app uses."""
    upper = env_name.upper() if isinstance(env_name, str) else ""
    return (upper.endswith(NOT_HOST_SUFFIXES)
            or any(upper == name or upper.endswith("_" + name) for name in NOT_HOST_NAMES))


def _host_port(piece):
    """(host, port or None) of one piece of a value, or None. Never raises."""
    if "://" in piece:
        piece = piece.split("://", 1)[1]
    authority = _CUT.split(piece, 1)[0]
    authority = authority.rpartition("@")[2]
    if not authority or authority.startswith("["):
        return None   # nothing, or an IPv6 literal
    port = None
    if ":" in authority:
        authority, _, digits = authority.rpartition(":")
        if not _PORT.fullmatch(digits) or not 1 <= int(digits) <= 65535:
            return None
        port = int(digits)
    host = authority.lower().rstrip(".")
    if len(host) > 253 or not _HOST.fullmatch(host):
        return None
    if all(label.isdigit() for label in host.split(".")):
        return None   # an IPv4 literal, or a bare number
    return host, port


def _keyword_dsn(pieces):
    """(host, port or None) of a keyword DSN ("host=db port=5432 user=app"),
    or None when the value has no host= part."""
    words = dict(piece.split("=", 1) for piece in pieces if "=" in piece and "://" not in piece)
    words = {key.lower(): value for key, value in words.items()}
    got = _host_port(words["host"]) if words.get("host") else None
    if got is None or got[1] is not None:
        return got
    port = words.get("port") or ""
    return (got[0], int(port)) if _PORT.fullmatch(port) and 1 <= int(port) <= 65535 else got


def _pieces(value):
    """(host, port or None, from a URL) for each host in a value; [] for one
    over HOST_VALUE_MAX or not a string. Never raises."""
    if not isinstance(value, str) or len(value) > HOST_VALUE_MAX:
        return []
    pieces = [piece for piece in _SPLIT.split(value) if piece]
    found = []
    keyword = _keyword_dsn(pieces)
    if keyword is not None:
        found.append((*keyword, False))
    for piece in pieces:
        got = _host_port(piece)
        if got is not None and (*got, "://" in piece) not in found:
            found.append((*got, "://" in piece))
    return found


def _hosts_in(value):
    """The lower-case host names in a value, with the port where one is
    given: [(host, port or None)]. A value is split on commas and white
    space; a scheme ("...://") and a "user:pw@" are dropped; the host is cut
    at the first "/", "?" or "#"; a keyword DSN gives its host= and port=.
    IP literals, anything that is not DNS characters and any value over
    HOST_VALUE_MAX are skipped. It never raises, whatever the value. Its
    results are pieces of values: only this module (and its tests) call it."""
    out = []
    for host, port, _ in _pieces(value):
        if (host, port) not in out:
            out.append((host, port))
    return out


def _candidates(env_name, value):
    """(host, port, from a URL) that may name a Service: nothing under an
    image, version or allow-list name; a bare word ("postgres") only under a
    host-like env name; a port, a dot or "://" always counts."""
    if not_a_host_name(env_name):
        return []
    found = _pieces(value)
    if names_host(env_name):
        return found
    return [(host, port, url) for host, port, url in found if url or port is not None or "." in host]


def service_named(host, ns, services):
    """The Services a host name reaches from an app in namespace ns, as
    cluster DNS answers: S (same namespace), S.N, S.N.svc..., and P.S.N.svc...
    for a pod of a headless S."""
    parts = host.split(".") if isinstance(host, str) else []
    found = []
    for svc in services or []:
        s_ns, s_name = _ref(svc)
        if not s_name:
            continue
        headless = ((svc.get("spec") or {}).get("clusterIP") == "None")
        if ((len(parts) == 1 and parts[0] == s_name and s_ns == ns)
                or (len(parts) == 2 and parts == [s_name, s_ns])
                or (len(parts) >= 3 and parts[:3] == [s_name, s_ns, "svc"])
                or (headless and len(parts) >= 4 and parts[1:4] == [s_name, s_ns, "svc"])):
            found.append(svc)
    return found


def _image_name(image):
    base = str(image or "").split("@", 1)[0].rsplit("/", 1)[-1]
    return base.split(":", 1)[0].lower()


def provides(workload, service, owners=1):
    """"database", "cache", "broker" or "": by the base name of an image the
    target runs (exact names only); else, only when the Service has that one
    owner, by a port of the Service. Behind a shared Service (a database and
    its exporter, pooler or backup job carry one label) only the image says."""
    for container in (_template(workload).get("spec") or {}).get("containers") or []:
        kind = PROVIDER_IMAGES.get(_image_name(container.get("image")))
        if kind:
            return kind
    if owners != 1:
        return ""
    for port in ((service or {}).get("spec") or {}).get("ports") or []:
        kind = PROVIDER_PORTS.get(port.get("port")) if isinstance(port, dict) else None
        if kind:
            return kind
    return ""


def _ports(service):
    """A Service's ports and numeric target ports."""
    out = set()
    for port in ((service or {}).get("spec") or {}).get("ports") or []:
        if isinstance(port, dict):
            out.update(p for p in (port.get("port"), port.get("targetPort")) if isinstance(p, int))
    return out


def _owners(service, workloads, user):
    """The Deployments and StatefulSets in the Service's namespace whose pod
    template its whole non-empty selector matches, never the user itself.
    An ExternalName Service, or one with no selector, has none."""
    spec = service.get("spec") or {}
    selector = spec.get("selector") or {}
    if spec.get("type") == "ExternalName" or not selector:
        return []
    ns = _ref(service)[0]
    out = []
    for workload in workloads:
        if _ref(workload)[0] != ns or _ref(workload) == user:
            continue
        labels = (_template(workload).get("metadata") or {}).get("labels") or {}
        if all(labels.get(k) == v for k, v in selector.items()):
            out.append(workload)
    return out


def _containers(workload):
    spec = _template(workload).get("spec") or {}
    return [c for c in (spec.get("initContainers") or []) + (spec.get("containers") or [])
            if isinstance(c, dict) and c.get("name") != START_ORDER.GATE]


def _users(workloads):
    """The apps scanned: Deployments and StatefulSets that are not never
    gated (F13). A StatefulSet is scanned for the arrows, though only a
    Deployment can wait (Link["user_kind"] says which)."""
    return [w for w in workloads if _ref(w)[1] and not START_ORDER.never_gated(*_ref(w))]


def _configmap_refs(workload):
    """(ns, name) of each ConfigMap the app takes env from, in its namespace."""
    ns = _ref(workload)[0]
    names = []
    for container in _containers(workload):
        for item in container.get("env") or []:
            ref = ((item or {}).get("valueFrom") or {}).get("configMapKeyRef") or {}
            names.append(ref.get("name"))
        for item in container.get("envFrom") or []:
            names.append(((item or {}).get("configMapRef") or {}).get("name"))
    return [(ns, name) for name in names if isinstance(name, str) and name]


def _wanted_keys(workloads):
    """{(ns, name): the keys a scanned app reads from it, or None for all
    (envFrom takes every key)}."""
    keys = {}
    for workload in _users(workloads):
        ns = _ref(workload)[0]
        for container in _containers(workload):
            for item in container.get("env") or []:
                ref = ((item or {}).get("valueFrom") or {}).get("configMapKeyRef") or {}
                if isinstance(ref.get("name"), str) and ref["name"] and isinstance(ref.get("key"), str):
                    wanted = keys.setdefault((ns, ref["name"]), set())
                    if wanted is not None:
                        wanted.add(ref["key"])
            for item in container.get("envFrom") or []:
                name = ((item or {}).get("configMapRef") or {}).get("name")
                if isinstance(name, str) and name:
                    keys[(ns, name)] = None
    return keys


def wanted_configmaps(workloads):
    """The ConfigMaps the scanned apps name: sorted, each once."""
    return sorted({ref for w in _users(workloads) for ref in _configmap_refs(w)})


def _env_values(workload, configmaps):
    """(env name, where it came from, value) for each value an app's env
    holds: env[].value literals, env[].valueFrom.configMapKeyRef and
    envFrom[].configMapRef (env name = prefix + key), from every container
    and init container but Homestead's start gate. Not read: secretKeyRef
    and envFrom.secretRef (no Secret is read), fieldRef, resourceFieldRef,
    $(VAR) expansion, command lines and files mounted from ConfigMaps."""
    ns = _ref(workload)[0]
    for container in _containers(workload):
        for item in container.get("env") or []:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            name = item["name"]
            if isinstance(item.get("value"), str):
                yield name, {"env": name, "from": "env"}, item["value"]
                continue
            ref = (item.get("valueFrom") or {}).get("configMapKeyRef") or {}
            data = configmaps.get((ns, ref.get("name"))) or {}
            if isinstance(ref.get("key"), str) and isinstance(data.get(ref["key"]), str):
                yield name, {"env": name, "from": "configmap", "configmap": ref["name"]}, data[ref["key"]]
        for item in container.get("envFrom") or []:
            ref = (item or {}).get("configMapRef") or {}
            prefix = item.get("prefix") if isinstance(item.get("prefix"), str) else ""
            for key, value in (configmaps.get((ns, ref.get("name"))) or {}).items():
                if isinstance(key, str) and isinstance(value, str):
                    yield prefix + key, {"env": prefix + key, "from": "configmap", "configmap": ref["name"]}, value


def _gate(target, service_name, port, workloads, services):
    """The Service and port a Starts after rule would use: the named Service
    if it can show readiness, else the first that can; None when none can."""
    found = START_ORDER.services_for(*_ref(target), workloads, services)
    if not found:
        return None
    chosen = next((s for s in found if s["name"] == service_name), found[0])
    return {"service": chosen["name"], "port": port if port in chosen["ports"] else chosen["ports"][0]}


def links(workloads, services, configmaps):
    """{(ns, name) of a user: [Link]}, one link per target, ordered by
    target. workloads is START_ORDER.targets() output; configmaps maps
    (ns, name) to its data. A Link holds names and ports only:
    {"ns", "app", "workload": the target's kind, "service": the Service the
    value named, "owners": how many apps that Service selects, "user_kind":
    the kind of the app that uses it (only a Deployment can wait), "provides",
    "via": where it was found, "gate": {"service", "port"} or None}."""
    out = {}
    for user in _users(workloads):
        ns, name = _ref(user)
        found = {}
        for env_name, via, value in _env_values(user, configmaps):
            for host, port, url in _candidates(env_name, value):
                for svc in service_named(host, ns, services):
                    if not url and port is not None and port not in _ports(svc):
                        continue   # "postgres:16" is an image tag, not a port
                    owners = _owners(svc, workloads, (ns, name))
                    for target in owners:
                        key = _ref(target)
                        link = found.get(key)
                        if link is None:
                            link = found[key] = {
                                "ns": key[0], "app": key[1], "workload": target.get("kind") or "Deployment",
                                "service": _ref(svc)[1], "owners": len(owners),
                                "user_kind": user.get("kind") or "Deployment",
                                "provides": provides(target, svc, len(owners)), "via": [],
                                "gate": _gate(target, _ref(svc)[1], port, workloads, services)}
                        if via not in link["via"] and len(link["via"]) < MAX_VIA:
                            link["via"].append(dict(via))
        if found:
            out[(ns, name)] = [found[key] for key in sorted(found)]
    return out


def _code(error):
    code = getattr(error, "code", None)
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def reading(get, deployments=None, services=None):
    """{"links", "not_read"}: three lists and at most MAX_CONFIGMAPS
    ConfigMaps, each read by name. A list that cannot be read raises.
    not_read counts the ConfigMaps that failed (a 404 is none) and those
    over the limit. deployments and services, when given, are the caller's
    own lists of them, read just now (the Apps list): they are not listed
    again."""
    workloads = START_ORDER.targets(KUBE.items("/apis/apps/v1/deployments", read=get) if deployments is None else deployments,
                                    KUBE.items("/apis/apps/v1/statefulsets", read=get))
    if services is None:
        services = KUBE.items("/api/v1/services", read=get)
    try:
        return _read_configmaps_and_link(workloads, services, get)
    except DEADLINE.Spent:
        raise   # its text is fixed (homestead_read_deadline.MESSAGE)
    except Exception:
        # Raised again with no text: the cache prints an error no one waited
        # for (homestead_cache._fly), and an error here could quote a value.
        raise RuntimeError("app links failed") from None


def _read_configmaps_and_link(workloads, services, get):
    wanted = wanted_configmaps(workloads)
    keys = _wanted_keys(workloads)
    configmaps, not_read = {}, 0
    for ns, name in wanted[:MAX_CONFIGMAPS]:
        path = f"/api/v1/namespaces/{urllib.parse.quote(ns, safe='')}/configmaps/{urllib.parse.quote(name, safe='')}"
        try:
            cm = KUBE.get_optional(path, read=get)
        except DEADLINE.Spent:
            raise   # the request's time ran out: a reading cut short is not kept
        except Exception as error:
            not_read += 1
            code = _code(error)
            print(f"app links: ConfigMap {ns}/{name} not read "
                  f"({f'HTTP {code}' if code is not None else type(error).__name__})", flush=True)
            continue
        if cm is None:
            continue
        data = cm.get("data") if isinstance(cm, dict) else None
        want = keys.get((ns, name))
        # Only what can be an address is kept: a short value of a key the app reads.
        configmaps[(ns, name)] = ({k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)
                                   and len(v) <= HOST_VALUE_MAX and (want is None or k in want)}
                                  if isinstance(data, dict) else {})
        del cm, data
    over = max(0, len(wanted) - MAX_CONFIGMAPS)
    if over:
        not_read += over
        print(f"app links: {over} ConfigMaps not read (at most {MAX_CONFIGMAPS} are read)", flush=True)
    return {"links": links(workloads, services, configmaps), "not_read": not_read}


def _too_old():
    """Whether the reading kept under CACHE_KEY is older than KEPT_AT_MOST.
    The cache serves the last one kept, of any age, while new readings fail."""
    at = ROUTER.CACHE.kept_at(CACHE_KEY)
    return at is not None and time.time() - at > KEPT_AT_MOST


def cached_links(get, deployments=None, services=None):
    """reading(get), kept LINKS_SECONDS per replica under CACHE_KEY; None,
    and one log line, when it cannot be read, or when the only reading left
    is older than KEPT_AT_MOST (new ones keep failing). deployments and
    services: as for reading()."""
    try:
        found = ROUTER.cached(CACHE_KEY, LINKS_SECONDS, lambda: reading(get, deployments, services))
    except Exception as error:
        code = _code(error)
        print(f"app links: not read ({type(error).__name__}{f' {code}' if code is not None else ''})", flush=True)
        return None
    if _too_old():
        print("app links: not read (the last reading is too old)", flush=True)
        return None
    return found


def kept_links():
    """The reading kept under CACHE_KEY, if one no older than KEPT_AT_MOST is
    kept, else None. It never starts a reading: for a request's own thread
    (Edit's form), where a cold or slow one could spend the request's
    deadline and make the route answer 503 (homestead_read_deadline)."""
    kept = ROUTER.CACHE.kept(CACHE_KEY)
    if kept is None or time.time() - kept[0] > KEPT_AT_MOST:
        return None
    return kept[1]


def request_links(get, deployments=None, services=None):
    """cached_links(), or on a thread with a request's deadline only
    kept_links(): the Apps list read directly on a request thread (the
    Dashboard, the setup guide) must not have its deadline cut by it."""
    if DEADLINE.remaining() is not None:
        return kept_links()
    return cached_links(get, deployments, services)


def links_of(found):
    """The per-app links of a reading, or None when it could not be read."""
    return None if found is None else found["links"]


def flow_uses(found, ns, name):
    """The Architecture card's "uses": [{"id", "provides"}]. Where each was
    found (via) stays on the server: the page does not show it."""
    return [{"id": f"w:{link['ns']}/{link['app']}", "provides": link["provides"]}
            for link in ((links_of(found) or {}).get((ns, name)) or [])]


def uses_state(found):
    """"read", "partial" (some ConfigMaps not read) or "unread"."""
    if found is None:
        return "unread"
    return "partial" if found.get("not_read") else "read"
