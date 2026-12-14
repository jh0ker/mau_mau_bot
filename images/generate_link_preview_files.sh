#!/usr/bin/env bash
set -euo pipefail

# Parse --force flag
FORCE=false
ANNOUNCED=false
for arg in "$@"; do
  [[ "$arg" == "--force" ]] && FORCE=true
done

if ! command -v magick >/dev/null 2>&1; then
  echo "Error: ImageMagick 'magick' command is required." >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WIDTH=500
HEIGHT=380
SIZE="${WIDTH}x${HEIGHT}"
OUTPUT_BASE="${SCRIPT_DIR}/landscape/${SIZE}"

# Convert WebP card images to 500x380 PNGs with a centered white background.
convert_webp_to_png() {
  local input_folder="$1"
  local output_folder="$2"

  mkdir -p "$output_folder"

  for webp_file in "$input_folder"/*.webp; do
    [[ -e "$webp_file" ]] || continue

    local filename
    filename=$(basename "$webp_file" .webp)
    local output_file="${output_folder}/${filename}.png"

    if [[ -f "$output_file" ]] && [[ "$FORCE" == false ]]; then
      if [[ "$ANNOUNCED" == false ]]; then
        echo -e "\e[32m[NOTICE]\e[0m : Some files already exist. Use --force to overwrite them."
        ANNOUNCED=true
      fi
      continue
    fi

    echo "Processing $webp_file -> $output_file"

    magick "$webp_file" \
      -resize "$SIZE" \
      -background white \
      -gravity center \
      -extent "$SIZE" \
      -alpha remove \
      -flatten \
      "$output_file"
  done
}

for deck in classic classic_colorblind; do
  convert_webp_to_png "${SCRIPT_DIR}/${deck}/webp" "${OUTPUT_BASE}/${deck}"
done
