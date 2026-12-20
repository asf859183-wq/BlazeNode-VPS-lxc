#!/usr/bin/env bash
# BlazeNodes KVM node setup (Debian/Ubuntu). Installs QEMU + tools and downloads the base OS image.
cd "$(dirname "$(readlink -f "$0")")"; DATA="$PWD/data"
SUDO=""; [ "$(id -u)" != 0 ] && SUDO="sudo"
IMG_URL="${FN_IMAGE_URL:-https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img}"
$SUDO apt-get update -y
$SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y python3 qemu-system-x86 qemu-utils cloud-image-utils genisoimage openssh-client curl ca-certificates
mkdir -p "$DATA/images" "$DATA/vms"
if [ ! -f "$DATA/images/base.qcow2" ]; then
  curl -fL "$IMG_URL" -o "$DATA/images/base.download" || exit 1
  want="$(curl -fsSL "$(dirname "$IMG_URL")/SHA256SUMS" | awk -v f="*$(basename "$IMG_URL")" '$2==f{print $1}')"
  got="$(sha256sum "$DATA/images/base.download" | awk '{print $1}')"
  [ -n "$want" ] && [ "$want" = "$got" ] || { echo "Checksum mismatch"; rm -f "$DATA/images/base.download"; exit 1; }
  mv "$DATA/images/base.download" "$DATA/images/base.qcow2"
fi
ARCH=$(uname -m); case "$ARCH" in aarch64|arm64) A=arm64;; *) A=amd64;; esac
[ -x ./cloudflared ] || command -v cloudflared >/dev/null || { curl -fL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$A" -o cloudflared && chmod +x cloudflared; }
[ -e /dev/kvm ] && echo "KVM available: VMs will be fast." || echo "NOTE: no /dev/kvm -> slow software emulation. Use an LXC node on this host instead."
echo "Setup done. Start the node with: ./start.sh"
