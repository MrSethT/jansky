#!/bin/bash
# Moves the AI HAT+ 2 to a newer HailoRT (5.5.0, else 5.4.0), so it can run Gemma 4 E2B.
#
#   ~/beepo hat-upgrade         upgrade, download the models built for it, test Qwen3 + Whisper, then use Gemma
#   ~/beepo hat-upgrade back    go back to HailoRT 5.3.0 and Qwen3, exactly as before
#
# The 5.3.0 models stay where they are; the new ones go in ~/jansky-v2/models/hailo-<version>/ (HEF_DIR).
set -uo pipefail
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
VENV=~/jansky-v2/venv
MODELS=~/jansky-v2/models
DL=~/jansky-v2/downloads
ENVF=~/.beepo.env
mkdir -p "$DL"; touch "$ENVF"

stop_beepo() { systemctl --user stop beepo beepo-hat 2>/dev/null; }
start_beepo() {
  systemctl --user is-enabled -q beepo-hat 2>/dev/null && systemctl --user start beepo-hat
  systemctl --user is-enabled -q beepo 2>/dev/null && systemctl --user start beepo
}
set_env() { sed -i "/^$1=/d" "$ENVF"; [ -n "$2" ] && echo "$1=$2" >> "$ENVF"; }

if [ "${1:-}" = back ]; then
  echo "== Going back to HailoRT 5.3.0 and Qwen3 =="
  stop_beepo
  set_env HEF_DIR ""; set_env HAT_BRAIN ""
  sudo apt-mark unhold hailort hailort-pcie-driver >/dev/null 2>&1
  bash "$DIR/hat-setup.sh" || exit 1
  echo; echo "Back on 5.3.0. If it said to reboot:  sudo reboot   (Beepo starts by itself after)"
  [ -e /dev/h1x-0 ] && start_beepo
  exit 0
fi

echo "== Looking for a newer HailoRT for the Hailo-10H =="
VER=""; BASE=""
for v in 5.5.0 5.4.0; do
  for y in 2026 2027; do
    for m in 12 11 10 09 08 07 06 05 04 03 02 01; do
      url="https://dev-public.hailo.ai/${y}_${m}/Hailo10"
      if curl -fsIL -o /dev/null "$url/hailort_${v}_arm64.deb"; then VER=$v; BASE=$url; break 3; fi
    done
  done
done
if [ -z "$VER" ]; then
  echo "Couldn't find HailoRT 5.4 or 5.5 on Hailo's public server, so nothing was changed."
  echo "Tell Claude; it may need the download link from hailo.ai/developer-zone."
  exit 1
fi
echo "  found HailoRT $VER at $BASE"
HEFS="$MODELS/hailo-$VER"
mkdir -p "$HEFS"

free_gb=$(df --output=avail -BG "$HOME" | tail -1 | tr -dc '0-9')
[ "$free_gb" -ge 8 ] || { echo "Only ${free_gb} GB free; this needs about 8 GB (new models). Nothing changed."; exit 1; }

echo; echo "== 1/4  Downloading the models built for $VER (about 6 GB, resumes if cut off) =="
for name in Qwen3-1.7B-Instruct Whisper-Small Gemma4-E2B-Instruct; do
  [ -s "$HEFS/$name.hef" ] && { echo "  $name: already here"; continue; }
  echo "  $name..."
  curl -fL --retry 3 -C - -o "$HEFS/$name.hef.part" "https://dev-public.hailo.ai/v$VER/blob/$name.hef" \
    && mv "$HEFS/$name.hef.part" "$HEFS/$name.hef" \
    || { echo "Download of $name failed. Run ~/beepo hat-upgrade again to resume. Nothing else changed yet."; exit 1; }
done

echo; echo "== 2/4  HailoRT $VER and the HAT driver =="
stop_beepo
sudo apt-mark unhold hailort hailort-pcie-driver >/dev/null 2>&1
sed -e "s|^HAILO_VER=.*|HAILO_VER=\"$VER\"|" -e "s|^HAILO_DL=.*|HAILO_DL=\"$BASE\"|" "$DIR/../install.sh" > "$DL/install-$VER.sh"
if ! SKIP_RESPEAKER=1 SKIP_APP=1 bash "$DL/install-$VER.sh"; then
  echo; echo "The driver install failed. Go back with:  ~/beepo hat-upgrade back"
  exit 1
fi

echo; echo "== 3/4  Hailo's Python package $VER =="
WHEEL="hailort-${VER}-cp313-cp313-linux_aarch64.whl"
curl -fL --retry 3 -o "$DL/$WHEEL" "$BASE/$WHEEL" && "$VENV/bin/pip" install -q --force-reinstall --no-deps "$DL/$WHEEL" \
  || { echo "Couldn't install $WHEEL. Go back with:  ~/beepo hat-upgrade back"; exit 1; }

set_env HEF_DIR "$HEFS"
# The old driver stays loaded in memory until a reboot, and the new HailoRT can't talk to it
# (HAILO_SOC_CONNECT failed / DRIVER_OPERATION_FAILED). So always reboot after the driver changes.
if true; then
  set_env HAT_BRAIN gemma
  echo; echo "Installed. Now reboot so the new driver loads:  sudo reboot"
  echo "Then check it:  ~/beepo hat-test     (Beepo will use Gemma; back to Qwen3: ~/beepo brain qwen3)"
  echo "If anything is wrong:  ~/beepo hat-upgrade back"
  exit 0
fi

echo; echo "== 4/4  Testing: Qwen3 and Whisper, then Gemma =="
if HEF_DIR="$HEFS" HAT_BRAIN=qwen3 "$VENV/bin/python" "$DIR/beepo_hat.py" --test && \
   HEF_DIR="$HEFS" HAT_BRAIN=gemma "$VENV/bin/python" "$DIR/beepo_hat.py" --test; then
  set_env HAT_BRAIN gemma
  start_beepo
  echo; echo "Done: Beepo now thinks with Gemma 4 E2B. Back to Qwen3: ~/beepo brain qwen3. Undo everything: ~/beepo hat-upgrade back"
else
  echo; echo "A test failed (see above). Go back with:  ~/beepo hat-upgrade back"
  exit 1
fi
