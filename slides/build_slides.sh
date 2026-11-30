#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
HTML="$DIR/tropos-finals-deck.html"
PDF="$DIR/TROPOS_Finals_Slides.pdf"
PAGES_DIR="$DIR/pages"
QA_DIR="$DIR/qa"

rm -rf "$PAGES_DIR"
mkdir -p "$PAGES_DIR" "$QA_DIR"

echo "1) Exporting 21-page 16:9 PDF via headless Chrome..."
"$CHROME" \
  --headless=new \
  --disable-gpu \
  --no-pdf-header-footer \
  --allow-file-access-from-files \
  --virtual-time-budget=7000 \
  --print-to-pdf="$PDF" \
  "file://$HTML"

echo "2) Verifying PDF dimensions and fonts..."
pdfinfo "$PDF" | grep -E 'Pages:|Page size:|File size:'
pdffonts "$PDF" | awk 'NR>2 {print $1}' | sed 's/^[A-Z]*+//' | sort -u

echo "3) Rendering 150 DPI PNG per slide..."
pdftoppm -png -r 150 "$PDF" "$PAGES_DIR/slide"
ls -1 "$PAGES_DIR"/slide-*.png | wc -l

echo "4) Building native PowerPoint (.pptx) with embedded speaker notes..."
python3 "$DIR/export_pptx.py"

echo "5) Generating QA contact sheets (main 9 + appendix 12)..."
python3 - <<PY
import glob
from PIL import Image

pngs = sorted(glob.glob("$PAGES_DIR/slide-*.png"))
imgs = [Image.open(p) for p in pngs]
tw, th = 960, 540

def make_grid(items, cols, out_path):
    rows = (len(items) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * tw + (cols + 1) * 16, rows * th + (rows + 1) * 16), (34, 30, 26))
    for i, im in enumerate(items):
        r, c = divmod(i, cols)
        resized = im.resize((tw, th), Image.Resampling.LANCZOS)
        canvas.paste(resized, (16 + c * (tw + 16), 16 + r * (th + 16)))
    canvas.save(out_path)
    print("Saved grid:", out_path)

make_grid(imgs[:9], 3, "$QA_DIR/grid_main_9.png")
make_grid(imgs[9:], 3, "$QA_DIR/grid_appendix_12.png")
PY

echo "Slides build finished."
