#!/bin/bash
SRC_DIR="/mnt/raid/nas/Movies/"
MAX_JOBS=4

while IFS= read -r -d '' f; do
  out="${f%.mkv}.remux.mkv"
  if [ ! -f "$out" ]; then
    echo "Remuxing: $f"
    ffmpeg -fflags +genpts -i "$f" -c copy "$out" </dev/null &
    while (( $(jobs -r -p | wc -l) >= MAX_JOBS )); do
      sleep 1
    done
  else
    echo "Already exists: $out"
  fi
done < <(find "$SRC_DIR" -type f -name "*.mkv" -print0)
wait
echo "All remux jobs complete."