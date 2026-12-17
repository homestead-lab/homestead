#!/usr/bin/env python3
"""Write charts/homestead, the Helm chart, from the manifests Homestead ships.

The chart installs the same objects as deploy/deploy.yaml and, optionally,
deploy/nodeprobe.yaml: its permissions are taken from deploy.yaml word for
word and its probe from homestead_probe, so the three cannot disagree. Only
the parts someone chooses at install - namespaces, address, storage - become
values. tests/test_chart.py fails if the checked-in chart and this output
disagree.

    python scripts/render_chart.py
"""
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "charts" / "homestead"
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "scripts"))

import homestead_probe as probe  # noqa: E402
import render_nodeprobe  # noqa: E402

RBAC_KINDS = ("ServiceAccount", "ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding")
APPS = "{{ .Values.workloadNamespace.name }}"
# Roles for Homestead's own namespace; every other Role is for the apps'.
OWN_ROLES = ("homestead-setup",)
SELF = "{{ .Release.Namespace }}"


def version():
    return render_nodeprobe.current_version()


CHART_YAML = """apiVersion: v2
name: homestead
description: Homelab control panel for Harvester, k3s and RKE2 - containers, VMs, Longhorn storage, shares and backups in one place.
type: application
version: {version}
appVersion: "{version}"
kubeVersion: ">=1.25.0-0"
home: https://github.com/homestead-lab/homestead
sources:
  - https://github.com/homestead-lab/homestead
icon: https://raw.githubusercontent.com/homestead-lab/homestead/main/web/icons/icon-192.png
keywords: [homelab, harvester, longhorn, kubevirt, k3s, rke2, dashboard]
maintainers:
  - name: wjcloudy
    url: https://github.com/wjcloudy
annotations:
  artifacthub.io/category: monitoring-logging
  artifacthub.io/links: |
    - name: Source
      url: https://github.com/homestead-lab/homestead
  artifacthub.io/images: |
    - name: homestead
      image: ghcr.io/homestead-lab/homestead:{version}
"""

VALUES = """# Homestead's Helm values. Everything else is fixed by the release.

image:
  repository: ghcr.io/homestead-lab/homestead
  # Empty: the chart's appVersion, which is the release this chart came with.
  tag: ""
  pullPolicy: IfNotPresent

# Where Homestead deploys containers, shares and the node probe. It can be the
# namespace Homestead itself is installed in. An existing namespace is used as
# it is; one Homestead creates is kept when the chart is uninstalled, because
# your apps live in it.
workloadNamespace:
  name: lab
  create: true

service:
  type: LoadBalancer
  port: 8088
  # The LAN address Homestead is reached on. Empty lets the load balancer pick.
  loadBalancerIP: ""
  # Harvester's load balancer (kube-vip) takes the address from an annotation.
  kubeVip: true
  annotations: {}

persistence:
  # Settings, users, history and the audit log. Off keeps them only until the
  # pod restarts.
  enabled: true
  # Empty: the cluster's default class. On Harvester a migratable class
  # (harvester-longhorn, longhorn-r2) cannot be mounted by a second node, so
  # running more than one copy of Homestead needs a shareable class later.
  storageClass: ""
  accessMode: ReadWriteOnce
  size: 2Gi
  # A claim of your own for the data, used at install. Once Homestead runs,
  # an upgrade keeps the claim it is using, which a data move may have changed.
  existingClaim: ""

# The class new volumes default to on the Deploy and Import pages. Empty: the
# cluster's default.
storageClass: ""

# Filesystem identity Samba uses on shared volumes. Apps may keep different
# UIDs, but need this GID and UMASK=002 for group access. Existing descendants
# need a separate migration when changing groups; their owners are preserved.
samba:
  uid: 100
  gid: 101

# Homestead published through a Cloudflare Tunnel behind Cloudflare Access:
# requests that came through Cloudflare without Access's signature are refused.
cloudflareAccess:
  teamDomain: ""
  aud: ""

# More settings for Homestead, as a container's env list: any variable in the
# Configuration table of docs/reference.md that has no value of its own above,
# such as ENABLE_NODE_POWER or SESSION_TTL_HOURS. One the chart sets from a
# value above, or that belongs to the image, cannot be set here.
#   extraEnv:
#     - name: SESSION_TTL_HOURS
#       value: "24"
extraEnv: []

resources:
  requests:
    cpu: 50m
    memory: 96Mi
  limits:
    memory: 256Mi

# Homestead's permissions. Off only if you manage an equivalent ClusterRole
# yourself; Homestead keeps its own role current after install either way.
rbac:
  create: true

# A one-time setup code chosen ahead, for the first administrator (#737):
# 10 characters from 0-9 and A-Z without I, L, O and U, as ABCD-EFGH-JK.
# Empty: Homestead makes one. Either way it is in the Secret homestead-setup
# until the first account exists; clear this value after install. A code that
# made the first admin never opens setup again. Set it at install: added on a
# later upgrade it clashes with the Secret Homestead already made.
setupCode: ""

# Temperatures, host devices (a Coral, a Zigbee stick, an iGPU), every disk and
# drive health from each node. Its SMART reader runs privileged, because
# smartctl needs the raw drives; turn it off to go without drive health.
nodeprobe:
  enabled: true
"""

HELPERS = """{{- define "homestead.labels" -}}
app: homestead
app.kubernetes.io/name: homestead
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "homestead.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}
{{- end -}}
"""

NOTES = """Homestead {{ .Chart.AppVersion }} is starting in {{ .Release.Namespace }}.

{{- if eq .Values.service.type "LoadBalancer" }}
{{- if .Values.service.loadBalancerIP }}
Open http://{{ .Values.service.loadBalancerIP }}:{{ .Values.service.port }}
{{- else }}
Its address, once the load balancer has given one:
  kubectl -n {{ .Release.Namespace }} get service homestead
{{- end }}
{{- end }}

The first visit sets up the admin account. It asks for the one-time setup
code{{ if .Values.setupCode }} you set in setupCode{{ end }}, which this command shows:
  kubectl -n {{ .Release.Namespace }} get secret homestead-setup -o jsonpath='{.data.code}' | base64 -d

Apps are deployed to the {{ .Values.workloadNamespace.name }} namespace.
{{- if .Values.nodeprobe.enabled }}
The node probe reports temperatures, devices and drive health from every node.
{{- end }}

There is only one Homestead per cluster: its objects have fixed names.
"""

SETUP_CODE = """{{- with .Values.setupCode }}
{{- if not (regexMatch "^[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{4}-?[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{4}-?[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{2}$" .) }}
{{- fail "setupCode must be 10 characters from 0-9 and A-Z without I, L, O and U, such as ABCD-EFGH-JK" }}
{{- end }}
# The setup code chosen ahead (#737). Homestead deletes this Secret once the
# first account exists.
apiVersion: v1
kind: Secret
type: Opaque
metadata:
  name: homestead-setup
  namespace: {{ $.Release.Namespace }}
  labels:
    {{- include "homestead.labels" $ | nindent 4 }}
stringData:
  code: {{ . | upper | quote }}
{{- end }}
"""

NAMESPACE = """{{- if and .Values.workloadNamespace.create (ne .Values.workloadNamespace.name .Release.Namespace) }}
{{- if not (lookup "v1" "Namespace" "" .Values.workloadNamespace.name) }}
apiVersion: v1
kind: Namespace
metadata:
  name: {{ .Values.workloadNamespace.name }}
  annotations:
    # Your apps live here: uninstalling Homestead must not take them with it.
    helm.sh/resource-policy: keep
{{- end }}
{{- end }}
"""

HOMESTEAD = """{{- $image := include "homestead.image" . }}
{{- /*
Homestead changes its own Deployment: Redundancy sets the replicas and the
strategy, and a data move switches the data claim. Helm sets every field the
chart renders back to the chart's value at the next upgrade, which would undo
a data move and drop to one copy. So once Homestead runs, the chart keeps
what the running Deployment has; persistence.existingClaim picks the claim at
install. Without a cluster to read (helm template, Argo CD) lookup finds
nothing and the chart's own values apply, as before.
*/}}
{{- $live := dig "spec" dict (lookup "apps/v1" "Deployment" .Release.Namespace "homestead") }}
{{- $replicas := int (dig "replicas" 1 $live) }}
{{- if lt $replicas 1 }}{{ $replicas = 1 }}{{ end }}
{{- $strategy := dig "strategy" dict $live }}
{{- $claim := .Values.persistence.existingClaim | default "homestead-data" }}
{{- range (dig "template" "spec" "volumes" (list) $live) }}
{{- if and (eq (dig "name" "" .) "data") (dig "persistentVolumeClaim" "claimName" "" .) }}
{{- $claim = dig "persistentVolumeClaim" "claimName" "" . }}
{{- end }}
{{- end }}
{{- if and .Values.persistence.enabled (eq $claim "homestead-data") }}
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: homestead-data
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "homestead.labels" . | nindent 4 }}
  annotations:
    # Settings, users and history outlive an uninstall.
    helm.sh/resource-policy: keep
spec:
  accessModes: [{{ .Values.persistence.accessMode }}]
  {{- with .Values.persistence.storageClass }}
  storageClassName: {{ . }}
  {{- end }}
  resources:
    requests:
      storage: {{ .Values.persistence.size }}
---
{{- end }}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: homestead
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "homestead.labels" . | nindent 4 }}
  annotations:
    homestead.io/update-sources: {{ printf "{\\"homestead\\":\\"%s\\"}" $image | squote }}
spec:
  replicas: {{ $replicas }}
  strategy:
    {{- if $strategy }}
    {{- toYaml $strategy | nindent 4 }}
    {{- else }}
    # One pod mounts the data volume at a time; see deploy/deploy.yaml.
    type: Recreate
    {{- end }}
  selector:
    matchLabels:
      app: homestead
  template:
    metadata:
      labels:
        app: homestead
        lab-workload: "true"
    spec:
      serviceAccountName: homestead
      securityContext:
        fsGroup: 10001
        fsGroupChangePolicy: OnRootMismatch
      # Long enough for a stopping copy to leave the Service and finish what is
      # in flight (server/homestead_shutdown.py).
      terminationGracePeriodSeconds: 30
      tolerations:
        - key: node.kubernetes.io/unreachable
          operator: Exists
          effect: NoExecute
          tolerationSeconds: 15
        - key: node.kubernetes.io/not-ready
          operator: Exists
          effect: NoExecute
          tolerationSeconds: 15
      initContainers:
        - name: data-permissions
          image: {{ $image }}
          imagePullPolicy: {{ .Values.image.pullPolicy }}
          command: ["sh", "-c", "chown 10001:10001 /data && chmod 0770 /data"]
          securityContext:
            runAsUser: 0
            runAsGroup: 0
            runAsNonRoot: false
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
              add: ["CHOWN", "FOWNER", "DAC_OVERRIDE"]
          volumeMounts:
            - name: data
              mountPath: /data
      containers:
        - name: homestead
          image: {{ $image }}
          imagePullPolicy: {{ .Values.image.pullPolicy }}
          env:
            - name: PORT
              value: "8080"
            - name: WEBROOT
              value: "/web"
            - name: DATA_DIR
              value: "/data"
            - name: DEFAULT_NS
              value: {{ .Values.workloadNamespace.name | quote }}
            - name: SMB_NAMESPACE
              value: {{ .Values.workloadNamespace.name | quote }}
            - name: SAMBA_UID
              value: {{ .Values.samba.uid | quote }}
            - name: SAMBA_GID
              value: {{ .Values.samba.gid | quote }}
            - name: STORAGE_CLASS
              value: {{ .Values.storageClass | quote }}
            - name: LB_IP
              value: {{ .Values.service.loadBalancerIP | quote }}
            - name: HOMESTEAD_NODEPROBE_AUTO_INSTALL
              value: {{ .Values.nodeprobe.enabled | quote }}
            - name: CF_ACCESS_TEAM_DOMAIN
              value: {{ .Values.cloudflareAccess.teamDomain | quote }}
            - name: CF_ACCESS_AUD
              value: {{ .Values.cloudflareAccess.aud | quote }}
            # The release this is: Settings then gives the Helm upgrade, never
            # the manifest's permissions file, which names another namespace.
            - name: HOMESTEAD_HELM_RELEASE
              value: {{ .Release.Name | quote }}
            {{- $fixed := list "PORT" "WEBROOT" "DATA_DIR" "DEFAULT_NS" "SMB_NAMESPACE" "SAMBA_UID" "SAMBA_GID" "STORAGE_CLASS" "LB_IP" "HOMESTEAD_NODEPROBE_AUTO_INSTALL" "CF_ACCESS_TEAM_DOMAIN" "CF_ACCESS_AUD" "HOMESTEAD_HELM_RELEASE" "HOMESTEAD_VERSION" "NODEPROBE_SCRIPTS" }}
            {{- range .Values.extraEnv }}
            {{- if has .name $fixed }}
            {{- fail (printf "extraEnv cannot set %s: the chart or the image owns it" .name) }}
            {{- end }}
            {{- end }}
            {{- if .Values.extraEnv }}
            {{- toYaml .Values.extraEnv | nindent 12 }}
            {{- end }}
          ports:
            - containerPort: 8080
              name: http
          resources:
            {{- toYaml .Values.resources | nindent 12 }}
          securityContext:
            runAsUser: 10001
            runAsGroup: 10001
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          readinessProbe:
            httpGet:
              path: /readyz?check=data
              port: 8080
            initialDelaySeconds: 3
            timeoutSeconds: 3
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8080
            initialDelaySeconds: 15
            timeoutSeconds: 3
            periodSeconds: 20
          volumeMounts:
            - name: data
              mountPath: /data
      volumes:
        - name: data
          {{- if not .Values.persistence.enabled }}
          emptyDir: {}
          {{- else }}
          persistentVolumeClaim:
            claimName: {{ $claim }}
          {{- end }}
---
apiVersion: v1
kind: Service
metadata:
  name: homestead
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "homestead.labels" . | nindent 4 }}
    homestead.io/managed: "true"
  {{- $annotations := deepCopy .Values.service.annotations }}
  {{- if and .Values.service.loadBalancerIP .Values.service.kubeVip }}
  {{- $_ := set $annotations "kube-vip.io/loadbalancerIPs" .Values.service.loadBalancerIP }}
  {{- end }}
  {{- with $annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  type: {{ .Values.service.type }}
  {{- if and .Values.service.loadBalancerIP (not .Values.service.kubeVip) }}
  loadBalancerIP: {{ .Values.service.loadBalancerIP }}
  {{- end }}
  selector:
    app: homestead
  ports:
    - name: http
      port: {{ .Values.service.port }}
      targetPort: 8080
      protocol: TCP
"""

PROBE_CONFIG = """{{- if .Values.nodeprobe.enabled }}
apiVersion: v1
kind: ConfigMap
metadata:
  name: homestead-nodeprobe
  namespace: {{ .Values.workloadNamespace.name }}
data:
  {{- (.Files.Glob "files/probe/*").AsConfig | nindent 2 }}
{{- end }}
"""


def rbac():
    """The permission objects from deploy.yaml, with their namespaces made
    Homestead's own (the service account) or the apps' (the console role)."""
    text = (ROOT / "deploy" / "deploy.yaml").read_text(encoding="utf-8")
    docs = [d.strip("\n") for d in re.split(r"(?m)^---\s*$", text)]
    out = []
    for doc in docs:
        kind = re.search(r"(?m)^kind: (\w+)\s*$", doc)
        if not kind or kind.group(1) not in RBAC_KINDS:
            continue
        # metadata.namespace sits at two spaces, a subject's at four.
        if re.search(r"(?m)^  name: homestead-nodeprobe$", doc):
            # The probe's account runs beside it, with the apps; its Role and
            # binding reach Homestead's Deployment and pods, in the release's namespace.
            doc = re.sub(r"(?m)^  namespace: lab$", f"  namespace: {APPS if kind.group(1) == 'ServiceAccount' else SELF}", doc)
            out.append(re.sub(r"(?m)^    namespace: lab$", f"    namespace: {APPS}", doc))
            continue
        if kind.group(1) in ("Role", "RoleBinding") and not re.search(r"(?m)^  name: (?:%s)$" % "|".join(OWN_ROLES), doc):
            doc = re.sub(r"(?m)^  namespace: lab$", f"  namespace: {APPS}", doc)
        else:
            doc = re.sub(r"(?m)^  namespace: lab$", f"  namespace: {SELF}", doc)
        doc = re.sub(r"(?m)^    namespace: lab$", f"    namespace: {SELF}", doc)
        out.append(doc)
    return "{{- if .Values.rbac.create }}\n" + "\n---\n".join(out) + "\n{{- end }}\n"


def probe_daemonset(release):
    daemonset = [d for d in probe.manifest(release, namespace="__APPS__") if d["kind"] == "DaemonSet"][0]
    text = "\n".join(render_nodeprobe.emit(daemonset)) + "\n"
    text = text.replace("namespace: __APPS__", f"namespace: {APPS}")
    text = text.replace(f"ghcr.io/homestead-lab/homestead:{release}", '{{ include "homestead.image" . }}')
    # The probe restarts when its scripts change, as Homestead does itself.
    marker = "    metadata:\n      labels:\n        app: homestead-nodeprobe\n"
    assert marker in text, "the probe's pod template changed shape"
    text = text.replace(marker, marker + "      annotations:\n"
                        "        checksum/scripts: {{ (.Files.Glob \"files/probe/*\").AsConfig | sha256sum }}\n", 1)
    # The probe's own account comes with the chart's RBAC (rbac()): named only
    # when the chart creates it, as a pod naming a missing account never starts.
    spec_marker = "    spec:\n      terminationGracePeriodSeconds: 2\n"
    assert spec_marker in text, "the probe's pod spec changed shape"
    text = text.replace(spec_marker, "    spec:\n      {{- if .Values.rbac.create }}\n      serviceAccountName: homestead-nodeprobe\n"
                        "      {{- end }}\n      terminationGracePeriodSeconds: 2\n", 1)
    return "{{- if .Values.nodeprobe.enabled }}\n" + text + "{{- end }}\n"


def files(release):
    """Every file of the chart: path -> text."""
    out = {
        "LICENSE": (ROOT / "LICENSE").read_text(encoding="utf-8"),
        "Chart.yaml": CHART_YAML.format(version=release),
        "values.yaml": VALUES,
        ".helmignore": "*.tgz\n.git/\n",
        "templates/_helpers.tpl": HELPERS,
        "templates/NOTES.txt": NOTES,
        "templates/namespace.yaml": NAMESPACE,
        "templates/rbac.yaml": rbac(),
        "templates/setup-code.yaml": SETUP_CODE,
        "templates/homestead.yaml": HOMESTEAD,
        "templates/nodeprobe-scripts.yaml": PROBE_CONFIG,
        "templates/nodeprobe.yaml": probe_daemonset(release),
    }
    for name, text in probe.shipped_scripts().items():
        out[f"files/probe/{name}"] = text
    return out


if __name__ == "__main__":
    release = version()
    if CHART.exists():
        shutil.rmtree(CHART)
    for rel, text in files(release).items():
        path = CHART / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote charts/homestead for {release}")
