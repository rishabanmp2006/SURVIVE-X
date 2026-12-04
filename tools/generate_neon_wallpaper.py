#!/usr/bin/env python3
"""Generate precomputed 320x240 Neon Horizon RGB565 wallpaper for MCU Flash and Python."""
import base64
import math
import zlib
from pathlib import Path
from PIL import Image

W, H = 320, 240


def lerp(a, b, t):
    return a + (b - a) * max(0.0, min(1.0, t))


def lerp_rgb(c1, c2, t):
    return (
        lerp(c1[0], c2[0], t),
        lerp(c1[1], c2[1], t),
        lerp(c1[2], c2[2], t),
    )


def ridge_height(x, anchors):
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        if x0 <= x <= x1:
            t = (x - x0) / max(1, x1 - x0)
            return y0 + (y1 - y0) * t
    return anchors[-1][1]


def build_wallpaper():
    # Exact Neon Horizon palette
    midnight = (16, 9, 31)       # #10091F
    indigo = (44, 16, 92)        # #2C105C
    purple = (112, 36, 184)      # #7024B8
    pink = (243, 138, 205)       # #F38ACD
    cyan = (48, 228, 255)        # #30E4FF
    soft_white = (245, 243, 255) # #F5F3FF
    sun_top = (243, 138, 205)    # #F38ACD
    sun_bot = (255, 166, 70)     # warm sunset core

    far_ridge = [(0, 146), (26, 122), (54, 134), (88, 106), (122, 130), (154, 114),
                 (182, 132), (218, 102), (252, 128), (286, 112), (319, 138)]
    mid_ridge = [(0, 162), (38, 132), (74, 152), (112, 124), (148, 156), (186, 134),
                 (224, 154), (264, 122), (300, 148), (319, 158)]
    near_ridge = [(0, 194), (48, 174), (96, 192), (144, 178), (192, 196),
                  (244, 174), (292, 190), (319, 184)]

    # Deterministic stars
    stars = set()
    seed = 1337
    for _ in range(44):
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        sx = seed % W
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        sy = 4 + (seed % 76)
        stars.add((sx, sy))

    sun_cx, sun_cy, sun_r = 160, 92, 34
    bayer = ((0, 2), (3, 1))

    rgb_bytes = bytearray(W * H * 3)
    rgb565_words = []

    for y in range(H):
        # Sky vertical gradient
        if y < 70:
            sky = lerp_rgb(midnight, indigo, y / 70.0)
        elif y < 126:
            sky = lerp_rgb(indigo, purple, (y - 70) / 56.0)
        else:
            sky = lerp_rgb(purple, pink, (y - 126) / 36.0)

        for x in range(W):
            col = sky
            # Subtle horizon radial glow behind sun
            dist = math.hypot(x - sun_cx, y - sun_cy)
            if dist < sun_r + 22:
                glow_t = max(0.0, 1.0 - max(0.0, dist - sun_r) / 22.0)
                col = lerp_rgb(col, pink, glow_t * 0.28)

            if (x, y) in stars and dist > sun_r + 8:
                col = soft_white if (x + y) % 3 else cyan

            # Sunset planet / sun with clean horizontal scanlines in lower third
            if dist <= sun_r:
                st = (y - (sun_cy - sun_r)) / (2.0 * sun_r)
                sun_col = lerp_rgb(sun_top, sun_bot, st)
                stripe = (y >= sun_cy + 4) and ((y - sun_cy) % 6 < (2 if y < sun_cy + 16 else 3))
                if not stripe:
                    col = sun_col

            # Layered mountains
            fy = ridge_height(x, far_ridge)
            my = ridge_height(x, mid_ridge)
            ny = ridge_height(x, near_ridge)

            if y >= fy:
                depth = min(1.0, (y - fy) / 36.0)
                col = lerp_rgb((82, 28, 138), (44, 15, 78), depth)
                if y - fy < 1.3:
                    col = lerp_rgb(col, pink, 0.55)
            if y >= my:
                depth = min(1.0, (y - my) / 42.0)
                col = lerp_rgb((48, 18, 86), (24, 11, 48), depth)
                if y - my < 1.3:
                    col = lerp_rgb(col, purple, 0.75)
            if y >= ny:
                depth = min(1.0, (y - ny) / 48.0)
                col = lerp_rgb((24, 12, 46), midnight, depth)
                if y - ny < 1.2:
                    col = lerp_rgb(col, (108, 48, 178), 0.55)

            # Bayer 2x2 dither for clean 16-bit RGB565 gradient
            d = (bayer[y & 1][x & 1] - 1.5) * 1.4
            r = max(0, min(255, int(round(col[0] + d))))
            g = max(0, min(255, int(round(col[1] + d * 0.6))))
            b = max(0, min(255, int(round(col[2] + d))))

            idx = (y * W + x) * 3
            rgb_bytes[idx] = r
            rgb_bytes[idx + 1] = g
            rgb_bytes[idx + 2] = b
            rgb565_words.append(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))

    return bytes(rgb_bytes), rgb565_words


def main():
    root = Path(__file__).resolve().parent.parent
    rgb_bytes, rgb565_words = build_wallpaper()

    # Save raw wallpaper preview PNG for verification
    preview_dir = root / "docs" / "screenshots" / "stage6-6-4"
    preview_dir.mkdir(parents=True, exist_ok=True)
    img = Image.frombytes("RGB", (W, H), rgb_bytes)
    img.save(preview_dir / "00_wallpaper_raw.png")

    # Write Python precomputed cached asset (neon_wallpaper.py)
    comp_rgb = base64.b85encode(zlib.compress(rgb_bytes, level=9)).decode("ascii")
    py_lines = [
        '"""Precomputed 320x240 Neon Horizon scenic wallpaper asset (cached in memory)."""',
        "import base64",
        "import zlib",
        "",
        "WIDTH = 320",
        "HEIGHT = 240",
        f"_COMPRESSED_RGB = {comp_rgb!r}",
        "_RGB_CACHE = None",
        "_ROW_BYTES_CACHE = None",
        "",
        "",
        "def get_rgb_bytes() -> bytes:",
        "    global _RGB_CACHE",
        "    if _RGB_CACHE is None:",
        "        _RGB_CACHE = zlib.decompress(base64.b85decode(_COMPRESSED_RGB))",
        "    return _RGB_CACHE",
        "",
        "",
        "def get_row_slices() -> list[bytes]:",
        "    global _ROW_BYTES_CACHE",
        "    if _ROW_BYTES_CACHE is None:",
        "        raw = get_rgb_bytes()",
        "        stride = WIDTH * 3",
        "        _ROW_BYTES_CACHE = [raw[y * stride:(y + 1) * stride] for y in range(HEIGHT)]",
        "    return _ROW_BYTES_CACHE",
        "",
    ]
    (root / "neon_wallpaper.py").write_text("\n".join(py_lines))

    # Write MCU Flash RGB565 PROGMEM header (unoq_sketch/neon_wallpaper.h)
    h_lines = [
        "#pragma once",
        "#include <stdint.h>",
        "",
        "// Precomputed 320x240 Neon Horizon RGB565 wallpaper stored in MCU Flash (153,600 B).",
        "static const uint16_t neonWallpaper[320 * 240] = {",
    ]
    for i in range(0, len(rgb565_words), 16):
        chunk = ",".join(f"0x{w:04X}" for w in rgb565_words[i:i + 16])
        h_lines.append(f"  {chunk},")
    h_lines.append("};")
    (root / "unoq_sketch" / "neon_wallpaper.h").write_text("\n".join(h_lines) + "\n")

    print(f"Generated neon_wallpaper.py ({len(comp_rgb)} b85 chars) and unoq_sketch/neon_wallpaper.h ({len(rgb565_words)*2} bytes RGB565)")


if __name__ == "__main__":
    main()
