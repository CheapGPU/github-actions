#!/usr/bin/env bash
# Install the immutable release in the existing runner's temporary directory.
set -euo pipefail
version=0.63.0
architecture="$(uname -m)"
case "$architecture" in
  x86_64) sha=f55cdc13e8e1f6930ba7e812d7791e0aa443a4caf7e5d830eec4051030d4a52c ;;
  aarch64) sha=c7f0139eda43604fa2d0beea811c00c48818615747d1ab55720f1be13101fabf ;;
  *) echo "Unsupported Linux runner architecture for Vector" >&2; exit 1 ;;
esac
target="$architecture-unknown-linux-gnu"
tool="$RUNNER_TEMP/cheapgpu-vector-$version-$target"
if [[ ! -x "$tool" ]]; then
  scratch="$(mktemp -d "$RUNNER_TEMP/vector.XXXXXX")"
  trap 'rm -rf "$scratch"' EXIT
  archive="$scratch/vector.tar.gz"
  # The hosted H100 job hit 120 seconds after receiving 92% of the archive
  # (CheapGPU/virtual-gpu#314). Allow five minutes per transfer and one retry,
  # starting within 305 seconds, so setup cannot wait indefinitely for the CDN.
  # Retry a truncated response too. Curl rewrites this named output on retry.
  curl --fail --silent --show-error --location \
    --max-time 300 --retry 1 --retry-max-time 305 --retry-all-errors \
    "https://install.datadoghq.com/vector/$version/vector-$version-$target.tar.gz" \
    --output "$archive"
  printf '%s  %s\n' "$sha" "$archive" | sha256sum --check --status
  tar -xOzf "$archive" "./vector-$target/bin/vector" > "$scratch/vector"
  chmod 755 "$scratch/vector"
  mv "$scratch/vector" "$tool"
fi
# Check the static policy before the first diagnostic can contain credentials.
(cd -- "$(dirname -- "$0")" && env -i "$tool" validate --no-environment --config-yaml diagnostic_redaction.yaml) >&2
printf '%s\n' "$tool"
