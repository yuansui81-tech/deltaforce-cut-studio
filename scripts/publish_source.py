"""把源片分镜整理为同一套逐帧时间线，并渲染干净的画面与原声。"""
import json
import math
import subprocess

import imageio_ffmpeg
from pymediainfo import MediaInfo


FF = imageio_ffmpeg.get_ffmpeg_exe()


def read_shots(plan_file, aliases, fps, base_frames=None):
    rows = json.loads(plan_file.read_text(encoding="utf-8-sig"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("分镜需要包含至少一段录像")
    sources = {}
    shots = []
    cursor = 0
    for index, row in enumerate(rows):
        key = row["src"]
        source = aliases.get(key, plan_file.parent / key).resolve(strict=True)
        if source not in sources:
            media = MediaInfo.parse(str(source))
            if not media.video_tracks:
                raise ValueError(f"素材缺少视频流：{source}")
            video = media.video_tracks[0]
            seconds = float(video.duration or media.general_tracks[0].duration) / 1000
            sources[source] = (int(video.width), int(video.height), seconds, bool(media.audio_tracks))
        width, height, seconds, has_audio = sources[source]
        a, b, speed = float(row["in"]), float(row["out"]), float(row.get("speed", 1.1))
        if not (0 <= a < b <= seconds + 0.001 and math.isfinite(speed) and speed > 0):
            raise ValueError(f"第 {index + 1} 段的入点、出点或速度无效")
        natural = (b - a) / speed
        length = round(float(row.get("out_dur", natural)) * fps)
        if base_frames is not None and index == len(rows) - 1 and abs(base_frames - cursor - length) <= 1:
            length = base_frames - cursor
        if length < 1 or abs(length - natural * fps) > 1.01:
            raise ValueError(f"第 {index + 1} 段的成片时长和原片范围不一致")
        if abs(float(row.get("timeline_in", cursor / fps)) * fps - cursor) > 0.51:
            raise ValueError(f"第 {index + 1} 段没有接上前段，请检查分镜")
        hit_time = row.get("hit_src_time", row.get("cover_src_time", a + (b - a) * 0.65))
        hit = round((float(hit_time) - a) * fps / speed)
        shots.append({**row, "i": index + 1, "src": str(source), "in": a, "out": b, "speed": speed,
                      "start_frame": cursor, "end_frame": cursor + length,
                      "hit_frame": cursor + min(max(0, hit), length - 1),
                      "timeline_in": cursor / fps, "out_dur": length / fps,
                      "short_title": str(row.get("short_title") or row.get("note") or "").strip(),
                      "has_audio": has_audio})
        cursor += length
    if base_frames is not None and cursor != base_frames:
        raise ValueError("粗剪帧数和分镜不一致，请提供同一份剪辑的文件")
    width, height, *_ = next(iter(sources.values()))
    return shots, width, height


def clean_master(shots, work, width, height, fps):
    parts = []
    for shot in shots:
        frames = shot["end_frame"] - shot["start_frame"]
        output_length = frames / fps
        speed = shot["speed"]
        inputs = ["-ss", str(shot["in"]), "-t", str(shot["out"] - shot["in"]), "-i", shot["src"]]
        audio_stream = "0:a:0"
        if not shot["has_audio"]:
            inputs += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            audio_stream = "1:a:0"
        vf = (f"setpts=(PTS-STARTPTS)/{speed},fps={fps},"
              f"scale={width}:{height}:force_original_aspect_ratio=increase,"
              f"crop={width}:{height},setsar=1,tpad=stop_mode=clone:stop_duration=0.10,"
              f"trim=end_frame={frames},format=yuv420p")
        # Each atempo stage keeps transient audio when the combined rate exceeds 2x.
        remaining = speed
        tempo = []
        while remaining > 2:
            tempo.append("atempo=2")
            remaining /= 2
        while remaining < 0.5:
            tempo.append("atempo=0.5")
            remaining *= 2
        tempo.append(f"atempo={remaining}")
        if not shot["has_audio"]:
            # The generated silence already follows the output timeline.
            tempo = ["aformat=sample_fmts=fltp"]
        af = ",".join(["asetpts=PTS-STARTPTS", *tempo, "aresample=48000", "apad",
                       f"atrim=duration={output_length:.9f}"])
        fade = shot.get("fade_out_frames", 0) / fps
        if fade > 0:
            vf += f",fade=t=out:st={output_length - fade:.9f}:d={fade:.9f}"
            af += f",afade=t=out:st={output_length - fade:.9f}:d={fade:.9f}"
        part = work / f"source_{shot['i']:03d}.mkv"
        subprocess.run([FF, "-v", "error", "-nostdin", *inputs, "-map", "0:v:0", "-map", audio_stream,
                        "-vf", vf, "-af", af, "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
                        "-threads", "6", "-c:a", "pcm_s16le", "-ac", "2", "-ar", "48000", str(part)], check=True)
        parts.append(f"file '{part.name}'\nduration {output_length:.9f}\n")
    listing = work / "sources.ffconcat"
    listing.write_text("ffconcat version 1.0\n" + "".join(parts), encoding="utf-8")
    result = work / "clean.mp4"
    subprocess.run([FF, "-v", "error", "-nostdin", "-f", "concat", "-safe", "1", "-i", str(listing),
                    "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy", "-c:a", "aac",
                    "-b:a", "256k", "-movflags", "+faststart", str(result)], check=True)
    return result
