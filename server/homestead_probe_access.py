"""Who may read the node probe: Homestead's own pods.

The probe answers on three ports of its pod: telemetry (9099), drive health
(9100) and, where an admin enabled it, VM placement (9101). Homestead reads
them, and keeps one NetworkPolicy beside the probe that lets its own pods in
there and nobody else. Where the cluster's network plugin enforces no
policies it changes nothing.

The kubelet's readiness checks come from the pod's own host, which a policy
never keeps out. The probe's own requests go out, and are not limited.
Policies add up: a monitoring system that reads the probe too gets a policy
of its own beside this one, which Homestead leaves alone.

Homestead keeps a policy only where the policy can tell its pods from others.
A probe or a Homestead someone moved to the host's network has the host's
address, a Homestead without its app label is not selected, and one that does
not find its own pod cannot tell: then it keeps none, and removes the one it
had, so that readings never stop because of it.

The probe's DaemonSet owns the policy, so Kubernetes removes it with the
probe. The leader keeps it every ten minutes (ensure).
"""
import urllib.error

import homestead_kube as KUBE
import homestead_names as NAMES

POLICY = NAMES.NODEPROBE
PORTS = (9099, 9100, 9101)
LOG = {"made": "only Homestead's pods may read the node probe now",
       "updated": "the node probe's network policy brought up to date",
       "removed": "the node probe's network policy removed: it cannot tell Homestead's pods from others here "
                  "(Homestead or the probe is on the host's network, or Homestead's pods have no app label)"}


def policy(daemonset, home):
    """The policy for this probe: Homestead's pods, in its namespace home, on the probe's ports."""
    meta = daemonset["metadata"]
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": POLICY, "namespace": meta["namespace"], "labels": {NAMES.key("managed"): "true"},
                         "ownerReferences": [{"apiVersion": "apps/v1", "kind": "DaemonSet",
                                              "name": meta["name"], "uid": meta["uid"]}]},
            "spec": {"podSelector": daemonset["spec"]["selector"],
                     "policyTypes": ["Ingress"],
                     "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": home}},
                                            "podSelector": {"matchLabels": {"app": NAMES.BRAND}}}],
                                  "ports": [{"protocol": "TCP", "port": port} for port in PORTS]}]}}


def _same(found, want):
    meta, wanted = found.get("metadata") or {}, want["metadata"]
    owners = [(row.get("name"), row.get("uid")) for row in meta.get("ownerReferences") or []]
    return (found.get("spec") == want["spec"]
            and all((meta.get("labels") or {}).get(k) == v for k, v in wanted["labels"].items())
            and owners == [(row["name"], row["uid"]) for row in wanted["ownerReferences"]])


def _told_apart(daemonset, pod):
    """Whether a policy can let this Homestead pod in to the probe, and applies to the probe."""
    probe = (daemonset["spec"].get("template") or {}).get("spec") or {}
    return (not probe.get("hostNetwork") and not (pod.get("spec") or {}).get("hostNetwork")
            and ((pod.get("metadata") or {}).get("labels") or {}).get("app") == NAMES.BRAND)


def _owned(found):
    """Only reconcile a policy marked and owned by the node probe, including a prior install."""
    meta = found.get("metadata") or {}
    owners = meta.get("ownerReferences") or []
    return (meta.get("uid") and meta.get("resourceVersion") and not meta.get("deletionTimestamp")
            and (meta.get("labels") or {}).get(NAMES.key("managed")) == "true"
            and len(owners) == 1 and owners[0].get("apiVersion") == "apps/v1"
            and owners[0].get("kind") == "DaemonSet" and owners[0].get("name") == NAMES.NODEPROBE
            and bool(owners[0].get("uid")))


def ensure(kget, ksend, namespace, home, pod_name):
    """Keep the probe's policy while the probe, in namespace, is installed.
    home and pod_name are Homestead's own namespace and pod. Returns "made",
    "updated", "removed", or "" when nothing changed."""
    daemonset = KUBE.get_optional(f"/apis/apps/v1/namespaces/{namespace}/daemonsets/{NAMES.NODEPROBE}", read=kget)
    if not daemonset or daemonset["metadata"].get("deletionTimestamp"):
        return ""                               # no probe: its policy goes with it
    # On the host's network HOSTNAME is the host's, so there is no pod of that name.
    pod = (KUBE.get_optional(f"/api/v1/namespaces/{home}/pods/{pod_name}", read=kget) if pod_name else None) or {}
    policies = f"/apis/networking.k8s.io/v1/namespaces/{namespace}/networkpolicies"
    ours = KUBE.get_optional(f"{policies}/{POLICY}", read=kget)
    if ours is not None and not _owned(ours):
        return ""  # A matching name does not grant permission to take over another policy.
    if not _told_apart(daemonset, pod):
        if ours is None:
            return ""
        try:
            ksend("DELETE", f"{policies}/{POLICY}", {
                "apiVersion": "v1", "kind": "DeleteOptions",
                "preconditions": {k: ours["metadata"][k] for k in ("uid", "resourceVersion")}})
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            return ""
        return "removed"
    want = policy(daemonset, home)
    if ours is None:
        try:
            ksend("POST", policies, want)
        except urllib.error.HTTPError as error:
            if error.code != 409:               # another replica made it first
                raise
            return ""
        return "made"
    if _same(ours, want):
        return ""
    want["metadata"]["resourceVersion"] = ours["metadata"].get("resourceVersion", "")
    ksend("PUT", f"{policies}/{POLICY}", want)
    return "updated"
