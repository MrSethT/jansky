#!/bin/bash
# Sets up the AI HAT+ 2 for Beepo:
#   1. HailoRT 5.3.0 and its PCIe driver, using the jansky installer (skips the reSpeaker and the Jansky app).
#      Never `apt install hailo-h10-all`: that's 5.1.1, which can't run Qwen3.
#   2. Hailo's Python package into Beepo's venv.
#   3. The models: Qwen3 1.7B (brain, 2.9 GB) and Whisper Small (ears, 0.4 GB). Downloads resume if cut off.
set -euo pipefail
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
VENV=~/jansky-v2/venv
MODELS=~/jansky-v2/models
DL=~/jansky-v2/downloads
HAILO_VER="5.3.0"
HAILO_DL="https://dev-public.hailo.ai/2026_04/Hailo10"
HAILO_WHEEL="hailort-${HAILO_VER}-cp313-cp313-linux_aarch64.whl"
HAILO_HEF="https://dev-public.hailo.ai/v${HAILO_VER}/blob"
FILES=("Qwen3-1.7B-Instruct.hef|$HAILO_HEF/Qwen3-1.7B-Instruct.hef|2880748478"
       "Whisper-Small.hef|$HAILO_HEF/Whisper-Small.hef|405920082")
mkdir -p "$MODELS" "$DL"

fetch() {  # resumable download, checked for size
  local url=$1 out=$2 size=${3:-}
  if [[ -f "$out" && ( -z "$size" || $(stat -c %s "$out") -eq "$size" ) ]]; then return 0; fi
  curl -fL --retry 3 -C - -o "$out.part" "$url" || { rm -f "$out.part"; curl -fL --retry 3 -o "$out.part" "$url"; }
  [[ -z "$size" || $(stat -c %s "$out.part") -eq "$size" ]] || { echo "Download of $(basename "$out") is incomplete. Run ~/beepo hat-setup again to resume."; exit 1; }
  mv "$out.part" "$out"
}

echo "== 1/3  HailoRT $HAILO_VER and the HAT driver =="
SKIP_RESPEAKER=1 SKIP_APP=1 bash "$DIR/../install.sh"

echo; echo "== 2/3  Hailo's Python package =="
fetch "$HAILO_DL/$HAILO_WHEEL" "$DL/$HAILO_WHEEL"
"$VENV/bin/pip" install -q "$DL/$HAILO_WHEEL"
echo "  installed"

echo; echo "== 3/3  The HAT models (about 3.3 GB) =="
free_gb=$(df --output=avail -BG "$HOME" | tail -1 | tr -dc '0-9')
for entry in "${FILES[@]}"; do
  IFS='|' read -r name url size <<<"$entry"
  if [[ -f "$MODELS/$name" && $(stat -c %s "$MODELS/$name") -eq "$size" ]]; then echo "  $name: already here"; continue; fi
  [[ "$free_gb" -ge 4 ]] || { echo "Only ${free_gb} GB free; the models need about 4 GB."; exit 1; }
  echo "  downloading $name ($((size / 1000000)) MB)..."
  fetch "$url" "$MODELS/$name" "$size"
done

echo
if [[ -e /dev/h1x-0 ]]; then
  echo "All set. Next:  ~/beepo hat-test"
else
  echo "All set, but the HAT driver loads on the next boot. Run:  sudo reboot"
  echo "Then:  ~/beepo hat-test"
fi
