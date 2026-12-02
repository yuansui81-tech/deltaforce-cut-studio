"""扫描素材：OCR 找击杀横幅 + 观战状态 + 音频能量，输出剪辑建议和待复核区间。

用法：
    python scan_new.py <tag> <视频1> [视频2 ...] [选项]

选项：
    --jobs N       并行进程数（默认 min(4, cpu//4)）
    --chunk SEC    长文件按 SEC 秒切片并行（默认 600；文件短于 2×SEC 时不分片）
    --fps F        采样率（默认 12；实测 6fps 会整段漏，10–15 才稳）
    --engine E     fps（默认）| keyframe（跳帧，快但会漏，仅供粗筛）
    --bands SPEC   覆盖扫描区：name:x:y:w:h,...（默认整帧）
    --force        忽略缓存

设计要点：
1) **默认整帧 OCR**。实测同一帧：整帧能读出「击倒 我上海人别开车」，裁成横带就读成「击倒上人别」。
   窄带只用于提速，会牺牲精度。
2) **观战只标记、不硬删**。底栏出现「等待救援/请求救援/退出观战」时，屏幕上的击倒击败是队友打的；
   报告里标 `verdict=观战(非本人)`，默认不进建议区间，但位置和原文都留着，用户可以捞回来。
3) **协助击败要有归属**。若「协助击败 X」之前 8 秒内出现过「击倒 X」，说明是他自己击倒、队友补刀，
   仍然算他的战果。没有同目标击倒证据时标为待复核，避免把 OCR 漏掉的击倒当成纯助攻。
4) **长文件分片并行**。72 分钟的单文件没法靠"一文件一进程"提速，按时间切片并行，边界留 8 秒重叠后去重。

依赖：numpy、imageio-ffmpeg、winsdk（Windows.Media.Ocr，**仅 Windows**）
"""
import asyncio
import json
import multiprocessing as mp
import os
import re
import subprocess
import sys
from pathlib import Path
from windows_paths import valid_folder_name

WS = os.environ.get("DELTA_CUT_WORKSPACE") or os.getcwd()
for _p in (os.path.join(WS, "bin", "py"),):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

import imageio_ffmpeg  # noqa: E402
import numpy as np  # noqa: E402
from winsdk.windows.graphics.imaging import BitmapDecoder  # noqa: E402
from winsdk.windows.media.ocr import OcrEngine  # noqa: E402
from winsdk.windows.storage import FileAccessMode, StorageFile  # noqa: E402

FF = imageio_ffmpeg.get_ffmpeg_exe()
SCAN_FPS = 12
UPSCALE = 1  # 运行时按源高度设：<720p 自动放大 2 倍再 OCR（540p 原分辨率 0 召回）
CHUNK_SEC = 600.0
CHUNK_OVERLAP = 8.0
KEYWORDS = ["灭队", "击败", "击倒", "淘汰", "击杀", "干掉", "处决", "重创"]
SPECTATE_KW = ["等待救援", "请求救援", "退出观战", "观战中"]
BANDS = [("full", 0.0, 0.0, 1.0, 1.0)]

CLUSTER_GAP = 1.0
SEQUENCE_GAP = 6.0
ASSIST_LOOKBACK = 8.0
LEAD = 2.0
HOLD = 1.0
HOLD_WIPE = 2.5
REVIEW_LOOKAROUND = 8.0
REVIEW_REASONS = {
    "unmatched_assist": "助攻归属待确认（回找本人击倒）",
    "knock_followup": "只读到击倒（核对后续击败或灭队）",
    "audio_without_ocr": "音频高能未被 OCR 剪辑建议覆盖",
}


def probe_duration(src):
    p = subprocess.run([FF, "-hide_banner", "-i", src], capture_output=True)
    for line in p.stderr.decode("utf-8", "replace").splitlines():
        s = line.strip()
        if s.startswith("Duration:"):
            t = s.split("Duration:")[1].split(",")[0].strip()
            h, m, sec = t.split(":")
            return int(h) * 3600 + int(m) * 60 + float(sec)
    return 0.0


def probe_height(src):
    """源视频高度。540p 直播回放用 Windows OCR 读不出横幅，必须先放大。"""
    p = subprocess.run([FF, "-hide_banner", "-i", src], capture_output=True)
    for line in p.stderr.decode("utf-8", "replace").splitlines():
        if "Video:" in line:
            m = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if m:
                return int(m.group(2))
    return 0


def upscale_factor(src):
    """高度 < 720 时返回 2（放大两倍），否则 1。实测 960x540 原始分辨率 OCR 0 召回。"""
    h = probe_height(src)
    return 2 if 0 < h < 720 else 1


async def ocr_text(path, engine):
    path = os.path.abspath(os.path.normpath(path))
    f = await StorageFile.get_file_from_path_async(path)
    stream = await f.open_async(FileAccessMode.READ)
    decoder = await BitmapDecoder.create_async(stream)
    bmp = await decoder.get_software_bitmap_async()
    result = await engine.recognize_async(bmp)
    return result.text or ""


def extract_band(src, d, band, fps, start, dur, engine):
    name, x, y, w, h = band
    if not Path(d).resolve().is_relative_to((Path(WS) / "proj/render_tmp").resolve()):
        raise ValueError("扫描缓存目录超出工作区")
    os.makedirs(d, exist_ok=True)
    for f in os.listdir(d):
        if re.fullmatch(r"f_\d+\.jpg", f):
            os.remove(os.path.join(d, f))
    pattern = os.path.join(d, "f_%05d.jpg")
    crop = f"crop=iw*{w}:ih*{h}:iw*{x}:ih*{y}"
    pre = f"scale=iw*{UPSCALE}:ih*{UPSCALE}:flags=lanczos," if UPSCALE > 1 else ""
    cmd = [FF, "-hide_banner", "-y"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    if dur > 0:
        cmd += ["-t", f"{dur:.3f}"]
    if engine == "keyframe":
        cmd += ["-skip_frame", "nokey"]
    cmd += ["-i", src, "-vf", (f"{pre}{crop}" if engine == "keyframe" else f"fps={fps},{pre}{crop}")]
    if engine == "keyframe":
        cmd += ["-fps_mode", "vfr"]
    cmd += ["-q:v", "2", pattern]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-2000:])
    step = 0.25 if engine == "keyframe" else 1.0 / fps
    names = sorted(f for f in os.listdir(d) if re.fullmatch(r"f_\d+\.jpg", f))
    return [(n, start + i * step) for i, n in enumerate(names)]


async def scan_chunk(src, root, band, fps, start, dur, engine):
    """扫一个时间片，返回 (横幅事件, 观战帧时间点, 帧数)。"""
    languages = [lang for lang in OcrEngine.available_recognizer_languages
                 if lang.language_tag.lower().startswith("zh")]
    zh = next((lang for lang in languages if "hans" in lang.language_tag.lower()
               or lang.language_tag.lower() == "zh-cn"), next(iter(languages), None))
    eng = OcrEngine.try_create_from_language(zh) if zh else OcrEngine.try_create_from_user_profile_languages()
    if eng is None:
        raise RuntimeError("Windows OCR 不可用（Windows.Media.Ocr 仅 Windows）")
    frames = extract_band(src, os.path.join(root, band[0]), band, fps, start, dur, engine)
    hits, spectate, failed = [], [], 0
    for i, (fn, t) in enumerate(frames):
        try:
            txt = await ocr_text(os.path.join(root, band[0], fn), eng)
        except Exception as e:
            failed += 1
            if failed == 1:
                print(f"  [警告] OCR 失败: {type(e).__name__}: {e}", flush=True)
            continue
        flat = re.sub(r"\s+", "", txt)
        if any(k in flat for k in SPECTATE_KW):
            spectate.append(round(t, 2))
        for kw in KEYWORDS:
            if kw in flat:
                hits.append({"t": round(t, 2), "kw": kw, "text": flat[:100], "band": band[0]})
                break
    if failed:
        print(f"  [警告] {failed}/{len(frames)} 帧 OCR 失败", flush=True)
    return hits, spectate, len(frames)


def merge_hits(hits):
    hits.sort(key=lambda h: h["t"])
    events = []
    for h in hits:
        if events and h["t"] - events[-1]["end"] <= CLUSTER_GAP:
            e = events[-1]
            e["end"] = h["t"]
            e["kws"].add(h["kw"])
            if h["text"] not in e["texts"] and len(e["texts"]) < 3:
                e["texts"].append(h["text"])
            e["bands"].add(h["band"])
        else:
            events.append({"start": h["t"], "end": h["t"], "kws": {h["kw"]},
                           "texts": [h["text"]], "bands": {h["band"]}})
    return [{"start": round(e["start"], 2), "end": round(e["end"], 2),
             "kws": sorted(e["kws"]), "text": " | ".join(e["texts"]),
             "bands": sorted(e["bands"])} for e in events]


def merge_spans(times, gap=3.0, pad=1.0):
    """把零散的观战帧时间点合成区间。"""
    if not times:
        return []
    times = sorted(times)
    spans, cur = [], [times[0], times[0]]
    for t in times[1:]:
        if t - cur[1] <= gap:
            cur[1] = t
        else:
            spans.append(cur); cur = [t, t]
    spans.append(cur)
    return [{"start": round(max(0.0, a - pad), 2), "end": round(b + pad, 2)} for a, b in spans]


def name_after(text, kw):
    """从『…协助击败XX名字…』里粗取名字片段（取关键词后 2–6 个字符）。"""
    i = text.find(kw)
    if i < 0:
        return None
    tail = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text[i + len(kw):])
    return tail[:6] or None


def same_player(a, b):
    if not a or not b:
        return False
    n = min(len(a), len(b), 4)
    return a[:n] == b[:n]


def annotate(events, spans):
    """给每个事件加 verdict / reason。"""
    for index, e in enumerate(events):
        e["spectated"] = any(s["start"] <= e["start"] <= s["end"] for s in spans)
        e["verdict"], e["reason"] = "收", ""

        if e["spectated"]:
            e["verdict"], e["reason"] = "排除", "观战（底栏出现等待救援/请求救援/退出观战，非本人击杀）"
            continue

        text = e["text"]
        if "击败干员" in text and any(title in text for title in ("撤离成功", "撤离失败")):
            e["verdict"], e["reason"] = "排除", "结算界面"
            continue

        kws = set(e["kws"])
        if "灭队" in kws:
            e["verdict"], e["reason"] = "收", "灭队收尾（+2.5s）"
            continue

        if any(k in e["text"] for k in ("哈夫克士兵", "哈夫克士", "关克士兵", "夫克士兵",
                                        "盾兵", "机枪兵", "狙击兵")):
            e["verdict"], e["reason"] = "排除", "AI 小兵"
            continue

        assist = next((word for word in ("协助击败", "助击败") if word in text), None)
        if assist:
            who = name_after(text, assist)
            prior = None
            for previous_index in range(index - 1, -1, -1):
                previous = events[previous_index]
                if e["start"] - previous["start"] > ASSIST_LOOKBACK:
                    break
                if previous["verdict"] != "收" or ("击倒" not in previous["kws"] and "击倒" not in previous["text"]):
                    continue
                previous_name = name_after(previous["text"], "击倒")
                if same_player(who, previous_name) or (who and previous_name and who[:2] == previous_name[:2]):
                    prior = previous
                    break
            if prior is not None:
                e["verdict"] = "收"
                e["reason"] = f"自己击倒（{prior['start']:.1f}s）+ 队友补刀"
            else:
                e["verdict"], e["reason"] = "待复核", "未识别到同目标击倒，回看助攻前的动作"
            continue

        if "击败" in e["text"] or "击杀" in e["text"]:
            e["verdict"], e["reason"] = "收", "本人击败"
        elif "击倒" in e["text"]:
            e["verdict"], e["reason"] = "收", "纯击倒（出点 +1s）"
        elif "淘汰" in e["text"]:
            e["verdict"], e["reason"] = "排除", "淘汰播报（非自己击杀）"
    return events


def finishes_knock(knock, followups):
    return any(
        knock["start"] <= event["start"] <= knock["end"] + SEQUENCE_GAP
        and {"击败", "击杀", "灭队"}.intersection(event["kws"])
        for event in followups
    )


def sequences(events, duration, spans=None):
    """把相邻事件（≤6s）并成连招，排除"排除"的事件；跨观战区间不并段。"""
    keep = [e for e in events if e["verdict"] == "收"]
    if not keep:
        return []
    spans = spans or []

    def separated_by_spectate(a_end, b_start):
        return any(s["start"] > a_end and s["end"] < b_start for s in spans)

    groups, cur = [], [keep[0]]
    for e in keep[1:]:
        if e["start"] - cur[-1]["end"] <= SEQUENCE_GAP and not separated_by_spectate(cur[-1]["end"], e["start"]):
            cur.append(e)
        else:
            groups.append(cur); cur = [e]
    groups.append(cur)

    out = []
    for g in groups:
        first, last = g[0], g[-1]
        wipe = any("灭队" in k for e in g for k in e["kws"])
        start = max(0.0, first["start"] - LEAD)
        continued = any("击倒" in event["kws"] and finishes_knock(event, g) for event in g)
        end = min(duration - 0.05, last["end"] + (HOLD_WIPE if wipe or continued else HOLD))
        if end <= start:
            continue
        out.append({"in": round(start, 2), "out": round(end, 2), "dur": round(end - start, 2),
                    "wipe": wipe, "steps": [f"{e['start']:.1f}s {''.join(e['kws'])}" for e in g],
                    "text": " → ".join(e["text"][:40] for e in g)})
    return out


def review_windows(events, audio, spans, suggestions, duration):
    pending = []
    confirmed = [event for event in events if event["verdict"] == "收"]
    covered = [(span["start"], span["end"]) for span in spans]
    covered.extend((clip["in"], clip["out"]) for clip in suggestions)

    def add(start, end, reason, peak=0):
        start, end = max(0.0, start), min(duration, end)
        if end > start:
            pending.append({"in": round(start, 2), "out": round(end, 2), "reasons": [reason], "peak": peak})

    for event in events:
        if event["verdict"] == "待复核":
            add(event["start"] - REVIEW_LOOKAROUND - LEAD, event["end"] + REVIEW_LOOKAROUND, "unmatched_assist")
        elif event["verdict"] == "收" and "击倒" in event["kws"] and not finishes_knock(event, confirmed):
            add(event["start"] - REVIEW_LOOKAROUND, event["end"] + REVIEW_LOOKAROUND, "knock_followup")

    for hot in audio:
        if not any(start <= hot["start"] and hot["end"] <= end for start, end in covered):
            add(hot["start"] - 3.0, hot["end"] + 4.0, "audio_without_ocr", hot["peak"])

    merged = []
    for window in sorted(pending, key=lambda item: item["in"]):
        if merged and window["in"] <= merged[-1]["out"]:
            previous = merged[-1]
            previous["out"] = max(previous["out"], window["out"])
            previous["peak"] = max(previous["peak"], window["peak"])
            previous["reasons"] = list(dict.fromkeys(previous["reasons"] + window["reasons"]))
        else:
            merged.append(window)

    def priority(window):
        reasons = window["reasons"]
        return ("unmatched_assist" not in reasons, "knock_followup" not in reasons, -window["peak"], window["in"])

    return sorted(merged, key=priority)


def finalize_report(data):
    for name, result in data.items():
        if not isinstance(result, dict) or "ocr" not in result:
            continue
        events = annotate(result["ocr"], result["spectate_spans"])
        result["suggest"] = sequences(events, result["dur"], result["spectate_spans"])
        result["review"] = review_windows(events, result["audio_hot"], result["spectate_spans"], result["suggest"], result["dur"])


def plan_chunks(dur, chunk, jobs):
    if dur <= chunk * 2 or jobs <= 1:
        return [(0.0, dur)]
    spans = []
    t = 0.0
    while t < dur - 0.5:
        end = min(dur, t + chunk)
        spans.append((round(t, 2), round(end - t, 2)))
        if end >= dur:
            break
        t = end - CHUNK_OVERLAP
    return spans


def process_one(task):
    idx, src, tag, fps, engine, bands, start, dur, total = task
    global UPSCALE
    UPSCALE = upscale_factor(src)
    tmp = os.path.join(WS, "proj", "render_tmp", tag)
    root = os.path.join(tmp, f"c{idx}_{int(start)}")
    hits, spectate, frames = [], [], 0
    for band in bands:
        h, s, n = asyncio.run(scan_chunk(src, root, band, fps, start, dur, engine))
        hits += h; spectate += s; frames += n
    return {"idx": idx, "src": src, "start": start, "dur": dur, "total": total,
            "frames": frames, "hits": hits, "spectate": spectate}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    argv = sys.argv[1:]
    jobs, engine, fps, chunk, force, bands = None, "fps", SCAN_FPS, CHUNK_SEC, False, BANDS
    if "--force" in argv:
        force = True; argv.remove("--force")
    for opt, cast in (("--jobs", int), ("--engine", str), ("--fps", float), ("--chunk", float)):
        if opt in argv:
            i = argv.index(opt)
            val = cast(argv[i + 1])
            del argv[i:i + 2]
            if opt == "--jobs": jobs = val
            elif opt == "--engine": engine = val
            elif opt == "--fps": fps = val
            else: chunk = val
    if "--bands" in argv:
        i = argv.index("--bands"); spec = argv[i + 1]; del argv[i:i + 2]
        bands = []
        for part in spec.split(","):
            name, x, y, w, h = part.split(":")
            bands.append((name, float(x), float(y), float(w), float(h)))
    if not argv:
        print(__doc__); return 2

    tag, srcs = argv[0], [a for a in argv[1:] if os.path.exists(a)]
    for label in [tag, *(band[0] for band in bands)]:
        if not valid_folder_name(label):
            print("任务名和扫描区域名须为有效的 Windows 文件夹名"); return 2
    if fps <= 0 or chunk <= CHUNK_OVERLAP or (jobs is not None and jobs < 1):
        print("请使用正帧率、正进程数和大于分片重叠长度的 --chunk"); return 2
    missing = [a for a in argv[1:] if not os.path.exists(a)]
    if not srcs:
        print("没有可读的输入文件"); return 2

    tmp = os.path.join(WS, "proj", "render_tmp", tag)
    os.makedirs(tmp, exist_ok=True)
    cache_path = os.path.join(tmp, "kills.json")
    sig = {s: [os.path.getsize(s), int(os.path.getmtime(s))] for s in srcs}
    # bands 是 tuple，写进 JSON 会变成 list；比较前统一成 list of list，否则缓存永远不命中
    bands_key = [list(b) for b in bands]
    key = {"_signature": sig, "_engine": engine, "_bands": bands_key, "_fps": fps, "_chunk": chunk,
           "_upscale": {s: upscale_factor(s) for s in srcs}}
    if not force and os.path.exists(cache_path):
        try:
            with open(cache_path, encoding="utf-8") as cached:
                old = json.load(cached)
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict) and all(old.get(k) == v for k, v in key.items()):
            print(f"命中缓存：{cache_path}（--force 可强制重扫）")
            finalize_report(old)
            if old.get("_report_schema") != 2:
                old["_report_schema"] = 2
                write_cache(cache_path, old)
            print_report(old, missing, tmp)
            return 0

    if jobs is None:
        jobs = max(1, min(4, (os.cpu_count() or 4) // 4))

    tasks, durs = [], {}
    for i, src in enumerate(srcs):
        dur = probe_duration(src)
        durs[src] = dur
        for start, d in plan_chunks(dur, chunk, jobs):
            tasks.append((i, src, tag, fps, engine, bands, start, d, dur))

    print(f"并行 {jobs} | 引擎 {engine} | {fps}fps | 分片 {len(tasks)} | 文件 {len(srcs)}", flush=True)
    results = []
    if jobs == 1 or len(tasks) == 1:
        for t in tasks:
            print(f"  扫 {os.path.basename(t[1])} @{t[6]:.0f}s+{t[7]:.0f}s", flush=True)
            results.append(process_one(t))
    else:
        with mp.get_context("spawn").Pool(processes=jobs) as pool:
            for r in pool.imap_unordered(process_one, tasks):
                print(f"  完成 {os.path.basename(r['src'])} @{r['start']:.0f}s：{len(r['hits'])} 命中", flush=True)
                results.append(r)

    data = dict(key)
    for i, src in enumerate(srcs):
        mine = [r for r in results if r["idx"] == i]
        hits, sp = [], []
        for r in mine:
            hits += r["hits"]; sp += r["spectate"]
        data[os.path.basename(src)] = {
            "dur": round(durs[src], 2),
            "frames": sum(r["frames"] for r in mine),
            "fps": fps, "chunks": len(mine),
            "ocr": merge_hits(hits),
            "spectate_spans": merge_spans(sp),
            "audio_hot": audio_hot(src, os.path.join(tmp, f"a{i}.wav")),
        }
    finalize_report(data)
    data["_report_schema"] = 2
    write_cache(cache_path, data)
    print_report(data, missing, tmp)
    return 0


def write_cache(path, data):
    staging = path + f".{os.getpid()}.tmp"
    with open(staging, "w", encoding="utf-8") as target:
        json.dump(data, target, ensure_ascii=False, indent=1)
    os.replace(staging, path)


def audio_hot(src, wav):
    SR, WIN = 16000, 0.5
    subprocess.run([FF, "-hide_banner", "-y", "-i", src, "-vn", "-ac", "1", "-ar", str(SR),
                    "-f", "wav", wav], capture_output=True)
    try:
        import wave
        with wave.open(wav, "rb") as w:
            raw = w.readframes(w.getnframes())
    except Exception:
        return []
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(SR * WIN); m = len(a) // n
    if m < 2:
        return []
    rms = np.sqrt((a[: m * n].reshape(m, n) ** 2).mean(axis=1))
    hi = float(np.percentile(rms, 98)) or 1.0
    score = np.clip(rms / hi * 100.0, 0, 100)
    t = np.arange(len(score)) * WIN
    hot = score > 60
    segs, cur = [], None
    for k, flag in enumerate(hot):
        if flag:
            cur = [t[k], t[k]] if cur is None else [cur[0], t[k]]
        elif cur is not None and t[k] - cur[1] > 1.5:
            segs.append(cur); cur = None
    if cur is not None:
        segs.append(cur)
    return [{"start": round(a0, 1), "end": round(b0, 1),
             "peak": round(float(score[(t >= a0) & (t <= b0)].max()), 0)}
            for a0, b0 in segs if b0 - a0 >= 1.0]


def print_report(data, missing, tmp):
    lines = []
    for name, v in data.items():
        if not isinstance(v, dict) or "ocr" not in v:
            continue
        lines.append(f"\n=== {name}  ({v['dur']:.1f}s, {v['fps']}fps, {v['chunks']} 片, {v['frames']} 帧) ===")
        lines.append(f"  横幅事件 {len(v['ocr'])} 个（含判定）：")
        for e in v["ocr"]:
            lines.append(f"    {e['start']:>8.2f}s  {'/'.join(e['kws']):<8} [{e['verdict']}] {e['reason']}")
            lines.append(f"              {e['text'][:70]}")
        if v.get("spectate_spans"):
            lines.append(f"  观战区间 {len(v['spectate_spans'])} 段（底栏救援/观战文案）：")
            for s in v["spectate_spans"]:
                lines.append(f"    {s['start']:>8.1f}s ~ {s['end']:>8.1f}s")
        lines.append(f"  音频高能段 {len(v['audio_hot'])} 个：")
        for h in v["audio_hot"]:
            lines.append(f"    {h['start']:>8.1f}s ~ {h['end']:>8.1f}s  峰值 {h['peak']:.0f}")
        lines.append(f"  建议剪辑区间 {len(v['suggest'])} 段（入点=首事件−{LEAD}s，出点=末事件+{HOLD}s／连杀或灭队+{HOLD_WIPE}s）：")
        for s in v["suggest"]:
            flag = " 【灭队收尾】" if s["wipe"] else ""
            lines.append(f"    {s['in']:>8.2f} → {s['out']:>8.2f}  ({s['dur']:.2f}s){flag}")
            lines.append(f"       {' · '.join(s['steps'])}")
        lines.append(f"  待人工复核 {len(v['review'])} 段（按优先级排列，未计入建议剪辑）：")
        for window in v["review"]:
            reasons = "；".join(REVIEW_REASONS[reason] for reason in window["reasons"])
            peak = f"，峰值 {window['peak']:.0f}" if window["peak"] else ""
            lines.append(f"    {window['in']:>8.2f} → {window['out']:>8.2f}  {reasons}{peak}")
    if missing:
        lines.append("\n缺失（跳过）: " + ", ".join(os.path.basename(m) for m in missing))
    text = "\n".join(lines)
    with open(os.path.join(tmp, "report.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(text, flush=True)


if __name__ == "__main__":
    sys.exit(main())
