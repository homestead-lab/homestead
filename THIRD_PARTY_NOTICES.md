# Third-party notices

Homestead's original work is source-available under [Apache License 2.0 with
Commons Clause 1.0](LICENSE). **Third-party components retain their own terms;
the Commons Clause does not apply to them or restrict their independent use,
modification, sale or redistribution under their respective licences.** This
includes files with their own notices, even when shipped in the same repository,
Helm chart or container image. It is written against
Python's standard library and plain browser JavaScript, with an optional
node-allocation collector using gRPC and Protocol Buffers. What ships, what it runs, and what it reads
are listed here with their terms.

## Bundled in this repository and the Homestead image

| Component | Where | Licence |
|---|---|---|
| Kubernetes PodResources v1 schema (adapted from v1.32.0) and generated Python messages | `server/probe/podresources.proto`, `server/probe/podresources_pb2.py` | Apache-2.0; [full licence](licenses/KUBERNETES-PODRESOURCES.txt). Go-specific options and the unused Get RPC were removed; field numbers are unchanged. |
| [Monaco Editor](https://github.com/microsoft/monaco-editor) 0.52.2 (a trimmed subset) | `web/vendor/monaco/` | MIT - © Microsoft Corporation; [`LICENSE`](web/vendor/monaco/LICENSE); embedded components and Codicon terms are in upstream [`ThirdPartyNotices.txt`](web/vendor/monaco/ThirdPartyNotices.txt) |
| Codicon icon font, shipped with Monaco | `web/vendor/monaco/vs/base/browser/ui/codicons/codicon/codicon.ttf` | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) - © Microsoft Corporation, from [vscode-codicons](https://github.com/microsoft/vscode-codicons) |
| [noVNC](https://github.com/novnc/noVNC) 1.7.0 (`core` and `vendor` from the npm package) | `web/vendor/novnc/` | MPL-2.0 - © the noVNC authors (see [`AUTHORS`](web/vendor/novnc/AUTHORS)); [overview](web/vendor/novnc/LICENSE.txt), [full MPL text](web/vendor/novnc/docs/LICENSE.MPL-2.0). Unmodified source is included in `core/`; the exact package is [@novnc/novnc 1.7.0](https://registry.npmjs.org/@novnc/novnc/-/novnc-1.7.0.tgz). MPL-covered files and modifications remain under MPL-2.0, independently of Homestead's licence. |
| noVNC DES implementation | `web/vendor/novnc/core/crypto/des.js` | Its retained header includes Widget Workshop, AT&T and Jef Poskanzer attributions and permissive terms; see that source file and noVNC's BSD licence texts. |
| [xterm.js](https://github.com/xtermjs/xterm.js) 6.0.0 and its fit add-on 0.11.0 (`lib` and `css` from the npm packages) | `web/vendor/xterm/` | MIT - © The xterm.js authors; [`LICENSE`](web/vendor/xterm/LICENSE) and the add-on's separate [`LICENSE-addon-fit`](web/vendor/xterm/LICENSE-addon-fit). Unmodified. |
| [Inter Tight](https://github.com/rsms/inter-tight) 3.004, weights 400–800 (the variable `InterTight[wght].ttf` from [googlefonts/inter-gf-tight](https://github.com/googlefonts/inter-gf-tight) at `c194f94c`) | `web/vendor/fonts/inter-tight/` | [SIL OFL 1.1](web/vendor/fonts/inter-tight/OFL.txt) - © 2022 The Inter Project Authors. No Reserved Font Name. Modified: narrowed to weights 400–800 and split into two woff2 files by character (`scripts/subset_fonts.py`); no glyph changed. |
| [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) 2.304, weights 400–700 (the variable `JetBrainsMono[wght].ttf` from the `v2.304` tag) | `web/vendor/fonts/jetbrains-mono/` | [SIL OFL 1.1](web/vendor/fonts/jetbrains-mono/OFL.txt) - © 2020 The JetBrains Mono Project Authors. No Reserved Font Name. Modified: narrowed to weights 400–700 and split into two woff2 files by character (`scripts/subset_fonts.py`); no glyph changed. |
| pako, shipped with noVNC | `web/vendor/novnc/vendor/pako/` | MIT - © Vitaly Puzrin; see [`web/vendor/novnc/vendor/pako/LICENSE`](web/vendor/novnc/vendor/pako/LICENSE) |

## In the Homestead container image

The image is built on the official [`python:3.12-alpine`](https://hub.docker.com/_/python)
image: the Python interpreter and standard library (PSF License) on Alpine
Linux, whose packages carry their own licences. The image adds these packages;
Python wheel versions and hashes are pinned in `requirements-topology.txt`.
Python wheel licence files remain installed with the packages. Alpine packages
and their source obligations are independent of Homestead's licence. The GPL
utilities below are unmodified, separately executable programs invoked through
command-line interfaces; they are not linked into Homestead. Redistributors must
provide corresponding source as required by their licences for the exact binary
versions they distribute; a link to a moving upstream branch alone is not a
substitute for that obligation.

| Package | Why | Licence |
|---|---|---|
| [grpcio](https://github.com/grpc/grpc) | bounded local PodResources RPCs in the optional allocation collector | Apache-2.0 |
| [protobuf](https://github.com/protocolbuffers/protobuf) | PodResources message decoding | BSD-3-Clause |
| [typing-extensions](https://github.com/python/typing_extensions) | gRPC runtime dependency | PSF-2.0 |
| [smartmontools](https://www.smartmontools.org/) | reading drive health in the node probe's SMART sidecar | GPL-2.0-or-later; unmodified, installed from Alpine's package repository, whose [source](https://gitlab.alpinelinux.org/alpine/aports) is published |
| [rsync](https://rsync.samba.org/) | verified copies of Homestead's persistent data | GPL-3.0-or-later; [full licence](licenses/RSYNC-GPL-3.0.txt); unmodified Alpine package; [upstream source](https://rsync.samba.org/ftp/rsync/src/) and [Alpine packaging](https://gitlab.alpinelinux.org/alpine/aports/-/tree/master/main/rsync) |

## Images Homestead starts in your cluster

Homestead pulls these from their publishers when a feature needs them; none is
bundled or modified. Each licence was read from the publisher's own repository
(the link in the table), not from this page's history.

| Image | Used for | Licence |
|---|---|---|
| `registry.k8s.io/pause:3.9` | image pre-pulls | Apache-2.0 |
| `rustfs/rustfs` | the built-in backup object store (S3), the default | Apache-2.0 - [RustFS licence](https://github.com/rustfs/rustfs/blob/main/LICENSE) |
| `quay.io/minio/minio` | optional backup storage | AGPL-3.0 - run unmodified as a separate service |
| `dperson/samba` | shared folders over SMB (Network Shares) | AGPL-3.0 for the image's own scripts - [dperson/samba licence](https://github.com/dperson/samba/blob/master/LICENSE); it runs [Samba](https://www.samba.org/), GPL-3.0 - [Samba licence](https://github.com/samba-team/samba/blob/master/COPYING). Run unmodified as a separate service. |
| `pedroetb/nfs-server` | shared folders over NFS (Network Shares) | MIT for the image build - [nfs-server-image licence](https://gitlab.com/pedroetb-projects/nfs-server-image/-/blob/master/LICENSE); its entrypoint script comes from [ehough/docker-nfs-server](https://github.com/ehough/docker-nfs-server), GPL-3.0 - [licence](https://github.com/ehough/docker-nfs-server/blob/develop/LICENSE). Run unmodified as a separate service. |
| `alpine` | scheduled jobs, and the helper pods of earlier releases | MIT for the [image build](https://github.com/alpinelinux/docker-alpine/blob/master/LICENSE); Alpine's packages carry their own licences |
| `quay.io/kubevirt/macvtap-cni` | a VM's own address on the LAN, on k3s and RKE2 hosts without a bridge | Apache-2.0 - [macvtap-cni licence](https://github.com/kubevirt/macvtap-cni/blob/main/LICENSE) |
| `rancher/k3s-upgrade`, `rancher/rke2-upgrade` | upgrading k3s or RKE2 through Rancher's System Upgrade Controller | Apache-2.0 - [k3s](https://github.com/k3s-io/k3s/blob/main/LICENSE), [RKE2](https://github.com/rancher/rke2/blob/master/LICENSE) |

## Add-ons Homestead installs

Installed from their publishers' Helm chart repositories or release manifests
when a person turns the add-on on, unmodified. The chart repositories for
kube-vip and RKE2 carry no licence file of their own, so the licence given is
that of the project the chart installs.

| Add-on | Installed from | Licence |
|---|---|---|
| Longhorn | `https://charts.longhorn.io` | Apache-2.0 - [Longhorn licence](https://github.com/longhorn/longhorn/blob/master/LICENSE) |
| kube-vip | `https://kube-vip.github.io/helm-charts` | Apache-2.0 - [kube-vip licence](https://github.com/kube-vip/kube-vip/blob/main/LICENSE) |
| Multus | `https://rke2-charts.rancher.io` (the RKE2 chart) | Apache-2.0 - [Multus CNI licence](https://github.com/k8snetworkplumbingwg/multus-cni/blob/master/LICENSE) |
| KubeVirt and the Containerized Data Importer | the projects' GitHub releases | Apache-2.0 - [KubeVirt](https://github.com/kubevirt/kubevirt/blob/main/LICENSE), [CDI](https://github.com/kubevirt/containerized-data-importer/blob/main/LICENSE) |
| System Upgrade Controller | [its GitHub releases](https://github.com/rancher/system-upgrade-controller/releases) | Apache-2.0 - [licence](https://github.com/rancher/system-upgrade-controller/blob/master/LICENSE) |

## Loaded at runtime

- **App Store listings** - read on demand from the public
  [Community Applications feed](https://github.com/Squidly271/AppFeed) (or a feed
  set in Settings) and never bundled. Templates, descriptions and icons belong to
  their authors; the feed declares no licence of its own, so Homestead only
  displays it and links back to each template's project and support pages.
  Anyone redistributing or hosting the catalogue should get permission from its
  maintainers.
- **App icons** set on a workload are fetched from the address given and cached
  by content hash; they belong to their projects.

## Trademarks

Homestead is an independent project and is not affiliated with, endorsed or
sponsored by any of the following. Names are used only to say what Homestead
works with.

- Unraid® is a registered trademark of Lime Technology, Inc.
- Harvester, Rancher and Longhorn are trademarks of SUSE LLC. Longhorn is a
  Cloud Native Computing Foundation project.
- Kubernetes® is a registered trademark of The Linux Foundation.
- Docker® is a registered trademark of Docker, Inc.
- Cloudflare® is a registered trademark of Cloudflare, Inc.
