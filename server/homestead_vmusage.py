"""What each running VM is using: CPU, memory and disk traffic.

A VM runs inside its virt-launcher pod, so the metrics API's figures for that
pod are the VM's CPU and memory, QEMU's own small share included. They are
taken from homestead_kube_metrics' background reading when the list is
asked for, with that reading's state, so neither lags behind it (#928). Disk
traffic is not in the metrics API: KubeVirt's virt-handler on each node
counts every VM's reads and writes, and publishes the counts on its metrics
endpoint. A count becomes a rate between two readings, so readings are taken
in the background every half minute, on a thread of their own (sample_apart),
and the page shows the rate between the last two.

Each part is best effort: a cluster without metrics-server has no CPU or
memory figures, and one whose virt-handler cannot be reached from Homestead
has no disk figures. What is missing is left out, never made up.
"""
import re
import ssl
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import homestead_fetch as FETCH
import homestead_kube as KUBE
import homestead_kube_metrics as KUBE_METRICS
from homestead_kubevirt_cr import KUBEVIRTS
import homestead_memory as MEMORY

kget = None
HANDLER = "virt-handler"
PORT = 8443
TIMEOUT = 3           # seconds one wait on the socket may take
SECONDS = 5           # and the whole answer, from connecting to its last byte
# Not measured on a real host: an estimate of 200 bytes a series and 200 series
# a VM gives 8 MB for 200 VMs, on a host set to take that many pods.
LIMIT = 16 << 20
# Answers held at once. Together with LIMIT this bounds the memory a sample
# takes: homestead_fetch holds an answer twice while it joins the pieces.
MAX_WORKERS = 2
READ = b"kubevirt_vmi_storage_read_traffic_bytes_total"
WRITE = b"kubevirt_vmi_storage_write_traffic_bytes_total"
# Rates from readings further apart than this say little about now.
STALE = 180
_lock = threading.Lock()
_turn = threading.Lock()    # held while sample_apart's thread runs
_readings = []        # the last two: {"at": time, "io": {(ns, vm): [read, write]}}
_note = {"io": ""}
LINE = re.compile(rb'^(' + READ + b'|' + WRITE + rb')\{([^}\n]*)\}[ \t]+([-+0-9.eE]+|NaN)', re.M)
LABEL = re.compile(rb'(\w+)="((?:[^"\\]|\\.)*)"')


def bind(_kget):
    global kget
    kget = _kget


def _cores(value):
    value = str(value or "0")
    if value.endswith("n"):
        return int(value[:-1]) / 1e9
    if value.endswith("u"):
        return int(value[:-1]) / 1e6
    if value.endswith("m"):
        return int(value[:-1]) / 1e3
    return float(value)


# Memory use in bytes, every Kubernetes suffix; 0 when unreadable (#20-8).
_bytes = MEMORY.quantity_bytes


def parse_io(answer):
    """Each VM's bytes read and written so far, summed over its drives. The
    answer stays bytes: as text it could take four times the memory."""
    out = {}
    for match in LINE.finditer(answer if isinstance(answer, bytes) else str(answer or "").encode()):
        if match.group(3) == b"NaN":
            continue
        labels = dict(LABEL.findall(match.group(2)))
        key = tuple(labels.get(name, b"").decode("utf-8", "replace") for name in (b"namespace", b"name"))
        if not key[1]:
            continue
        row = out.setdefault(key, [0.0, 0.0])
        row[0 if match.group(1) == READ else 1] += float(match.group(3))
    return out


def _fetch(ip):
    context = ssl.create_default_context()
    # virt-handler serves its metrics with its own certificate, as Prometheus
    # reads them; only counters come back, and nothing is sent.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return FETCH.get(f"https://{ip}:{PORT}/metrics", context=context, limit=LIMIT, seconds=SECONDS,
                     timeout=TIMEOUT, what="virt-handler's answer").body


def _read_handlers(handlers, fetch):
    """[(pod, its VMs' counts or None)] for every handler, MAX_WORKERS
    at a time. Each answer is dropped once its counts are out."""
    if not handlers:
        return []

    def one(pod):
        try:
            return pod, parse_io(fetch(pod["status"]["podIP"]))
        except Exception:
            return pod, None
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(handlers))) as pool:
        return list(pool.map(one, handlers))


def _handlers():
    """KubeVirt's own running virt-handler pods: those its DaemonSet owns, by
    uid, in the namespace of its settings object (harvester-system on
    Harvester). An object counts once KubeVirt's operator has deployed it:
    observedDeploymentID is set then and stays through later upgrades. Read
    again for every sample, so an upgrade that replaces the pods or the
    DaemonSet is followed at the next one."""
    objects = (KUBE.get_optional(KUBEVIRTS, read=kget) or {}).get("items") or []
    installed = [kv for kv in objects if (kv.get("status") or {}).get("observedDeploymentID")]
    selector = urllib.parse.quote("kubevirt.io=virt-handler", safe="")
    found = []
    for ns in sorted({kv["metadata"]["namespace"] for kv in installed}):
        own = {ds["metadata"]["uid"] for ds in KUBE.items(f"/apis/apps/v1/namespaces/{ns}/daemonsets", read=kget)
               if ds["metadata"]["name"] == HANDLER}
        found += [p for p in KUBE.items(f"/api/v1/namespaces/{ns}/pods?labelSelector={selector}", read=kget)
                  if _owner(p) in own and (p.get("status") or {}).get("phase") == "Running" and p["status"].get("podIP")]
    return found


def _owner(pod):
    """The uid of the DaemonSet that runs the pod, or ""."""
    return next((o.get("uid") or "" for o in pod["metadata"].get("ownerReferences") or []
                 if o.get("controller") and o.get("kind") == "DaemonSet"), "")


def _cpu_and_memory(items):
    """Per VM, from metrics-server's pod figures: CPU cores and memory bytes."""
    usage = {}
    try:
        for m in items:
            meta = m.get("metadata") or {}
            vm = (meta.get("labels") or {}).get("vm.kubevirt.io/name") or ""
            if not vm and str(meta.get("name", "")).startswith("virt-launcher-"):
                vm = re.sub(r"-[a-z0-9]{5}$", "", meta["name"][len("virt-launcher-"):])
            if not vm:
                continue
            containers = m.get("containers") or []
            usage[(meta.get("namespace", ""), vm)] = {
                "cpu": sum(_cores((c.get("usage") or {}).get("cpu")) for c in containers),
                "mem": sum(_bytes((c.get("usage") or {}).get("memory")) for c in containers)}
    except Exception:
        pass
    return usage


def sample(fetch=None, now=None):
    """Take one reading of every running VM's disk counters."""
    fetch = fetch or _fetch
    now = now or time.time()
    io, failed, unread = {}, [], False
    try:
        handlers = _handlers()
    except Exception:
        handlers, unread = [], True
    # MAX_WORKERS handlers at once (#976): one that does not answer holds up
    # one of them, for SECONDS at most.
    for pod, counts in _read_handlers(handlers, fetch):
        if counts is None:
            failed.append((pod.get("spec") or {}).get("nodeName") or pod["status"]["podIP"])
        else:
            io.update(counts)
    with _lock:
        # Kept also when no host answered: an earlier rate is not shown as now's.
        _readings.append({"at": now, "io": io})
        del _readings[:-2]
        _note["io"] = (f"virt-handler on {', '.join(failed)} did not answer, so disk traffic there is unknown"
                       if failed else "" if handlers
                       else "KubeVirt's pods could not be read, so disk traffic is unknown" if unread
                       else "no virt-handler found to read disk traffic from")


def sample_apart():
    """sample() on a thread of its own, so a slow host does not hold up the
    caller, which also builds the pages. One at a time: while the last one
    still runs, nothing is started. Returns whether one was."""
    if not _turn.acquire(blocking=False):
        return False

    def run():
        try:
            sample()
        except Exception as error:
            print(f"VM usage: {str(error)[:160]}", flush=True)
        finally:
            _turn.release()
    try:
        threading.Thread(target=run, name="vm-usage", daemon=True).start()
    except RuntimeError:        # no thread to be had now: the next turn tries again
        _turn.release()
        return False
    return True


def usage(now=None):
    """Per VM: CPU cores, memory bytes, and disk read and write bytes/s; and
    the note on disk traffic."""
    return measured(now)[:2]


def measured(now=None):
    """usage(), with the state of its CPU and memory figures
    (homestead_kube_metrics): both from the background reading now, not
    the last sample (#928); once that loop runs, metrics-server is not
    asked here."""
    now = now or time.time()
    items, metrics = KUBE_METRICS.read("pods", kget, now=now)
    figures = _cpu_and_memory(items)
    with _lock:
        rates = {}
        if len(_readings) == 2 and now - _readings[1]["at"] < STALE:
            before, after = _readings
            span = max(1.0, after["at"] - before["at"])
            for key, (read, write) in after["io"].items():
                if key in before["io"]:
                    # A counter that went backwards is a VM that restarted.
                    rates[key] = [max(0.0, read - before["io"][key][0]) / span,
                                  max(0.0, write - before["io"][key][1]) / span]
        out = {}
        for key in set(figures) | set(rates):
            row = dict(figures.get(key) or {})
            if key in rates:
                row["read_bps"], row["write_bps"] = (round(x) for x in rates[key])
            out[key] = row
        return out, _note["io"], metrics
