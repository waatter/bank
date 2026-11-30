#!/usr/bin/env python3
"""Build TROPOS_Finals_Slides.pptx from rendered high-DPI slide PNGs + HTML speaker notes."""
import glob
import os
import re
from html import unescape
from pptx import Presentation
from pptx.util import Inches

DIR = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(DIR, "tropos-finals-deck.html")
PAGES_DIR = os.path.join(DIR, "pages")
PPTX_PATH = os.path.join(DIR, "TROPOS_Finals_Slides.pptx")

with open(HTML_PATH, "r", encoding="utf-8") as f:
    html_text = f.read()

# Extract data-code, data-title, data-notes per slide
pattern = re.compile(
    r'<section\s+class="slide[^"]*"[^>]*data-code="([^"]*)"[^>]*data-title="([^"]*)"[^>]*data-notes="([^"]*)"',
    re.DOTALL,
)
meta = pattern.findall(html_text)
pngs = sorted(glob.glob(os.path.join(PAGES_DIR, "slide-*.png")))
assert len(pngs) == len(meta), f"Mismatch: {len(pngs)} PNGs vs {len(meta)} slides in HTML"

prs = Presentation()
prs.slide_width = Inches(13.3333)
prs.slide_height = Inches(7.5)
blank_layout = prs.slide_layouts[6]

for idx, (png_path, (code, title, notes)) in enumerate(zip(pngs, meta), start=1):
    slide = prs.slides.add_slide(blank_layout)
    slide.shapes.add_picture(png_path, Inches(0), Inches(0), width=prs.slide_width, height=prs.slide_height)
    notes_slide = slide.notes_slide
    notes_slide.notes_text_frame.text = f"[{code}] {unescape(title)}\n\n{unescape(notes)}"

prs.save(PPTX_PATH)
print(f"Saved {PPTX_PATH} with {len(prs.slides)} slides and speaker notes.")
