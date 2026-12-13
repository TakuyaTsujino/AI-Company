"""Deterministic renderer: script JSON -> vertical MP4 (no AI, no paid services).

One PNG card per scene (PIL, IPAGothic) -> ffmpeg concat with per-scene
durations, animated progress bar, silent AAC track, H.264/yuv420p, faststart.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = ["/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf",
                   "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
                   "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"]
PALETTES = [((14, 30, 58), (40, 86, 140)), ((24, 46, 38), (46, 110, 86)), ((52, 28, 54), (110, 58, 112))]
NO_LINE_START = set("、。，．・：；？！ー）」』】〕）%％")


class RenderError(Exception):
    pass


def font_path() -> str:
    for f in FONT_CANDIDATES:
        if Path(f).exists():
            return f
    raise RenderError("no Japanese font found")


def _phrases(text: str) -> list[str]:
    """Phrase-level segmentation (budoux, Apache-2.0) so lines don't break inside words;
    falls back to single characters when budoux is unavailable. ASCII/digit runs stay whole."""
    try:
        import budoux
        parts = budoux.load_default_japanese_parser().parse(text)
    except Exception:  # noqa: BLE001
        parts = list(text)
    out = []
    for p in parts:  # keep runs like 'PMID 35777076' or '3,460' unbroken
        out.extend(t for t in re.split(r"([A-Za-z0-9.,%=+\-]+(?: [A-Za-z0-9.,%=+\-]+)*)", p) if t)
    return out


def wrap(text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for seg in text.split("\n"):
        for ph in _phrases(seg):
            if font.getlength(cur + ph) <= max_w:
                cur += ph
                continue
            if cur and ph[0] in NO_LINE_START and font.getlength(cur + ph[0]) <= max_w + font.size:
                cur += ph[0]; ph = ph[1:]           # kinsoku: punctuation stays on the line
            if cur:
                lines.append(cur); cur = ""
            while ph and font.getlength(ph) > max_w:  # phrase longer than a line: hard split
                k = len(ph)
                while k > 1 and font.getlength(ph[:k]) > max_w:
                    k -= 1
                lines.append(ph[:k]); ph = ph[k:]
            cur = ph
        if cur:
            lines.append(cur); cur = ""
    return lines


def _gradient(w, h, top, bottom) -> Image.Image:
    img = Image.new("RGB", (w, h), top)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3)))
    return img


def card(w, h, palette, header: str, title: str, body: str, footer: str, body_size=70) -> Image.Image:
    fp = font_path()
    img = _gradient(w, h, *palette)
    d = ImageDraw.Draw(img)
    f_head, f_title = ImageFont.truetype(fp, 34), ImageFont.truetype(fp, 52)
    f_body, f_foot = ImageFont.truetype(fp, body_size), ImageFont.truetype(fp, 30)
    margin = 80
    d.text((margin, 120), header, font=f_head, fill=(200, 215, 235))
    y = 180
    for line in wrap(title, f_title, w - 2 * margin)[:3]:
        d.text((margin, y), line, font=f_title, fill=(255, 255, 255)); y += 66
    d.line([(margin, y + 20), (w - margin, y + 20)], fill=(255, 255, 255), width=3)
    lines = wrap(body, f_body, w - 2 * margin)
    lh = int(body_size * 1.45)
    by = max(y + 80, (h - lh * len(lines)) // 2)
    if by + lh * len(lines) > h - 300:
        raise RenderError(f"text does not fit: {body[:30]}")
    for line in lines:
        lw = f_body.getlength(line)
        d.text(((w - lw) / 2, by), line, font=f_body, fill=(255, 255, 255)); by += lh
    fy = h - 260
    for line in wrap(footer, f_foot, w - 2 * margin)[:4]:
        d.text((margin, fy), line, font=f_foot, fill=(210, 220, 235)); fy += 42
    return img


def cite_label(src: dict | None) -> str:
    if not src:
        return ""
    first = (src.get("authors") or "").split(",")[0].strip()
    return f"出典: {first} et al. {src.get('journal','')} {src.get('year','')} / PMID {src['pmid']}"


def render(script: dict, sources: list[dict], spec: dict, out_path: Path, work_dir: Path, palette_idx: int = 0) -> dict:
    if not shutil.which("ffmpeg"):
        raise RenderError("ffmpeg not installed")
    fmt = spec["format"]
    w, h = fmt["width"], fmt["height"]
    by = {str(s["pmid"]): s for s in sources}
    work_dir.mkdir(parents=True, exist_ok=True)
    pal = PALETTES[palette_idx % len(PALETTES)]
    entries, total = [], 0.0
    header = "論文で読む科学 | 一般向け解説"
    main_src = by.get(str((script.get("pmids") or [None])[0]))
    for i, sc in enumerate(script["scenes"]):
        # every scene shows its source (one-paper videos: the paper itself)
        src = by.get(str(sc.get("pmid"))) or main_src
        img = card(w, h, pal, header, script["title"], sc["text"], cite_label(src))
        p = work_dir / f"scene_{i:02d}.png"
        img.save(p)
        entries.append((p, float(sc["seconds"])))
        total += float(sc["seconds"])
    end_secs = 4.0
    refs = " / ".join(cite_label(by[str(p)]).replace("出典: ", "") for p in script.get("pmids", []) if str(p) in by)
    img = card(w, h, pal, header, "出典と注意", script["caveat"], "出典: " + refs, body_size=50)
    p = work_dir / "scene_end.png"
    img.save(p)
    entries.append((p, end_secs))
    total += end_secs
    lst = work_dir / "concat.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\nduration {d}\n" for p, d in entries) + f"file '{entries[-1][0].resolve()}'\n")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp.mp4")
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
           "-vf", f"fps={fmt['fps']},format=yuv420p,drawbox=x=0:y=ih-18:w='iw*t/{total}':h=18:color=white@0.85:t=fill",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-c:a", "aac", "-b:a", "48k",
           "-t", f"{total}", "-movflags", "+faststart", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RenderError(r.stderr[-800:])
    tmp.replace(out_path)
    return {"path": str(out_path), "planned_seconds": total, "scene_images": [str(p) for p, _ in entries]}


def probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate:format=duration,size",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")
