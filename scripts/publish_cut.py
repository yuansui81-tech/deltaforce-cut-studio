"""从已复核的分镜同时导出发布版 MP4、封面和可编辑剪映草稿。"""
import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from PIL import Image
from pymediainfo import MediaInfo

from build_local_draft import default_draft_root, master_info
from publish_audio import make_audio
from publish_camera import build_camera
from publish_draft import build_publish_draft
from publish_music import resolve_music_cues
from publish_source import FF, clean_master, read_shots
from publish_visual import make_visuals, render_visual
from windows_paths import valid_folder_name


RUSH_MUSIC = Path(__file__).resolve().parent.parent / "assets" / "music" / "Achilles - Zane Little.opus"
RUSH_START = 8 * 4 * 60 / 108  # The full-band phrase starts eight bars into the recording.


def arguments():
    raw = sys.argv[1:]
    explicit_quick = raw[:1] == ["quick"]
    video_extensions = {".mp4", ".mkv", ".mov", ".avi", ".m4v", ".ts", ".mts", ".m2ts", ".webm", ".flv", ".wmv"}
    direct_video = bool(raw and not raw[0].startswith("-") and Path(raw[0]).suffix.lower() in video_extensions)
    quick = explicit_quick or direct_video
    parser = argparse.ArgumentParser(
        description="从一段录像制作高光，可用 --clip 手选原片区间。" if quick else __doc__,
        epilog=None if quick else "直接从录像起剪：delta-cut.cmd quick 录像.mp4（可另加 --clip 2:8）。",
    )
    if quick:
        from quick_cut import clip_range
        parser.prog += " quick"
        parser.add_argument("video", type=Path, help="单个本地录像")
        parser.add_argument("--clip", type=clip_range, action="append", metavar="起秒:止秒",
                            help="直接使用原片区间，可重复；省略时扫描中文 OCR 横幅")
    else:
        parser.add_argument("plan", type=Path, help="JSON 分镜，包含 src、in、out")
        parser.add_argument("--source", action="append", default=[], metavar="键=路径", help="旧分镜中的素材别名，可多次传入")
        parser.add_argument("--base", type=Path, help="可选：与分镜逐帧一致、只含游戏画面和原声的粗剪 MP4")
        parser.add_argument("--base-fade", type=float, help="粗剪已有的尾部画面淡出秒数；直接读源片时用于生成淡出")
    parser.set_defaults(source=[], base=None, base_fade=None)
    parser.add_argument("--name", required=not quick, help="成片与新草稿共用的版本名")
    parser.add_argument("--title", default="三角洲行动", help="画面上显示的短片名")
    parser.add_argument("--style", choices=("cinematic", "rush"), default="cinematic",
                        help="cinematic 电影感；rush 高燃快剪、吉他配乐与动作转场")
    music = parser.add_mutually_exclusive_group()
    music.add_argument("--no-music", action="store_true", help="保留原声与剪辑音效，关闭配乐")
    music.add_argument("--music-file", type=Path, help="使用本地指定音乐，替代原创配乐，可按分镜调整音量")
    parser.add_argument("--music-start", type=float, metavar="秒", help="指定音乐从第几秒开始播放")
    parser.add_argument("--output", type=Path, help="输出目录，默认为 DELTA_CUT_OUT 或工作区下的 output")
    parser.add_argument("--drafts", type=Path, help="默认使用剪映当前的草稿位置")
    args = parser.parse_args(raw[1:] if explicit_quick else raw)
    if direct_video and args.output is None and not (os.environ.get("DELTA_CUT_WORKSPACE") or os.environ.get("DELTA_CUT_OUT")):
        args.output = args.video.resolve().parent / "output"
    if quick and args.name is None:
        args.name = datetime.now().strftime("三角洲高光_%Y%m%d_%H%M%S_%f")
    if args.style == "rush" and not args.music_file and not args.no_music:
        args.music_file = RUSH_MUSIC
        if args.music_start is None:
            args.music_start = RUSH_START
    if args.music_start is not None and (not args.music_file or not math.isfinite(args.music_start) or args.music_start < 0):
        parser.error("--music-start 需要一首选用的录音和非负有限秒数")
    if args.music_start is None:
        args.music_start = 0
    return args


def source_aliases(items):
    result = {}
    for item in items:
        key, sep, path = item.partition("=")
        if not (key and sep and path) or key in result:
            raise ValueError(f"素材参数应为唯一的 键=路径：{item}")
        result[key] = Path(path)
    return result


def make_cover(master, target, title, visuals, frames, fps):
    # 优先选择片名完全出现且仍位于实拍画面上的一帧。
    poster_frame = min(round(0.95 * fps), frames // 2)
    for item in visuals["texts"]:
        if item["text"] == title:
            visible = [k[0] for k in item["keys"] if k[1] >= 0.95]
            if visible:
                poster_frame = min(item["end"] - 1, item["start"] + round((min(visible) + max(visible)) / 2))
            break
    subprocess.run([FF, "-v", "error", "-nostdin", "-ss", f"{poster_frame / fps:.8f}",
                    "-i", str(master), "-frames:v", "1", "-q:v", "2", str(target)], check=True)
    with Image.open(target) as im:
        im.verify()


def check_delivery(master, folder, shots, width, height, fps, audio, visuals):
    media = MediaInfo.parse(str(master))
    video = media.video_tracks[0]
    sound = media.audio_tracks[0]
    frames = shots[-1]["end_frame"]
    if (video.width, video.height, int(video.frame_count)) != (width, height, frames):
        raise ValueError("成片画幅或帧数与分镜不符")
    if video.format != "AVC" or sound.format != "AAC" or abs(float(sound.duration) / 1000 - frames / fps) > 0.05:
        raise ValueError("成片音视频格式或时长不符")
    project = json.loads((folder / "draft_content.json").read_text(encoding="utf-8-sig"))
    if abs(project["duration"] - frames * 1_000_000 / fps) > 2:
        raise ValueError("草稿与成片总时长不一致")
    videos = [t for t in project["tracks"] if t["type"] == "video"]
    video_tracks = [t["segments"] for t in videos]
    bridges = [s for t in videos if t["name"] == "实拍转场" for s in t["segments"]]
    motion = visuals.get("motion_transitions", [])
    if len(bridges) != len(motion):
        raise ValueError("草稿的实拍转场数量与成片不符")
    for spec, seg in zip(motion, bridges):
        opacity = next((k["keyframe_list"] for k in seg["common_keyframes"]
                        if k["property_type"] == "KFTypeAlpha"), [])
        if len(opacity) != len(spec["keys"]) or seg.get("volume") != 0:
            raise ValueError("草稿的转场透明度曲线或静音设置有误")
    if not video_tracks or len(video_tracks[0]) != len(shots) or sum(map(len, video_tracks[1:])) != len(visuals["images"]) + len(motion):
        raise ValueError("草稿的原片或包装镜头数量与成片不符")
    for move in visuals.get("camera", []):
        segment = video_tracks[0][move["shot_index"]]
        scales = next((k["keyframe_list"] for k in segment["common_keyframes"]
                       if k["property_type"] == "KFTypeScaleX"), [])
        if len(scales) != len(move["keys"]) or not segment["uniform_scale"]["on"]:
            raise ValueError("草稿缺少成片使用的主轨推近关键帧")
    n_audio = sum(len(t["segments"]) for t in project["tracks"] if t["type"] == "audio")
    n_text = sum(len(t["segments"]) for t in project["tracks"] if t["type"] == "text")
    if n_audio != sum(len(t["clips"]) for t in audio["tracks"]) or n_text != len(visuals["texts"]):
        raise ValueError("草稿的可编辑声音或标题片段数量与成片不符")


def publish_files(pairs):
    # Windows rename 是拒绝覆盖的操作；每项暂存在其目标所在卷。
    published = []
    try:
        for source, destination in pairs:
            if destination.exists():
                raise FileExistsError(f"该版本已存在：{destination}")
            source.rename(destination)
            published.append((source, destination))
    except BaseException:
        for source, destination in reversed(published):
            destination.rename(source)
        raise


def publish(args):
    name, title = args.name, args.title.strip()
    if not valid_folder_name(name) or not title:
        raise ValueError("请给出有效的短片标题与 Windows 文件名")
    workspace = Path(os.environ.get("DELTA_CUT_WORKSPACE", Path.cwd()))
    out = (args.output or Path(os.environ.get("DELTA_CUT_OUT", workspace / "output"))).resolve()
    drafts = (args.drafts or default_draft_root(out / "drafts")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    drafts.mkdir(parents=True, exist_ok=True)
    filenames = [name + ext for ext in (".mp4", "_封面.jpg", "_plan.json", "_剪映草稿.lnk")]
    for path in [drafts / name, *(out / n for n in filenames)]:
        if path.exists():
            raise FileExistsError(f"已有同名文件或草稿，请选用新的版本名：{path}")
    base = args.base.resolve(strict=True) if args.base else None
    fps, frames = master_info(base) if base else (60, None)
    if int(fps) != fps:
        raise ValueError("复用的粗剪应为整数帧率，亦可省略 --base 直接使用源录像")
    fps = int(fps)
    shots, width, height = read_shots(args.plan.resolve(strict=True), source_aliases(args.source), fps, frames)
    resolve_music_cues(shots)
    camera = build_camera(shots, fps, style=args.style)
    selected_music = args.music_file.resolve(strict=True) if args.music_file else None
    if base:
        v = MediaInfo.parse(str(base)).video_tracks[0]
        width, height = int(v.width), int(v.height)
    fade = args.base_fade if args.base_fade is not None else (0 if base else 0.45)
    if not math.isfinite(fade) or fade < 0:
        raise ValueError("淡出秒数必须是非负有限数")
    shots[-1]["fade_out_frames"] = min(round(fade * fps), shots[-1]["end_frame"] - shots[-1]["start_frame"])
    with tempfile.TemporaryDirectory(prefix=".cut-", dir=out) as render_tmp, \
            tempfile.TemporaryDirectory(prefix=".cut-", dir=drafts) as draft_tmp:
        work = Path(render_tmp)
        assets = work / "assets"
        assets.mkdir()
        if base is None:
            print("正在从原始录像渲染分镜…", flush=True)
            base = clean_master(shots, work, width, height, fps)
        print("正在制作片头、转场与声音…", flush=True)
        visuals = make_visuals(shots, width, height, fps, title, assets, style=args.style)
        visuals["camera"] = camera
        transition_frames = set(visuals.get("transitions", []))
        for shot in shots:
            # A visual-only revision keeps the transition sound cues stored in the previous plan.
            shot.setdefault("transition", shot["start_frame"] in transition_frames)
        audio = make_audio(base, shots, fps, assets, music=not args.no_music,
                           music_file=selected_music, music_start=args.music_start, style=args.style)
        picture = work / "picture.mp4"
        print("正在渲染发布版画面…", flush=True)
        render_visual(base, picture, visuals, assets, width, height, fps)
        master, cover, edit_plan, shortcut = [work / n for n in filenames]
        metadata = ["-metadata", f"title={title}"]
        if selected_music == RUSH_MUSIC:
            metadata.extend(["-metadata", "comment=Music: Achilles by Zane Little (CC0 1.0); edited for this video."])
        subprocess.run([FF, "-v", "error", "-nostdin", "-i", str(picture), "-i", str(assets / audio["mix"]),
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k",
                        "-ar", "48000", *metadata, "-movflags", "+faststart", str(master)], check=True)
        make_cover(master, cover, title, visuals, shots[-1]["end_frame"], fps)
        print("正在写入可编辑的剪映轨道…", flush=True)
        project = build_publish_draft(Path(draft_tmp), name, shots, width, height, fps, visuals, audio,
                                      assets, master, final_root=drafts)
        with Image.open(cover) as im:
            im.thumbnail((640, 640))
            im.convert("RGB").save(project / "draft_cover.jpg", quality=90)
        check_delivery(master, project, shots, width, height, fps, audio, visuals)
        edit_plan.write_text(json.dumps(shots, ensure_ascii=False, indent=2), encoding="utf-8")
        from comtypes.client import CreateObject
        link = CreateObject("WScript.Shell", dynamic=True).CreateShortcut(str(shortcut))
        link.TargetPath = str(drafts / name)
        link.Description = "打开可编辑剪映草稿所在文件夹"
        link.Save()
        publish_files([(work / n, out / n) for n in filenames] + [(project, drafts / name)])
    print(f"成片  {out / filenames[0]}\n封面  {out / filenames[1]}\n剪映  {drafts / name}", flush=True)


def main():
    args = arguments()
    if hasattr(args, "video"):
        from quick_cut import make_quick_plan
        with tempfile.TemporaryDirectory(prefix="delta-cut-") as directory:
            try:
                args.plan = make_quick_plan(args.video, args.clip, Path(directory))
            except (OSError, ValueError, RuntimeError) as exc:
                sys.exit(str(exc))
            publish(args)
    else:
        publish(args)


if __name__ == "__main__":
    main()
