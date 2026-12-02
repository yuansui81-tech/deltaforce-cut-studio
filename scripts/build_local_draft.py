"""根据剪辑分镜新建剪映草稿，时间单位为秒。"""
import argparse
import json
import math
import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import imageio_ffmpeg
import pyJianYingDraft as draft
from pymediainfo import MediaInfo
from windows_paths import valid_folder_name


def default_draft_root(fallback=None):
    if os.environ.get("JIANYING_DRAFTS"):
        return Path(os.environ["JIANYING_DRAFTS"])
    user_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "JianyingPro/User Data"
    try:
        lines = (user_data / "Config/globalSetting").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        lines = []
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "currentCustomDraftPath" and value.strip():
            configured = Path(value.strip().strip('"').replace("\\\\", "\\"))
            if configured.is_dir():
                return configured
    standard = user_data / "Projects/com.lveditor.draft"
    if standard.is_dir():
        return standard
    if fallback is not None:
        return fallback
    raise FileNotFoundError("未找到剪映草稿目录，请用 --drafts 指定目录")


def master_info(path):
    info = MediaInfo.parse(str(path))
    if not info.video_tracks or not info.audio_tracks:
        raise ValueError("成片需要同时包含视频和音轨")
    video, audio = info.video_tracks[0], info.audio_tracks[0]
    fps = float(video.frame_rate)
    frames = int(video.frame_count)
    if not math.isfinite(fps) or fps <= 0 or frames <= 0 or int(audio.channel_s) != 2:
        raise ValueError("成片需要有效帧数、帧率和立体声音轨")
    return int(fps) if fps.is_integer() else fps, frames


def aligned_span(shot, source_span, speed, frame_cursor, fps, total_frames, last):
    first = round(float(shot.get("timeline_in", frame_cursor / fps)) * fps)
    out_duration = float(shot.get("out_dur", source_span.duration / draft.SEC / speed))
    end = first + round(out_duration * fps)
    if first != frame_cursor or end <= first:
        raise ValueError("成片分镜的时间线必须连续，每段至少一帧")
    if last and abs(total_frames - end) <= 1:
        end = total_frames
    if end > total_frames or (last and end != total_frames) or end <= first:
        raise ValueError("成片实际帧数与分镜累计帧数不符")
    start_us, end_us = (round(n * draft.SEC / fps) for n in (first, end))
    target = draft.Timerange(start_us, end_us - start_us)
    source_duration = round(target.duration * speed)
    if abs(source_duration - source_span.duration) > math.ceil(draft.SEC * speed / fps):
        raise ValueError("源片区间与成片剪点相差超过一帧")
    return draft.Timerange(source_span.start, source_duration), target, end


def add_master_audio(project, master, folder, destination, segments):
    relative = Path("Resources") / "master_mix.wav"
    wav = folder / relative
    wav.parent.mkdir(exist_ok=True)
    duration = segments[-1].end / draft.SEC
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-nostdin", "-i", str(master),
                    "-map", "0:a:0", "-vn", "-t", f"{duration:.6f}",
                    "-c:a", "pcm_f32le", str(wav)], check=True)
    audio = draft.AudioMaterial(str(wav), material_name="成片混音")
    # 从暂存目录读取元数据，保存草稿时引用资源的最终位置。
    audio.path = str(destination / relative)
    track = project.append_track(draft.TrackSpec(draft.TrackType.audio, "成片混音"))
    for video in segments:
        target = video.target_timerange
        project.add_segment(draft.AudioSegment(audio, target, source_timerange=target, speed=1.0), track)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="渲染模板生成的 *_plan.json")
    parser.add_argument("--name", required=True, help="新草稿名")
    parser.add_argument("--source", action="append", default=[], metavar="键=文件", help="每个源素材单独指定一次")
    parser.add_argument("--drafts", type=Path, help="草稿目录，默认读取剪映设置")
    parser.add_argument("--master", type=Path, help="用导出成片校准剪点并提取立体声混音")
    parser.add_argument("--fade-out", type=float, default=0, metavar="秒", help="末段画面的淡出时长")
    args = parser.parse_args()
    root = (args.drafts or default_draft_root()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    name = args.name
    if not valid_folder_name(name):
        parser.error("请使用有效的单个 Windows 文件夹名称")
    destination = root / name
    if destination.exists():
        parser.error(f"草稿已存在：{destination}")
    if not math.isfinite(args.fade_out) or args.fade_out < 0:
        parser.error("淡出时长需要是有限的非负数")
    sources = {}
    for item in args.source:
        key, separator, path = item.partition("=")
        if not separator or not key or not path or key in sources:
            parser.error(f"素材参数应为唯一的 键=文件：{item}")
        sources[key] = Path(path).resolve(strict=True)
    plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    if not isinstance(plan, list) or not plan:
        parser.error("分镜文件需要包含至少一个片段")
    master = args.master.resolve(strict=True) if args.master is not None else None
    fps, master_frames = master_info(master) if master else (60, 0)
    cursor = frame_cursor = 0
    materials = {}
    segments = []
    for i, shot in enumerate(plan):
        key = shot["src"]
        source = sources.get(key, args.plan.resolve().parent / key)
        if source not in materials:
            materials[source] = draft.VideoMaterial(str(source.resolve(strict=True)))
        material = materials[source]
        span = draft.trange_seconds(shot["in"], end=shot["out"])
        speed = float(shot.get("speed", 1.1))
        if not math.isfinite(speed) or speed <= 0 or span.duration <= 0 or span.start < 0:
            parser.error("请检查入点、出点和速度")
        if master:
            span, target_span, frame_cursor = aligned_span(shot, span, speed, frame_cursor, fps,
                                                          master_frames, i == len(plan) - 1)
        else:
            target_span = draft.Timerange(cursor, round(span.duration / speed))
        segment = draft.VideoSegment(material, target_span, source_timerange=span, speed=speed,
                                     volume=0.0 if master else 1.0)
        # 速度和源区间同时给出时，库会重新换算时长；时间线以累计帧边界为准。
        segment.target_timerange = target_span
        segments.append(segment)
        cursor = target_span.end
    if args.fade_out:
        final = segments[-1]
        fade_us = round(args.fade_out * draft.SEC)
        if not 0 < fade_us <= final.duration:
            parser.error("淡出时长必须位于最后一段之内")
        final.add_keyframe(draft.KeyframeProperty.alpha, final.duration - fade_us, 1.0)
        final.add_keyframe(draft.KeyframeProperty.alpha, final.duration, 0.0)
    first = next(iter(materials.values()))
    with tempfile.TemporaryDirectory(prefix=".delta-cut-", dir=root) as staging_root:
        project = draft.DraftFolder(staging_root).create_draft(name, first.width, first.height, fps=fps)
        track = project.append_track(draft.TrackSpec(draft.TrackType.video, "高光"))
        for segment in segments:
            project.add_segment(segment, track)
        folder = Path(staging_root) / name
        if master:
            add_master_audio(project, master, folder, destination, segments)
        draft_id = str(uuid.uuid4()).upper()
        project.content["id"] = draft_id
        project.save()
        cover = folder / "draft_cover.jpg"
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-ss", str(plan[0]["in"]),
                        "-i", first.path, "-frames:v", "1", "-vf", "scale=480:-2", str(cover)], check=True)
        if not cover.is_file():
            raise RuntimeError("无法从首段素材提取封面")
        meta_file = folder / "draft_meta_info.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        now = time.time_ns() // 1000
        meta.update(draft_id=draft_id, draft_name=name, draft_fold_path=str(destination),
                    draft_root_path=str(root), draft_cover=cover.name, tm_duration=project.duration,
                    tm_draft_create=now, tm_draft_modified=now)
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        folder.rename(destination)
    print(f"{destination}（{len(segments)} 段，{cursor / draft.SEC:.2f} 秒）")


if __name__ == "__main__":
    main()
