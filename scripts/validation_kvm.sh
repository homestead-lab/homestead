#!/usr/bin/env bash
# Disposable Ubuntu Actions runners only. KVM needs no third-party packages.
set -euo pipefail
source_list=/etc/apt/sources.list.d/ubuntu.sources
if [[ ! -s "$source_list" ]]; then
  source_list=/etc/apt/sources.list
fi
test -s "$source_list"
apt_options=(-o "Dir::Etc::sourcelist=$source_list" -o Dir::Etc::sourceparts=-
             -o APT::Get::List-Cleanup=false -o Acquire::Retries=3)
packages=(qemu-system-x86 qemu-utils cloud-image-utils)
if [[ ${HA:-false} == true ]]; then
  packages+=(libvirt-daemon-system libvirt-clients dnsmasq-base iproute2)
fi
sudo apt-get "${apt_options[@]}" update -qq
sudo apt-get "${apt_options[@]}" install -y -qq "${packages[@]}"
if [[ ${HA:-false} == true ]]; then
  sudo systemctl start libvirtd
fi
