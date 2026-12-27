"""Generates Windows .ico and all required Microsoft Store MSIX PNG assets from screenguard.draw_logo()."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from PIL import Image

MSIX_DIR = Path(__file__).resolve().parent
ROOT_DIR = MSIX_DIR.parent
SOURCE_DIR = ROOT_DIR / "source"
BUILD_DIR = SOURCE_DIR / "build"

sys.path.insert(0, str(SOURCE_DIR))
sys.path.insert(0, str(BUILD_DIR))

from make_icon import write_icon, write_version_info  # noqa: E402
from screenguard import draw_logo  # noqa: E402

MAX_STORE_ASSET_BYTES = 204_800  # Microsoft Store 200 KB hard limit per visual asset

SCALES = (100, 125, 150, 200, 400)
TARGET_SIZES = (16, 24, 32, 48, 256)

# (base_name, base_width, base_height, logo_fill_ratio)
SCALED_ASSETS = (
    ("StoreLogo", 50, 50, 0.86),
    ("Square44x44Logo", 44, 44, 0.88),
    ("SmallTile", 71, 71, 0.68),
    ("Square150x150Logo", 150, 150, 0.56),
    ("Wide310x150Logo", 310, 150, 0.66),
    ("LargeTile", 310, 310, 0.50),
)


def render_canvas(width: int, height: int, fill_ratio: float) -> Image.Image:
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    logo_size = max(1, int(round(min(width, height) * fill_ratio)))
    logo = draw_logo(logo_size)
    x = (width - logo_size) // 2
    y = (height - logo_size) // 2
    canvas.paste(logo, (x, y), logo)
    return canvas


def save_store_png(img: Image.Image, path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG", optimize=True, compress_level=9)
    size = path.stat().st_size
    if size > MAX_STORE_ASSET_BYTES:
        # Quantize to 256-color RGBA palette if a very large 400% asset exceeds 200 KB
        quantized = img.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
        quantized.save(path, format="PNG", optimize=True, compress_level=9)
        size = path.stat().st_size
    if size > MAX_STORE_ASSET_BYTES:
        raise ValueError(f"{path.name} is {size} bytes (exceeds Store limit of {MAX_STORE_ASSET_BYTES} bytes)")
    return size


def generate_all(assets_dir: Path | None = None) -> list[Path]:
    out_dir = assets_dir or (MSIX_DIR / "assets")
    out_dir.mkdir(parents=True, exist_ok=True)

    write_icon()
    write_version_info()

    written: list[Path] = []
    for base_name, bw, bh, ratio in SCALED_ASSETS:
        for scale in SCALES:
            w = int(round(bw * scale / 100))
            h = int(round(bh * scale / 100))
            dest = out_dir / f"{base_name}.scale-{scale}.png"
            save_store_png(render_canvas(w, h, ratio), dest)
            written.append(dest)

    for size in TARGET_SIZES:
        img = render_canvas(size, size, 0.92)
        for suffix in ("", "_altform-unplated", "_altform-lightunplated"):
            dest = out_dir / f"Square44x44Logo.targetsize-{size}{suffix}.png"
            save_store_png(img, dest)
            written.append(dest)

    return written


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Screen Guard icons and MSIX Store visual assets.")
    parser.add_argument("--out", type=Path, default=MSIX_DIR / "assets", help="Output directory for PNG assets.")
    args = parser.parse_args()
    files = generate_all(args.out)
    max_size = max(p.stat().st_size for p in files)
    print(f"Generated {len(files)} MSIX assets in {args.out} (largest: {max_size:,} bytes)")


if __name__ == "__main__":
    main()
