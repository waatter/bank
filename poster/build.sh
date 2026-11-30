#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
HTML="$DIR/tropos-poster-a2.html"
PDF="$DIR/TROPOS_Final_Poster_A2_Print.pdf"
PREVIEW="$DIR/TROPOS_Final_Poster_A2_Preview.png"
QA_DIR="$DIR/qa"

mkdir -p "$QA_DIR"

echo "1) Exporting A2 Print PDF via headless Chrome..."
"$CHROME" \
  --headless=new \
  --disable-gpu \
  --no-pdf-header-footer \
  --allow-file-access-from-files \
  --virtual-time-budget=6000 \
  --print-to-pdf="$PDF" \
  "file://$HTML"

echo "2) Inspecting PDF dimensions, page count, and embedded fonts..."
pdfinfo "$PDF"
pdffonts "$PDF"

echo "3) Rendering 200 DPI preview PNG..."
pdftoppm -png -r 200 -singlefile "$PDF" "$DIR/TROPOS_Final_Poster_A2_Preview"

echo "4) Generating quadrant crops for visual QA..."
python3 - <<PY
from PIL import Image
im = Image.open("$PREVIEW")
w, h = im.size
print(f"Preview dimensions: {w}x{h}")
bands = [
    ("01_top_hero.png", (0, 0, w, int(h * 0.25))),
    ("02_upper_mid_cosmograph.png", (0, int(h * 0.16), w, int(h * 0.44))),
    ("03_lower_mid_mechanism.png", (0, int(h * 0.40), w, int(h * 0.72))),
    ("04_bottom_evidence_future.png", (0, int(h * 0.66), w, h)),
]
for name, box in bands:
    im.crop(box).save(f"$QA_DIR/{name}")
    print("Saved QA crop:", name, box)
PY

echo "Done."
