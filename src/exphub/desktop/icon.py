"""Pure-Python Windows .ico icon generator for ExpHub desktop shortcuts (zero Pillow dep)."""

from __future__ import annotations

import struct
from pathlib import Path


def _build_32x32_rgba_pixels() -> bytes:
    """Render a crisp 32x32 dark-slate badge with a cyan geometric 'E' glyph (bottom-up BGRA)."""
    width = 32
    height = 32
    bg = (42, 23, 15, 255)      # #0f172a in BGRA
    border = (85, 65, 51, 255)  # #334155 in BGRA
    cyan = (248, 189, 56, 255)  # #38bdf8 in BGRA
    mint = (153, 211, 52, 255)  # #34d399 accent dot in BGRA
    transparent = (0, 0, 0, 0)

    def _is_e_pixel(x: int, y: int) -> bool:
        # Clean bold 'E' inside x=[9..22], y=[7..24]
        if 9 <= x <= 12 and 7 <= y <= 24:
            return True
        if 9 <= x <= 22 and 7 <= y <= 10:
            return True
        if 9 <= x <= 20 and 14 <= y <= 17:
            return True
        if 9 <= x <= 22 and 21 <= y <= 24:
            return True
        return False

    rows: list[bytes] = []
    # BMP/ICO stores rows bottom-up (y = height-1 down to 0)
    for y in range(height - 1, -1, -1):
        row = bytearray()
        for x in range(width):
            # Rounded corners (radius ~4px)
            dx = max(4 - x, 0, x - (width - 5))
            dy = max(4 - y, 0, y - (height - 5))
            if dx * dx + dy * dy > 18:
                px = transparent
            elif dx * dx + dy * dy >= 11 or x in (0, width - 1) or y in (0, height - 1):
                px = border
            elif 22 <= x <= 25 and 14 <= y <= 17:
                px = mint
            elif _is_e_pixel(x, y):
                px = cyan
            else:
                px = bg
            row.extend(px)
        rows.append(bytes(row))
    return b"".join(rows)


def generate_exphub_ico(target_path: Path) -> Path:
    """Write a valid 32x32 32-bit Windows .ico file to `target_path`."""
    width = 32
    height = 32
    pixel_data = _build_32x32_rgba_pixels()
    # 1-bit AND mask: 32 rows * 4 bytes/row (padded to 32-bit boundary) = 128 bytes of zeros
    and_mask = b"\x00" * (height * 4)

    # BITMAPINFOHEADER (40 bytes); biHeight is doubled (height * 2) per ICO specification
    dib_header = struct.pack(
        "<IIIHHIIIIII",
        40,                  # biSize
        width,               # biWidth
        height * 2,          # biHeight (XOR + AND)
        1,                   # biPlanes
        32,                  # biBitCount (BGRA)
        0,                   # biCompression (BI_RGB)
        len(pixel_data) + len(and_mask),
        0,
        0,
        0,
        0,
    )
    image_bytes = dib_header + pixel_data + and_mask

    # ICONDIR (6 bytes) + 1 ICONDIRENTRY (16 bytes)
    ico_header = struct.pack("<HHH", 0, 1, 1)
    ico_entry = struct.pack(
        "<BBBBHHII",
        width,
        height,
        0,
        0,
        1,
        32,
        len(image_bytes),
        6 + 16,
    )

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(ico_header + ico_entry + image_bytes)
    return target_path
