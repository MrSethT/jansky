for id in $(sed -n 's/^ *[0-9]* \[\([^ ]*\) *\].*/\1/p' /proc/asound/cards); do
  echo "== $id: $(grep "\[$id *\]" /proc/asound/cards | sed 's/.*\]: //')"
  amixer -c "$id" scontrols 2>/dev/null | sed -n "s/^Simple mixer control '\(.*\)',.*/\1/p" | while read -r c; do
    printf '   %-22s %s\n' "$c" "$(amixer -c "$id" sget "$c" 2>/dev/null | grep -oE '\[[0-9]+%\]|\[(on|off)\]|\[-?[0-9.]+dB\]' | sort -u | tr '\n' ' ')"
  done
done
if command -v wpctl >/dev/null; then
  echo "== PipeWire (desktop sound)"
  wpctl status 2>/dev/null | sed -n '/^Audio/,/^Video/p' | grep -E 'Sinks|Sources|vol:|\*' | grep -v Video
  echo "   default speaker: $(wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>&1)"
  echo "   default mic:     $(wpctl get-volume @DEFAULT_AUDIO_SOURCE@ 2>&1)"
fi
