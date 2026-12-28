#!/usr/bin/env bash
set -euo pipefail

mode=$1
force_ipv4=$2
extra=$3
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]]
packages=(qemu-system-x86 qemu-utils xorriso)
case "$mode" in
  qemu) ;;
  libvirt) packages+=(libvirt-daemon-system libvirt-clients) ;;
  *) echo 'Virtualization mode must be qemu or libvirt.' >&2; exit 1 ;;
esac
apt=(apt-get)
case "$force_ipv4" in
  true) apt+=(-o Acquire::ForceIPv4=true) ;;
  false) ;;
  *) echo 'force-ipv4 must be true or false.' >&2; exit 1 ;;
esac
[[ "$extra" != *$'\n'* ]]
read -r -a extra_packages <<< "$extra"
for package in "${extra_packages[@]}"; do
  [[ "$package" =~ ^[a-z0-9][a-z0-9+.-]*$ ]] || { echo 'Invalid extra APT package name.' >&2; exit 1; }
done

action_dir=$(dirname -- "$0")
/usr/bin/python3 -I "$action_dir/../vm-cpu-profiles/vm_cpu_profiles.py" runner
sudo /usr/bin/python3 "$action_dir/../setup-ubuntu-mirror/configure.py"
# Stop after any failed index download so APT cannot install from stale indexes.
sudo "${apt[@]}" update --error-on=any
sudo env DEBIAN_FRONTEND=noninteractive "${apt[@]}" install --yes --no-install-recommends \
  "${packages[@]}" "${extra_packages[@]}"
if [[ "$mode" == libvirt ]]; then
  sudo systemctl start libvirtd.socket
  sudo virsh --connect qemu:///system version
fi
