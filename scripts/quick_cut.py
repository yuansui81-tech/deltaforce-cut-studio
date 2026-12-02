"""Build a publication plan from the scanner's accepted sequences or explicit source ranges."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys

from pymediainfo import MediaInfo


def clip_range(value):
    try:
        start, end = map(float, value.split(":"))
        if math.isfinite(end) and 0 <= start < end:
            return start, end
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("请填原片起止秒数，例如 --clip 2.5:8")


def scan_suggestions(source, directory):
    try:
        from winsdk.windows.media.ocr import OcrEngine
    except ImportError:
        raise RuntimeError("此环境缺少 Windows OCR。请使用已运行 setup.ps1 的 Python 3.10–3.12，"
                           "或用 --clip 起秒:止秒 指定录像区间。") from None
    if not any(lang.language_tag.lower().startswith("zh") for lang in OcrEngine.available_recognizer_languages):
        raise RuntimeError("请在 Windows 语言设置中安装中文 OCR，或用 --clip 起秒:止秒 指定录像区间。")
    scanner = Path(__file__).with_name("scan_new.py")
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", str(scanner), "quick", str(source)],
        env={**os.environ, "DELTA_CUT_WORKSPACE": str(directory)},
    )
    if result.returncode:
        raise RuntimeError("横幅扫描失败，详情见上方扫描输出。也可用 --clip 起秒:止秒 指定区间。")
    report = json.loads((directory / "proj/render_tmp/quick/kills.json").read_text(encoding="utf-8"))
    result = report[source.name]
    rows = []
    accepted = [event for event in result["ocr"] if event.get("verdict") == "收"]
    for span in result.get("suggest", []):
        row = {"src": str(source), "in": span["in"], "out": span["out"], "music_cue": "push"}
        first = next((event for event in accepted if span["in"] <= event["start"] < span["out"]), None)
        if first:
            row["hit_src_time"] = first["start"]
        if span["wipe"]:
            row["short_title"] = "灭队"
        rows.append(row)
    if not rows:
        raise ValueError("没有识别到可采用的本人交战横幅。请查看上面的候选时间，"
                         "用 --clip 起秒:止秒 手选后重试。")
    print(f"采用 {len(rows)} 段中文 OCR 建议区间。", flush=True)
    return rows


def make_quick_plan(video, clips, directory):
    source = video.resolve(strict=True)
    info = MediaInfo.parse(str(source))
    if not info.video_tracks:
        raise ValueError(f"素材缺少视频流：{source}")
    if clips:
        duration = float(info.video_tracks[0].duration or info.general_tracks[0].duration) / 1000
        for start, end in clips:
            if end > duration + 0.001:
                raise ValueError(f"区间 {start:g}:{end:g} 超出原片长度 {duration:g} 秒")
        rows = [{"src": str(source), "in": start, "out": end} for start, end in clips]
    else:
        rows = scan_suggestions(source, directory)
    plan = directory / "plan.json"
    plan.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return plan
