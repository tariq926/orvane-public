r"""Generate the portrait (`packages/orvane/common/portrait.json`) from a source image.

A developer tool, run by hand; Orvane ships only its output, so it needs no image library at run
time. Needs Pillow and numpy (not Orvane dependencies; the system Python usually has both).

Each terminal cell gets the printable character that best matches that patch of the picture in
two ways at once: its ink density matches the patch's brightness (so the face keeps its tones),
and where the patch has structure, its strokes follow it (so edges, eyelids and lips come out as
`/ \ | _ ( )` and the like rather than as noise). Each cell keeps its own colour, lifted so thin
glyphs still read; the irises are drawn dense and bright, with a glow around them.

The mouth is animated by warping the picture itself before it is turned into characters: the
lower face is pushed down from the line between the lips, most at the centre and not at all at
the corners, which opens a lens-shaped dark mouth like a real jaw. Each opening is stored as the
rows that differ from the closed face.

Usage:
    python3 scripts/make_portrait.py scripts/portrait-source.jpg [--preview PREVIEW.png]
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent.parent / "packages/orvane/common/portrait.json"
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
CROP = (40, 30, 700, 960)
"""Head and beard within the 736 x 1096 source; the code-strewn shoulders below are dropped."""
LIP_Y = 700
"""The line between the lips, in source pixels."""
MOUTH_X = (285, 455)
"""The mouth's corners, in source pixels."""
CHIN_Y = 900
"""Where the jaw ends; the push fades to nothing by here."""
MAX_OPEN = 52
"""The widest opening, in source pixels (about two cells at 64 columns)."""
EYE_Y = (390, 460)
"""The band of the irises, in source pixels."""
WIDTHS = (40, 52, 64, 80, 96)
OPENINGS = (0.0, 0.08, 0.16, 0.28, 0.42, 0.58, 0.72, 0.86, 1.0)
"""Mouth closed through wide open, as fractions of `MAX_OPEN` (one frame per step)."""
CELL = (8, 16)
"""Glyph bitmap size (width, height): a terminal cell is about twice as tall as wide."""
GLYPHS = "".join(chr(code) for code in range(32, 127))
IRIS = (0.62, 0.95, 1.0)
"""The irises' colour: the source's bright blue, lifted towards white."""
STRETCH = (55, 99.7)
"""Brightness percentiles of the blurred source mapped to black and white: the dark background
and its scattered code drop away, and the face fills the range."""
GAMMA = 1.1
"""Above 1 deepens the shadows (eye sockets, under the nose) so the face reads."""
TONE_WEIGHT = 2.2
"""How much a glyph's ink density must match the cell's brightness, against how well its strokes
follow the cell's structure. Higher keeps tones; lower draws more edges."""
FLAT = 0.06
"""A patch whose brightness varies less than this has no structure: only its tone counts."""
IRIS_BLUE = 0.33
"""How blue a cell must be, at least, to be part of an iris."""


@dataclass(frozen=True)
class Glyphs:
    """Each printable character's ink, as a flat (CELL height x width) array in [0, 1]."""

    chars: str
    ink: np.ndarray


@dataclass(frozen=True)
class Grid:
    """One frame as the file stores it: rows of glyphs, and rows of hex colours."""

    chars: list[str]
    colors: list[str]


def glyph_ink() -> Glyphs:
    """Render every printable character, centred, into a cell-sized bitmap."""
    width, height = CELL
    font = ImageFont.truetype(str(FONT), size=height - 2)
    inks = []
    for char in GLYPHS:
        image = Image.new("L", (width, height), 0)
        draw = ImageDraw.Draw(image)
        left, top, right, bottom = draw.textbbox((0, 0), char, font=font)
        x = (width - (right - left)) / 2 - left
        y = (height - (bottom - top)) / 2 - top if char.strip() else 0
        draw.text((x, y), char, fill=255, font=font)
        inks.append(np.asarray(image, dtype=np.float64).ravel() / 255.0)
    return Glyphs(GLYPHS, np.stack(inks))


def open_mouth(image: Image.Image, amount: float) -> Image.Image:
    """Push the lower face down from the lip line by up to `amount` of `MAX_OPEN` pixels."""
    if amount == 0:
        return image
    pixels = np.asarray(image, dtype=np.float64)
    height, width, _ = pixels.shape
    xs = np.arange(width)
    centre, half = (MOUTH_X[0] + MOUTH_X[1]) / 2, (MOUTH_X[1] - MOUTH_X[0]) / 2
    # The push across the face: full at the centre, gone just past the corners (a lens).
    across = np.clip(1 - ((xs - centre) / (half * 1.08)) ** 2, 0, 1) ** 0.8
    push = amount * MAX_OPEN * across
    out = pixels.copy()
    for y in range(LIP_Y, height):
        fade = np.clip((CHIN_Y + MAX_OPEN - y) / (CHIN_Y + MAX_OPEN - LIP_Y), 0, 1) ** 0.5
        source_y = np.clip(np.round(y - push * fade).astype(int), 0, height - 1)
        out[y] = pixels[source_y, xs]
        gap = y < LIP_Y + push
        depth = np.clip((y - LIP_Y) / np.maximum(push, 1), 0, 1)
        dark = np.array([10, 8, 12]) + depth[:, None] * np.array([18, 6, 8])
        out[y, gap] = dark[gap]
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


def pick_glyphs(patches: np.ndarray, glyphs: Glyphs) -> np.ndarray:
    """Per cell, the glyph that best matches its tone (ink density) and its shape (correlation)."""
    density = glyphs.ink.mean(axis=1)
    target = patches.mean(axis=1) * density.max()
    tone = np.abs(density[None, :] - target[:, None]) / density.max()
    centred = patches - patches.mean(axis=1, keepdims=True)
    spread = np.linalg.norm(centred, axis=1, keepdims=True)
    shapes = glyphs.ink - glyphs.ink.mean(axis=1, keepdims=True)
    shape_norm = np.maximum(np.linalg.norm(shapes, axis=1), 1e-9)
    correlation = (centred / np.maximum(spread, 1e-9)) @ (shapes / shape_norm[:, None]).T
    structured = (patches.std(axis=1) > FLAT)[:, None]
    score = np.where(structured, correlation, 0.0) - TONE_WEIGHT * tone
    return score.argmax(axis=1)


def vivid(rgb: np.ndarray, lum: np.ndarray) -> np.ndarray:
    """Keep each cell's hue, raise its saturation, and set its value from its brightness."""
    peak = rgb.max(axis=2, keepdims=True)
    low = rgb.min(axis=2, keepdims=True)
    chroma = (rgb - low) / np.maximum(peak - low, 1e-6)
    sat = np.clip((peak - low) / np.maximum(peak, 1e-6) * 1.4, 0, 1)
    value = 0.42 + 0.58 * lum[..., None] ** 0.7
    return np.clip((1 - sat * (1 - chroma)) * value, 0, 1)


def eye_cells(rgb: np.ndarray, rows: int, image_height: int) -> np.ndarray:
    """Cells of the irises: in the eye band, bright, and much bluer than red or green."""
    band = np.zeros(rgb.shape[:2], dtype=bool)
    top = (EYE_Y[0] - CROP[1]) / image_height
    bottom = (EYE_Y[1] - CROP[1]) / image_height
    band[round(top * rows) : round(bottom * rows) + 1] = True
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    return band & (b > IRIS_BLUE) & (b > r * 1.8) & (b > g * 1.15)


def to_cells(image: Image.Image, cols: int, glyphs: Glyphs, stretch: tuple[float, float]) -> Grid:
    """Draw the (cropped) `image` as `cols` columns of coloured glyphs."""
    width, height = CELL
    cell_w = image.width / cols
    rows = round(image.height / (cell_w * height / width))
    # Shape: a light blur removes the source's own tiny code text but keeps cell-sized edges.
    shape = image.filter(ImageFilter.GaussianBlur(cell_w * 0.22)).convert("L")
    shape = shape.resize((cols * width, rows * height), Image.LANCZOS)
    lo, hi = stretch
    lum = np.clip((np.asarray(shape, dtype=np.float64) / 255.0 - lo) / (hi - lo), 0, 1) ** GAMMA
    cells = lum.reshape(rows, height, cols, width).transpose(0, 2, 1, 3)
    best = pick_glyphs(cells.reshape(rows * cols, -1), glyphs).reshape(rows, cols)
    small = image.filter(ImageFilter.GaussianBlur(cell_w * 0.3)).resize((cols, rows), Image.BOX)
    rgb = np.asarray(small, dtype=np.float64) / 255.0
    colors = vivid(rgb, cells.mean(axis=(2, 3)))
    eyes = eye_cells(rgb, rows, image.height)
    # The glow: a ring around each iris is tinted towards its cyan, the iris itself is dense.
    ring = np.zeros_like(eyes)
    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (0, -2), (0, 2)):
        ring |= np.roll(np.roll(eyes, dy, axis=0), dx, axis=1)
    ring &= ~eyes
    colors[ring] = 0.45 * colors[ring] + 0.55 * np.array(IRIS)
    colors[eyes] = IRIS
    chars = [[glyphs.chars[i] for i in row] for row in best]
    for y, x in zip(*np.nonzero(eyes), strict=True):
        chars[y][x] = "@"
    return Grid(["".join(row) for row in chars], [_hex_row(row) for row in colors])


def _hex_row(row: np.ndarray) -> str:
    return "".join(
        f"{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}" for r, g, b in row
    )


def size_entry(source: Image.Image, cols: int, glyphs: Glyphs) -> dict[str, Any]:
    """The face at `cols` columns: closed, then each opening as the rows that change."""
    blurred = source.filter(ImageFilter.GaussianBlur(3)).convert("L")
    gray = np.asarray(blurred, dtype=np.float64) / 255.0
    lo, hi = np.percentile(gray, STRETCH)
    frames = [
        to_cells(open_mouth(source, amount).crop(CROP), cols, glyphs, (lo, hi))
        for amount in OPENINGS
    ]
    closed = frames[0]
    lip_row = round((LIP_Y - CROP[1]) / (CROP[3] - CROP[1]) * len(closed.chars))
    mouth = []
    for frame in frames[1:]:
        first = next(
            y
            for y in range(len(closed.chars))
            if (frame.chars[y], frame.colors[y]) != (closed.chars[y], closed.colors[y])
        )
        mouth.append(
            {"from_row": first, "glyphs": frame.chars[first:], "colors": frame.colors[first:]}
        )
    return {
        "cols": cols,
        "rows": len(closed.chars),
        "lip_row": lip_row,
        "glyphs": closed.chars,
        "colors": closed.colors,
        "mouth": mouth,
    }


def preview(entry: dict[str, Any], path: Path) -> None:
    """Draw every mouth frame of one size side by side, as a terminal would, to a PNG."""
    font = ImageFont.truetype(str(FONT), 14)
    cell_w, cell_h = 8.4, 16.8
    cols, rows = entry["cols"], entry["rows"]
    frames = [(entry["glyphs"], entry["colors"])]
    for mouth in entry["mouth"]:
        start = mouth["from_row"]
        glyphs = entry["glyphs"][:start] + mouth["glyphs"]
        frames.append((glyphs, entry["colors"][:start] + mouth["colors"]))
    gap = 24
    canvas = Image.new(
        "RGB", (int(len(frames) * (cols * cell_w + gap)), int(rows * cell_h)), "black"
    )
    draw = ImageDraw.Draw(canvas)
    for index, (chars, colors) in enumerate(frames):
        left = index * (cols * cell_w + gap)
        for y, (line, hexes) in enumerate(zip(chars, colors, strict=True)):
            for x, char in enumerate(line):
                if char != " ":
                    rgb = tuple(int(hexes[6 * x + i : 6 * x + i + 2], 16) for i in (0, 2, 4))
                    draw.text((left + x * cell_w, y * cell_h), char, fill=rgb, font=font)
    canvas.save(path)


def main() -> None:
    """Write the portrait, and a preview if asked."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("source", type=Path)
    parser.add_argument("--preview", type=Path, help="Draw one size's mouth frames to this PNG")
    parser.add_argument("--preview-cols", type=int, default=64, choices=WIDTHS)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    source = Image.open(args.source).convert("RGB")
    glyphs = glyph_ink()
    sizes = [size_entry(source, cols, glyphs) for cols in WIDTHS]
    document = {
        "version": 2,
        "note": "Generated by scripts/make_portrait.py; regenerate it rather than editing by hand.",
        "cell_aspect": CELL[1] / CELL[0],
        "sizes": sizes,
    }
    args.out.write_text(json.dumps(document, separators=(",", ":")) + "\n", encoding="ascii")
    if args.preview:
        preview(next(s for s in sizes if s["cols"] == args.preview_cols), args.preview)
    shapes = ", ".join(f"{s['cols']}x{s['rows']}" for s in sizes)
    print(f"wrote {args.out} ({args.out.stat().st_size // 1024} KB): {shapes}")  # noqa: T201 - a command-line tool's result


if __name__ == "__main__":
    main()
