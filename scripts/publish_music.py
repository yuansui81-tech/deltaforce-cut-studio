"""Select a score cue from reviewed shots and arrange its music stem in place."""
import math
import re

import numpy as np


# A cue describes the visible beat of a scene, independently of any named song.
_EVIDENCE = {
    "push": ("破点", "突入", "协同推进", "连杀", "双杀", "击败三连", "三连击败", "爆头二连", "摧毁步战车"),
    "suspense": ("静步", "听脚步", "潜行", "屏息", "埋伏", "藏身", "蹲伏"),
    "punchline": ("同步探头", "同步跳", "乌龙", "整活", "包袱", "开出大红", "摸出大红", "意外出货",
                  "我累铜泥丸", "布豪导弹来袭", "枪声对暗号"),
    "resolve": ("成功撤离", "撤离成功", "结伴撤离", "并肩撤离", "救回队友", "互相搀扶"),
}
_LEVEL = {"push": 0.94, "suspense": 0.32, "punchline": 0.72, "resolve": 0.77}

# Each group needs one matching word. Specific cues require an object and an
# observed action in the same clause; a map, operator or scoreboard alone is ambiguous.
_REFERENCES = (
    ("非洲之心揭晓", (("非洲之心",), ("开出", "摸出", "搜到", "揭晓", "亮出", "出示")), "resolve", "爱错", "王力宏"),
    ("海洋之泪揭晓", (("海洋之泪",), ("开出", "摸出", "搜到", "揭晓", "亮出", "出示")), "resolve", "坠落", "蔡健雅"),
    ("红狼夺舍", (("红狼",), ("夺舍",)), "push", "心之火", "彭佳慧、F.I.R."),
    ("威龙炸车", (("威龙",), ("炸车", "炸毁载具", "炸毁战车")), "push", "Bohemian", "Milord"),
    ("典狱长登场", (("典狱长", "格赫罗斯"), ("登场", "出场", "现身")), "suspense", "Witch Parade Assassin", "Ugress"),
    ("剥蒜的情谊", (("剥蒜",), ("兄弟", "情谊", "同步")), "punchline", "难得真兄弟", "何流、宋晓峰"),
    ("得吃", (("得吃",), ("出货", "开出", "摸出", "撤离成功", "成功撤离")), "punchline", "寂寞的人伤心的歌", "龙梅子、杨海彪"),
)


def resolve_music_cues(shots):
    """Write validated music_cue values back to the shot list; return the same list."""
    for index, shot in enumerate(shots, 1):
        explicit = shot.get("music_cue")
        description = "。".join(str(shot.get(key) or "") for key in ("short_title", "note"))
        excluded = ("没有", "没", "未", "疑似", "可能", "失败", "并非", "不是", "以为", "想象", "如果", "好像", "听说")
        clauses = [piece for piece in re.split(r"[。，；！？、,;!?\n]", description)
                   if not any(mark in piece for mark in excluded)]
        references = [row for row in _REFERENCES if any(
            all(any(word in clause for word in group) for group in row[1]) for clause in clauses)]
        shot.pop("music_reference", None)
        if len(references) == 1:
            scene, _, scene_cue, song, artist = references[0]
            shot["music_reference"] = {"scene": scene, "title": song, "artist": artist}
        if explicit is not None:
            cue = str(explicit).strip().lower()
            if cue != "neutral" and cue not in _EVIDENCE:
                raise ValueError(f"第 {index} 段 music_cue 无效：{explicit!r}；可用 neutral、push、suspense、punchline、resolve")
        elif len(references) == 1:
            cue = scene_cue
        else:
            matches = [label for label, words in _EVIDENCE.items()
                       if any(word in clause for clause in clauses for word in words)]
            cue = matches[0] if len(matches) == 1 and not references else "neutral"
        shot["music_cue"] = cue
    return shots


def _cue_runs(shots):
    """A continuous scene shares a single entrance, release and rhythmic phase."""
    runs = []
    for shot in shots:
        cue = shot["music_cue"]
        start, end = shot["start_frame"], shot["end_frame"]
        if runs and runs[-1][0] == cue and runs[-1][2] == start:
            previous, a, _, hits = runs[-1]
            runs[-1] = (previous, a, end, hits)
        else:
            hits = []
            runs.append((cue, start, end, hits))
        if cue == "punchline":
            hits.append(shot["hit_frame"])
    return runs


def _music_level(stereo, rate):
    """A short RMS envelope makes new instruments follow the existing score ducking."""
    hop = max(1, round(rate * 0.04))
    starts = np.arange(0, len(stereo), hop)
    counts = np.minimum(hop, len(stereo) - starts)
    rms = np.empty(len(starts))
    for block in range(0, len(starts), 128):
        positions = starts[block:block + 128]
        lengths = counts[block:block + 128]
        section = stereo[positions[0]:positions[-1] + lengths[-1]]
        squares = np.mean(np.square(section, dtype=np.float64), axis=1)
        rms[block:block + len(positions)] = np.sqrt(np.add.reduceat(squares, positions - positions[0]) / lengths)
    return starts + (counts - 1) * 0.5, rms


def shape_music(bed, shots, fps, rate, original):
    """Return an equally long float32 stereo bed. Only an original score gains instruments."""
    if not math.isfinite(fps) or fps <= 0 or rate <= 0:
        raise ValueError("音乐采样率和时间线帧率必须为正数")
    bed = np.asarray(bed, dtype=np.float32)
    if bed.ndim != 2 or bed.shape[1] != 2:
        raise ValueError("配乐需要双声道")
    resolve_music_cues(shots)
    duration = len(bed) / rate
    beat = duration / (4 * max(1, round(duration * 108 / 240)))
    block = max(1, round(rate))
    for cue, first, last, hits in _cue_runs(shots):
        if cue == "neutral":
            continue
        start, end = (max(0, min(len(bed), round(frame * rate / fps))) for frame in (first, last))
        if end <= start:
            continue
        if original:
            centers, levels = _music_level(bed[start:end], rate)
        for at in range(start, end, block):
            stop = min(at + block, end)
            indices = np.arange(at, stop)
            t = indices / rate
            edge = np.minimum(indices - start, end - 1 - indices) / (rate * 0.16)
            wet = np.sin(np.clip(edge, 0, 1) * math.pi / 2) ** 2
            gain = 1 + wet * (_LEVEL[cue] - 1)
            shell = np.zeros(len(t)) if original and cue == "punchline" else None
            if cue == "punchline":
                for hit in hits:
                    pivot = hit / fps
                    if pivot + 0.48 < t[0] or pivot - 0.33 > t[-1]:
                        continue
                    dt = t - pivot
                    pause = np.interp(dt, [-0.33, -0.18, 0.10, 0.32], [1, 0.07, 0.07, 1])
                    gain *= 1 - wet * (1 - pause)
                    if original:
                        # A short wooden answer arrives after the reveal and its voice line.
                        p = np.maximum(0, dt - 0.18)
                        resonators = np.sin(2*math.pi*587.33*p) + 0.33*np.sin(2*math.pi*947*p)
                        shell += resonators * (1 - np.exp(-p*110)) * np.exp(-p*17)
            target = bed[at:stop]
            target *= gain.astype(np.float32)[:, None]
            if not original:
                continue
            level = wet * np.interp(indices - start, centers, levels)
            if cue == "push":
                # Short electronic toms share the original score's global beat grid.
                phase = np.mod(t, beat * 0.5)
                drum = np.sin(2*math.pi*(63*phase + 1.3*(1-np.exp(-phase*32))))
                step = np.floor(t / (beat * 0.5)).astype(np.int64)
                hit = drum * (1-np.exp(-phase*250)) * np.exp(-phase*19)
                accent = np.where(step % 4 == 0, 0.80, 0.34)
                voice = hit * accent
            elif cue == "suspense":
                # Wide, sparse low string pedal leaves the footstep range open.
                voice = 0.25 * np.sin(2*math.pi*73.416*t) * (0.65+0.35*np.cos(2*math.pi*t/(8*beat)))
            elif cue == "resolve":
                # Open D/A voicing under the retreat. No borrowed theme or tune.
                swell = 0.72 - 0.28*np.cos(2*math.pi*t/(8*beat))
                voice = swell * (0.43*np.sin(2*math.pi*146.832*t) + 0.31*np.sin(2*math.pi*220*t))
            else:
                voice = 0.84 * shell
            target += (level * voice).astype(np.float32)[:, None]
    return bed
