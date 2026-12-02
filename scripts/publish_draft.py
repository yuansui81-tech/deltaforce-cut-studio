"""Build a layered, editable Jianying project for the publication master."""
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import imageio_ffmpeg
import pyJianYingDraft as draft
from PIL import ImageColor
from windows_paths import valid_folder_name


def _usec(frame, fps):
    return round(frame * draft.SEC / fps)


def _span(start, end, fps):
    begin = _usec(start, fps)
    return draft.Timerange(begin, _usec(end, fps) - begin)


def _source_segment(shot, target, width, height, fps, materials):
    path = Path(shot["src"]).resolve(strict=True)
    if path not in materials:
        materials[path] = draft.VideoMaterial(str(path))
    material = materials[path]
    speed = float(shot.get("speed", 1.1))
    source_start = round(shot["in"] * draft.SEC)
    if not math.isfinite(speed) or speed <= 0 or source_start < 0:
        raise ValueError("分镜速度或素材入点无效")
    source_duration = round(target.duration * speed)
    if abs(source_start + source_duration - shot["out"] * draft.SEC) > draft.SEC * speed / fps + 2:
        raise ValueError(f"源文件与时间线的时长相差超过一帧：{path.name}")
    source_duration = min(source_duration, material.duration - source_start)
    if abs(source_duration - target.duration * speed) > draft.SEC * speed / fps or source_duration <= 0:
        raise ValueError(f"素材不足：{path}")
    fit_x, fit_y = width / material.width, height / material.height
    fill = max(fit_x, fit_y) / min(fit_x, fit_y)
    segment = draft.VideoSegment(
        material, target, source_timerange=draft.Timerange(source_start, source_duration),
        speed=speed, volume=0.0, clip_settings=draft.ClipSettings(scale_x=fill, scale_y=fill),
    )
    segment.target_timerange = target
    return segment


def _main_track(project, shots, width, height, fps, moves, materials):
    track = project.append_track(draft.TrackSpec(draft.TrackType.video, "游戏录像"))
    cursor = 0
    camera_keys = {move["shot_index"]: move["keys"] for move in moves}
    for index, shot in enumerate(shots):
        start, end = shot["start_frame"], shot["end_frame"]
        if start != cursor or end <= start:
            raise ValueError("游戏分镜时间线不连续")
        cursor = end
        target = _span(start, end, fps)
        segment = _source_segment(shot, target, width, height, fps, materials)
        fill = segment.clip_settings.scale_x
        for frame, scale in camera_keys.get(index, ()):
            when = _usec(start + frame, fps) - target.start
            segment.add_keyframe(draft.KeyframeProperty.uniform_scale, when, scale * fill)
        fade = shot.get("fade_out_frames", 0)
        if fade:
            if not 0 < fade <= end - start:
                raise ValueError("画面淡出超出分镜")
            segment.add_keyframe(draft.KeyframeProperty.alpha, _usec(end - fade, fps) - target.start, 1.0)
            segment.add_keyframe(draft.KeyframeProperty.alpha, target.duration, 0.0)
        project.add_segment(segment, track)


def _add_transitions(project, specs, width, height, fps, materials, names):
    if not specs:
        return
    track = project.append_track(draft.TrackSpec(draft.TrackType.video, "实拍转场"))
    previous_end = 0
    for spec in sorted(specs, key=lambda item: item["start"]):
        start, end = spec["start"], spec["end"]
        if not previous_end <= start < end or _usec(end, fps) > project.duration:
            raise ValueError(f"转场重叠或超出成片：{spec['name']}")
        target = _span(start, end, fps)
        segment = _source_segment(spec, target, width, height, fps, materials)
        keys = spec["keys"]
        if len(keys) < 2 or keys[0][0] != 0 or keys[-1][0] != end - start - 1:
            raise ValueError(f"转场缺少首末帧：{spec['name']}")
        segment.clip_settings.alpha = keys[0][1]
        previous_frame = -1
        for frame, alpha in keys:
            if not previous_frame < frame < end - start or not 0.0 <= alpha <= 1.0:
                raise ValueError(f"转场透明度关键帧无效：{spec['name']}")
            segment.add_keyframe(draft.KeyframeProperty.alpha, _usec(start + frame, fps) - target.start, alpha)
            previous_frame = frame
        names[segment.segment_id] = spec["name"]
        project.add_segment(segment, track)
        previous_end = end


def _animate(segment, spec, fps, raster_factor):
    keys = spec["keys"]
    if not keys:
        raise ValueError("图文片段缺少位置关键帧")
    times = []
    values = []
    for frame, alpha, x, y, scale in keys:
        if not 0 <= frame <= spec["end"] - spec["start"] or (times and frame <= times[-1]):
            raise ValueError(f"关键帧位置无效：{spec['name']}")
        if not all(map(math.isfinite, [alpha, x, y, scale])) or not 0 <= alpha <= 1 or scale <= 0:
            raise ValueError(f"关键帧属性无效：{spec['name']}")
        times.append(frame)
        values.append((alpha, 2 * x - 1, 1 - 2 * y, scale * raster_factor))

    alpha, x, y, scale = values[0]
    segment.clip_settings = draft.ClipSettings(alpha=alpha, transform_x=x, transform_y=y,
                                                scale_x=scale, scale_y=scale)
    props = draft.KeyframeProperty
    properties = (props.alpha, props.position_x, props.position_y, props.uniform_scale)
    for column, prop in enumerate(properties):
        if any(row[column] != values[0][column] for row in values[1:]):
            for frame, row in zip(times, values):
                when = _usec(spec["start"] + frame, fps) - segment.start
                segment.add_keyframe(prop, when, row[column])


def _add_visuals(project, specs, kind, asset, width, height, fps, names, fonts):
    # Reuse nonoverlapping lanes; every overlap must be above all earlier overlays.
    occupied = []
    tracks = []
    for spec in specs:
        start, end = spec["start"], spec["end"]
        if not 0 <= start < end or _usec(end, fps) > project.duration:
            raise ValueError(f"图文超出成片时长：{spec['name']}")
        span = _span(start, end, fps)
        if kind == draft.TrackType.video:
            material = asset(spec["file"], draft.VideoMaterial)
            factor = max(material.width / width, material.height / height)
            segment = draft.VideoSegment(material, span, volume=0)
        else:
            style = draft.TextStyle(size=spec["size"] * 100.0 / height, bold=spec["bold"], align=1,
                                    color=tuple(v / 255 for v in ImageColor.getrgb(spec["color"])))
            segment = draft.TextSegment(spec["text"], span, style=style)
            system_font = "msyhbd.ttc" if spec["bold"] else "msyh.ttc"
            font = Path(spec.get("font_file") or Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / system_font)
            fonts[segment.material_id] = str(font.resolve(strict=True))
            factor = 1.0
        _animate(segment, spec, fps, factor)
        names[segment.segment_id] = spec["name"]
        lane = max((i + 1 for a, b, i in occupied if a < end and start < b), default=0)
        if lane == len(tracks):
            label = "平面图层" if kind == draft.TrackType.video else "文字图层"
            tracks.append(project.append_track(draft.TrackSpec(kind, f"{label} {lane + 1}")))
        project.add_segment(segment, tracks[lane])
        occupied.append((start, end, lane))


def _add_audio(project, tracks, asset, fps):
    length = project.duration
    for spec in tracks:
        lanes = []
        for clip in sorted(spec["clips"], key=lambda c: c["start"]):
            start, end = clip["start"], clip["end"]
            target = _span(start, end, fps)
            if start < 0 or target.duration <= 0 or target.end > length:
                raise ValueError(f"音频片段超出成片时长：{spec['name']}")
            mat = asset(clip["file"], draft.AudioMaterial)
            offset = _usec(clip.get("offset", 0), fps)
            length_us = min(target.duration, mat.duration - offset)
            # MediaInfo can report WAV duration rounded to a millisecond.
            if offset < 0 or length_us <= 0 or target.duration - length_us > 1000:
                raise ValueError(f"音频源区间超出文件：{clip['file']}")
            segment = draft.AudioSegment(mat, target, source_timerange=draft.Timerange(offset, length_us),
                                         volume=clip.get("gain", 1.0), speed=1.0)
            segment.target_timerange = target
            lane = next((i for i, (available, _) in enumerate(lanes) if available <= start), len(lanes))
            if lane == len(lanes):
                label = spec["name"] if not lane else f"{spec['name']} {lane + 1}"
                lanes.append((0, project.append_track(draft.TrackSpec(draft.TrackType.audio, label))))
            track = lanes[lane][1]
            project.add_segment(segment, track)
            lanes[lane] = (end, track)


def build_publish_draft(parent, name, shots, width, height, fps, visuals, audio, assets, master,
                        final_root=None) -> Path:
    """Create a new draft under parent; embed media paths as they will be under final_root."""
    if not valid_folder_name(name):
        raise ValueError("无效的 Windows 草稿文件夹名称")
    parent = Path(parent).resolve(strict=True)
    final_root = Path(final_root).resolve() if final_root else parent
    staged, published = parent / name, final_root / name
    if staged.exists() or published.exists():
        raise FileExistsError(f"草稿已存在：{name}")
    if not shots or min(width, height, fps) <= 0:
        raise ValueError("缺少分镜或画布参数无效")
    assets = Path(assets).resolve(strict=True)
    master = Path(master).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix=".publish-", dir=parent) as work:
        project = draft.DraftFolder(work).create_draft(name, width, height, fps=fps, allow_replace=False)
        folder = Path(work) / name
        cached = {}

        def asset(file, material_type):
            src = (assets / file).resolve(strict=True)
            relative = Path("Resources") / src.relative_to(assets)
            if (src, material_type) not in cached:
                material = material_type(str(src))
                destination = folder / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.exists():
                    shutil.copy2(src, destination)
                material.path = str(published / relative)
                cached[src, material_type] = material
            return cached[src, material_type]

        materials, names, fonts = {}, {}, {}
        _main_track(project, shots, width, height, fps, visuals.get("camera", []), materials)
        _add_transitions(project, visuals.get("motion_transitions", []), width, height, fps, materials, names)
        _add_visuals(project, visuals["images"], draft.TrackType.video, asset, width, height, fps, names, fonts)
        _add_visuals(project, visuals["texts"], draft.TrackType.text, asset, width, height, fps, names, fonts)
        _add_audio(project, audio["tracks"], asset, fps)
        identifier = str(uuid.uuid4()).upper()
        project.content["id"] = identifier
        content = json.loads(project.dumps())
        content["render_index_track_mode_on"] = True
        for idx, track in enumerate(content["tracks"]):
            track["segments"].sort(key=lambda segment: segment["target_timerange"]["start"])
            if track["type"] == "video" and idx:
                track["flag"] = 2
            for segment in track["segments"]:
                segment["track_render_index"] = idx
                if segment["id"] in names:
                    segment["desc"] = names[segment["id"]]
        for item in content["materials"]["texts"]:
            font = fonts[item["id"]]
            rich = json.loads(item["content"])
            rich["styles"][0]["font"] = {"id": "", "path": font}
            item.update(font_path=font, font_size=rich["styles"][0]["size"], content=json.dumps(rich, ensure_ascii=False))
        Path(project.save_path).write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        cover = folder / "draft_cover.jpg"
        opening = min(round(0.75 * fps), shots[0]["end_frame"] - 1) / fps
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-nostdin", "-ss", str(opening),
                        "-i", str(master), "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "2", str(cover)],
                       check=True)
        if not cover.is_file():
            raise ValueError("无法提取发布版封面")
        meta_file = folder / "draft_meta_info.json"
        metadata = json.loads(meta_file.read_text(encoding="utf-8"))
        now = time.time_ns() // 1000
        metadata.update(draft_id=identifier, draft_name=name, draft_fold_path=str(published),
                        draft_root_path=str(final_root), draft_cover=cover.name, tm_duration=project.duration,
                        tm_draft_create=now, tm_draft_modified=now)
        meta_file.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        if published != staged and published.exists():
            raise FileExistsError(f"草稿已存在：{published}")
        folder.rename(staged)
    return staged

