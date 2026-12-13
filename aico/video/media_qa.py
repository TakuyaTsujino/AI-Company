"""Objective media checks on the rendered file (ffprobe / ffmpeg filters). No AI."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .render import probe


def check_media(path: Path, spec: dict, planned_seconds: float) -> dict:
    checks = []

    def add(name, ok, detail=""):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    if not path.exists():
        return {"pass": False, "checks": [{"check": "file_exists", "pass": False, "detail": str(path)}]}
    info = probe(path)
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = spec["format"]
    dur = float(info.get("format", {}).get("duration") or 0)
    size = int(info.get("format", {}).get("size") or 0)
    add("resolution", v.get("width") == fmt["width"] and v.get("height") == fmt["height"],
        f"{v.get('width')}x{v.get('height')}")
    add("codec", v.get("codec_name") == fmt["codec"] and v.get("pix_fmt") == fmt["pix_fmt"],
        f"{v.get('codec_name')}/{v.get('pix_fmt')}")
    add("fps", v.get("r_frame_rate") == f"{fmt['fps']}/1", v.get("r_frame_rate", ""))
    add("audio_stream_present", a is not None, "")
    add("duration_matches_plan", abs(dur - planned_seconds) <= 0.6, f"{dur:.2f}s vs {planned_seconds:.2f}s")
    add("duration_platform_range", spec["duration_seconds"]["min"] <= dur <= spec["duration_seconds"]["max"] + 5,
        f"{dur:.2f}s")
    add("file_size_reasonable", 50_000 < size < 50_000_000, f"{size} bytes")
    r = subprocess.run(["ffmpeg", "-v", "info", "-i", str(path), "-vf", "blackdetect=d=0.5:pix_th=0.05", "-an",
                        "-f", "null", "-"], capture_output=True, text=True, timeout=300)
    blacks = re.findall(r"black_start:\S+ black_end:\S+", r.stderr)
    add("no_black_segments", not blacks, f"{blacks[:3]}")
    return {"pass": all(c["pass"] for c in checks), "checks": checks, "duration": dur, "size": size}


def contact_sheet(path: Path, out_png: Path, times: list[float]) -> Path:
    """One frame per scene, tiled, for quick human review on a phone."""
    frames = []
    for i, t in enumerate(times):
        f = out_png.parent / f"_cs_{i}.png"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=270:480", str(f)], check=True, timeout=60)
        frames.append(f)
    from PIL import Image
    cols = min(5, len(frames))
    rows = (len(frames) + cols - 1) // cols
    sheet = Image.new("RGB", (270 * cols, 480 * rows), (0, 0, 0))
    for i, f in enumerate(frames):
        sheet.paste(Image.open(f), ((i % cols) * 270, (i // cols) * 480))
        f.unlink()
    sheet.save(out_png)
    return out_png
