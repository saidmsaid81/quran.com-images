#!/usr/bin/env python3
"""
Fast Python + FreeType (Pillow) Quran page generator using quran.com-images
King Fahd Complex QCF fonts and glyph SQLite database.

Generates transparent indexed PNGs, optional zip archive, and exact ayah line
bounding boxes in SunnahAssistant's Lines.json schema.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
import sqlite3
import zipfile
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "quran_glyphs.sqlite"
FONTS_DIR = ROOT / "res" / "fonts"
HEADER_BOX_CODE = 64544  # 'header-box' ornament in QCF_BSML.TTF


def parse_pages(spec: str) -> list[int]:
    pages = []
    for part in spec.split(","):
        part = part.strip()
        if ".." in part:
            a, b = part.split("..", 1)
            pages.extend(range(int(a), int(b) + 1))
        elif "-" in part:
            a, b = part.split("-", 1)
            pages.extend(range(int(a), int(b) + 1))
        else:
            pages.append(int(part))
    return sorted(set(p for p in pages if 1 <= p <= 604))


class QuranRenderer:
    def __init__(self, db_path: Path, fonts_dir: Path):
        self.conn = sqlite3.connect(db_path)
        self.fonts_dir = fonts_dir
        self._font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}

    def get_font(self, font_file: str, size: int) -> ImageFont.FreeTypeFont:
        key = (font_file, size)
        if key not in self._font_cache:
            self._font_cache[key] = ImageFont.truetype(
                str(self.fonts_dir / font_file),
                size=size,
                layout_engine=ImageFont.Layout.BASIC,
            )
        return self._font_cache[key]

    def get_page_lines(self, page_number: int) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT gpl.glyph_page_line_id, gpl.line_number, gpl.line_type,
                   gpl.position, g.font_file, g.glyph_code,
                   ga.sura_number, ga.ayah_number
            FROM glyph_page_line gpl
            JOIN glyph g ON g.glyph_id = gpl.glyph_id
            LEFT JOIN glyph_ayah ga ON ga.glyph_id = gpl.glyph_id
            WHERE gpl.page_number = ?
            ORDER BY gpl.line_number ASC, gpl.position DESC
            """,
            (page_number,),
        ).fetchall()

        lines_map: dict[int, dict] = {}
        for gpl_id, ln, ltype, pos, ff, gc, sura, ayah in rows:
            if ln not in lines_map:
                lines_map[ln] = {
                    "line_number": ln,
                    "line_type": ltype,
                    "font_file": ff,
                    "glyphs": [],
                }
            lines_map[ln]["glyphs"].append(
                {
                    "gpl_id": gpl_id,
                    "position": pos,
                    "font_file": ff,
                    "code": gc,
                    "char": chr(gc),
                    "sura": sura,
                    "ayah": ayah,
                }
            )
        return [lines_map[k] for k in sorted(lines_map.keys())]

    def _measure_line_glyphs(
        self, line: dict, font_size: int
    ) -> tuple[float, list[tuple[dict, float, tuple[int, int, int, int]]]]:
        font = self.get_font(line["font_file"], font_size)
        items = []
        cursor_x = 0.0
        for g in line["glyphs"]:
            ch = g["char"]
            adv = font.getlength(ch)
            bb = font.getbbox(ch, anchor="ls")
            if bb is None:
                bb = (0, 0, int(adv), 0)
            items.append((g, cursor_x, bb))
            cursor_x += adv
        return cursor_x, items

    def render_page(
        self,
        page_number: int,
        width: int = 1300,
        height: int = 2500,
        target_fill: float = 0.925,
        max_fill: float = 0.94,
        v_margin_top_ratio: float = 0.012,
        v_margin_bottom_ratio: float = 0.012,
        y_stretch: float = 1.0,
        quantize_colors: int = 16,
    ) -> tuple[Image.Image, list[dict], tuple[int, int, int, int]]:
        lines = self.get_page_lines(page_number)
        is_opening_page = page_number in (1, 2)

        ref_size = 100
        max_ref_w = 0.0
        for line in lines:
            if line["line_type"] == "sura":
                continue
            font = self.get_font(line["font_file"], ref_size)
            text = "".join(g["char"] for g in line["glyphs"])
            bb = font.getbbox(text, anchor="ls")
            w = (bb[2] - bb[0]) if bb else 0.0
            if w > max_ref_w:
                max_ref_w = w

        if is_opening_page:
            font_size = int(width * target_fill / 12.2)
        else:
            font_size = int((width * target_fill) / 14.33)
            if max_ref_w > 0:
                max_allowed_fs = int((width * max_fill) / (max_ref_w / ref_size))
                if font_size > max_allowed_fs:
                    font_size = max_allowed_fs

        render_h = max(1, int(round(height / y_stretch)))
        img = Image.new("RGBA", (width, render_h), (255, 255, 255, 0))
        draw = ImageDraw.Draw(img)

        bsml_font_for_box = self.get_font("QCF_BSML.TTF", int(round(font_size * 1.8)))
        hb_bb = bsml_font_for_box.getbbox(chr(HEADER_BOX_CODE), anchor="ls")
        hb_w = (hb_bb[2] - hb_bb[0]) if hb_bb else int(width * 0.9)
        if hb_w > width * max_fill:
            scaled_hb_size = int(font_size * 1.8 * (width * max_fill) / hb_w)
            bsml_font_for_box = self.get_font("QCF_BSML.TTF", scaled_hb_size)
            hb_bb = bsml_font_for_box.getbbox(chr(HEADER_BOX_CODE), anchor="ls")
            hb_w = (hb_bb[2] - hb_bb[0]) if hb_bb else int(width * 0.9)

        num_lines = len(lines)
        v_top = int(render_h * v_margin_top_ratio)
        v_bottom = int(render_h * v_margin_bottom_ratio)
        usable_h = render_h - v_top - v_bottom

        if is_opening_page:
            slot_h = usable_h / 11.0
            block_h = slot_h * num_lines
            start_y = v_top + (usable_h - block_h) / 2.0
            slot_centers = [start_y + (i + 0.5) * slot_h for i in range(num_lines)]
        else:
            slot_h = usable_h / max(num_lines, 1)
            slot_centers = [v_top + (i + 0.5) * slot_h for i in range(num_lines)]

        ref_font = self.get_font("QCF_BSML.TTF", font_size)
        ref_ascent, ref_descent = ref_font.getmetrics()
        baseline_offset = (ref_ascent - ref_descent) * 0.36

        ayah_line_boxes: dict[tuple[int, int, int], list[int]] = {}

        for idx, line in enumerate(lines):
            cy = slot_centers[idx]
            ltype = line["line_type"]
            font = self.get_font(line["font_file"], font_size)

            if ltype == "sura":
                hb_x = (width - hb_w) / 2.0 - hb_bb[0]
                hb_baseline_y = cy - (hb_bb[1] + hb_bb[3]) / 2.0
                draw.text(
                    (hb_x, hb_baseline_y),
                    chr(HEADER_BOX_CODE),
                    font=bsml_font_for_box,
                    fill=(0, 0, 0, 255),
                    anchor="ls",
                )

                _, items = self._measure_line_glyphs(line, font_size)
                min_gx = min(cx + bb[0] for _, cx, bb in items)
                max_gx = max(cx + bb[2] for _, cx, bb in items)
                min_gy = min(bb[1] for _, _, bb in items)
                max_gy = max(bb[3] for _, _, bb in items)
                title_w = max_gx - min_gx
                x0 = (width - title_w) / 2.0 - min_gx
                y0 = cy - (min_gy + max_gy) / 2.0
                for g, gx, _ in items:
                    draw.text(
                        (x0 + gx, y0),
                        g["char"],
                        font=font,
                        fill=(0, 0, 0, 255),
                        anchor="ls",
                    )
            else:
                _, items = self._measure_line_glyphs(line, font_size)
                min_gx = min(cx + bb[0] for _, cx, bb in items)
                max_gx = max(cx + bb[2] for _, cx, bb in items)
                line_ink_w = max_gx - min_gx
                x0 = (width - line_ink_w) / 2.0 - min_gx

                if ltype == "bismillah":
                    min_gy = min(bb[1] for _, _, bb in items)
                    max_gy = max(bb[3] for _, _, bb in items)
                    baseline_y = cy - (min_gy + max_gy) / 2.0
                else:
                    baseline_y = cy + baseline_offset

                for g, gx, bb in items:
                    draw_x = x0 + gx
                    draw.text(
                        (draw_x, baseline_y),
                        g["char"],
                        font=font,
                        fill=(0, 0, 0, 255),
                        anchor="ls",
                    )
                    if ltype == "ayah" and g["sura"] is not None and g["ayah"] is not None:
                        gx1 = int(round(draw_x + bb[0]))
                        gy1 = int(round((baseline_y + bb[1]) * y_stretch))
                        gx2 = int(round(draw_x + bb[2]))
                        gy2 = int(round((baseline_y + bb[3]) * y_stretch))
                        key = (line["line_number"], g["sura"], g["ayah"])
                        if key not in ayah_line_boxes:
                            ayah_line_boxes[key] = [gx1, gy1, gx2, gy2]
                        else:
                            b = ayah_line_boxes[key]
                            b[0] = min(b[0], gx1)
                            b[1] = min(b[1], gy1)
                            b[2] = max(b[2], gx2)
                            b[3] = max(b[3], gy2)

        if abs(y_stretch - 1.0) > 1e-4:
            img = img.resize((width, height), Image.Resampling.LANCZOS)

        ink_bbox = img.getbbox() or (0, 0, width, height)

        if quantize_colors and quantize_colors > 0:
            alpha = img.getchannel("A")
            levels = quantize_colors - 1
            lut = [int(round(i * levels / 255.0)) for i in range(256)]
            idx_img = alpha.point(lut, mode="P")
            palette = []
            transparency = []
            for k in range(quantize_colors):
                a_val = int(round(k * 255.0 / levels))
                palette.extend([255, 255, 255] if a_val == 0 else [0, 0, 0])
                transparency.append(a_val)
            palette.extend([0, 0, 0] * (256 - quantize_colors))
            idx_img.putpalette(palette)
            idx_img.info["transparency"] = bytes(transparency)
            img = idx_img

        line_records = []
        for (ln, sura, ayah), (x1, y1, x2, y2) in sorted(ayah_line_boxes.items()):
            line_records.append(
                {
                    "pageNumber": page_number,
                    "lineNumber": ln,
                    "suraNumber": sura,
                    "ayahNumber": ayah,
                    "minX": max(0, x1),
                    "minY": max(0, y1),
                    "maxX": min(width, x2),
                    "maxY": min(height, y2),
                }
            )

        return img, line_records, ink_bbox


_WORKER_RENDERER: QuranRenderer | None = None


def _init_worker():
    global _WORKER_RENDERER
    _WORKER_RENDERER = QuranRenderer(DB_PATH, FONTS_DIR)


def _render_one(task: tuple) -> tuple[int, int, tuple[int, int, int, int], list[dict]]:
    p, out_dir_str, width, height, target_fill, max_fill, v_top, v_bot, y_stretch = task
    img, recs, ink_bbox = _WORKER_RENDERER.render_page(
        p,
        width=width,
        height=height,
        target_fill=target_fill,
        max_fill=max_fill,
        v_margin_top_ratio=v_top,
        v_margin_bottom_ratio=v_bot,
        y_stretch=y_stretch,
    )
    out_path = Path(out_dir_str) / f"{p}.png"
    save_kwargs = {"optimize": True, "compress_level": 9}
    if "transparency" in img.info:
        save_kwargs["transparency"] = img.info["transparency"]
    img.save(out_path, format="PNG", **save_kwargs)
    return p, out_path.stat().st_size, ink_bbox, recs


def main():
    parser = argparse.ArgumentParser(description="Generate Quran Mushaf PNG pages.")
    parser.add_argument("--pages", default="1..604", help="Pages e.g. '1..604' or '1,2,3'")
    parser.add_argument("--width", type=int, default=1300)
    parser.add_argument("--height", type=int, default=2500)
    parser.add_argument("--target-fill", type=float, default=0.925)
    parser.add_argument("--max-fill", type=float, default=0.94)
    parser.add_argument("--v-margin-top", type=float, default=0.012)
    parser.add_argument("--v-margin-bottom", type=float, default=0.012)
    parser.add_argument("--y-stretch", type=float, default=1.0)
    parser.add_argument("--output", default="output/quran_pages_tall")
    parser.add_argument("--lines-json", default=None, help="Output path for Lines.json")
    parser.add_argument("--ayahs-json", default=None, help="SunnahAssistant Ayahs.json to map (surah,ayah) -> ayahId")
    parser.add_argument("--zip", dest="zip_path", default=None, help="Optional output zip path")
    parser.add_argument("--zip-prefix", default="quran_pages_tall", help="Folder prefix inside zip")
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 4)
    args = parser.parse_args()

    out_dir = Path(args.output)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    pages = parse_pages(args.pages)
    tasks = [
        (p, str(out_dir), args.width, args.height, args.target_fill, args.max_fill, args.v_margin_top, args.v_margin_bottom, args.y_stretch)
        for p in pages
    ]

    results = []
    if len(pages) == 1 or args.workers <= 1:
        _init_worker()
        for t in tasks:
            results.append(_render_one(t))
    else:
        with ProcessPoolExecutor(max_workers=args.workers, initializer=_init_worker) as ex:
            for res in ex.map(_render_one, tasks, chunksize=8):
                results.append(res)

    results.sort(key=lambda r: r[0])

    total_bytes = sum(r[1] for r in results)
    min_l = min((r[2][0], r[0]) for r in results)
    min_r = min((args.width - r[2][2], r[0]) for r in results)
    min_t = min((r[2][1], r[0]) for r in results)
    min_b = min((args.height - r[2][3], r[0]) for r in results)

    print(f"Generated {len(results)} pages ({args.width}x{args.height}) -> {out_dir}")
    print(f"Total PNG size: {total_bytes / (1024 * 1024):.2f} MiB (avg {total_bytes / len(results) / 1024:.1f} KB/page)")
    print(f"Min margins -> L={min_l[0]}px (p{min_l[1]}), R={min_r[0]}px (p{min_r[1]}), T={min_t[0]}px (p{min_t[1]}), B={min_b[0]}px (p{min_b[1]})")

    if args.lines_json:
        ayah_map = None
        if args.ayahs_json:
            ayahs = json.loads(Path(args.ayahs_json).read_text(encoding="utf-8"))
            ayah_map = {(a["surahId"], a["number"]): a["id"] for a in ayahs}

        all_lines = []
        next_id = 1
        missing = 0
        for _, _, _, recs in results:
            for rec in recs:
                if ayah_map is not None:
                    ayah_id = ayah_map.get((rec["suraNumber"], rec["ayahNumber"]))
                    if ayah_id is None:
                        missing += 1
                        continue
                    all_lines.append(
                        {
                            "id": next_id,
                            "pageNumber": rec["pageNumber"],
                            "lineNumber": rec["lineNumber"],
                            "minX": rec["minX"],
                            "minY": rec["minY"],
                            "maxX": rec["maxX"],
                            "maxY": rec["maxY"],
                            "ayahId": ayah_id,
                        }
                    )
                    next_id += 1
                else:
                    all_lines.append(rec)

        lp = Path(args.lines_json)
        if not lp.is_absolute():
            lp = ROOT / lp
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps(all_lines, indent=2), encoding="utf-8")
        print(f"Wrote {len(all_lines)} line boxes to {lp} (missing ayah mappings: {missing})")

    if args.zip_path:
        zp = Path(args.zip_path)
        if not zp.is_absolute():
            zp = ROOT / zp
        zp.parent.mkdir(parents=True, exist_ok=True)
        prefix = args.zip_prefix.strip("/")
        with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_STORED) as zf:
            for p in pages:
                arcname = f"{prefix}/{p}.png" if prefix else f"{p}.png"
                zf.write(out_dir / f"{p}.png", arcname)
        print(f"Created {zp}: {zp.stat().st_size / (1024 * 1024):.2f} MiB")


if __name__ == "__main__":
    main()
