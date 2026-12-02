"""Blend moving source handles into adjacent shots on the existing picture timeline."""
import math
from pathlib import Path

from pymediainfo import MediaInfo


def _alpha_keys(frames, direction):
    # Cosine easing has zero slope at both ends. Jianying interpolates precisely
    # the same sampled curve as FFmpeg; short handles never repeat a key time.
    last = frames - 1
    points = sorted({round(last * i / 6) for i in range(7)})
    keys = []
    for frame in points:
        alpha = (1 - math.cos(math.pi * frame / last)) / 2
        keys.append([frame, round(alpha if direction == "pre" else 1 - alpha, 7)])
    return keys


def build_transitions(shots, width, height, fps):
    """A pre-roll belongs to the incoming shot; a post-roll to the outgoing one.

    Source times are seconds; target start/end and relative key times are frames.
    A handle with fewer than three frames deliberately remains a straight cut.
    """
    if fps <= 0 or min(width, height) <= 0:
        raise ValueError("转场需要正的画幅和帧率")
    result = []
    durations = {}
    for index in range(1, len(shots)):
        previous, current = shots[index - 1:index + 1]
        direction = current.get("join")
        if direction is None or direction == "cut":
            continue
        if direction not in ("pre", "post"):
            raise ValueError(f"第 {index + 1} 段的 join 应为 pre、post 或 cut")
        requested = current.get("join_frames", max(3, round(fps * .22)))
        if isinstance(requested, bool) or not isinstance(requested, int) or requested < 0:
            raise ValueError(f"第 {index + 1} 段的 join_frames 应为非负整数")
        cut = int(current["start_frame"])
        shot = current if direction == "pre" else previous
        speed = shot["speed"]
        path = Path(shot["src"]).resolve(strict=True)
        if direction == "pre":
            boundary = float(shot["in"])
            # Leave any previous optical transition room to finish.
            earliest = max(previous["start_frame"], result[-1]["end"] if result else 0)
            count = min(requested, cut - earliest, math.floor(boundary * fps / speed + 1e-7))
            start, end = cut - count, cut
            source_start = max(0.0, boundary - count * speed / fps)
        else:
            if path not in durations:
                media = MediaInfo.parse(str(path))
                duration = media.video_tracks[0].duration or media.general_tracks[0].duration
                durations[path] = float(duration) / 1000
            # The main clip may have rounded its duration to a whole frame.
            # Continue at its next source sample, not an independent rounded out-point.
            boundary = shot["in"] + (cut - shot["start_frame"]) * speed / fps
            remaining = max(0.0, durations[path] - boundary)
            count = min(requested, current["end_frame"] - cut, math.floor(remaining * fps / speed + 1e-7))
            start, end = cut, cut + count
            source_start = boundary
        if count < 3:
            continue
        result.append({
            "name": "实拍衔接 · " + (current.get("short_title") or f"镜头 {index + 1}"),
            "src": str(path), "in": source_start, "out": source_start + count * speed / fps,
            "speed": speed, "start": start, "end": end, "cut": cut, "join": direction,
            "keys": _alpha_keys(count, direction),
        })
    return result


def _alpha_expr(keys):
    # Each ramp contributes its change only over the associated keyframe interval.
    expression = [str(keys[0][1])]
    for (a, x), (b, y) in zip(keys, keys[1:]):
        expression.append(f"({y-x:.8f})*clip((N-{a})/{b-a},0,1)")
    return "255*(" + "+".join(expression) + ")"


def append_transition_filters(args, graph, specs, width, height, fps, *,
                              base_label="camera", output_label="v0", first_input=1):
    """Add pre-seeked inputs and optical blends below the editable graphic layers."""
    last = base_label
    if not specs:
        graph.append(f"[{last}]null[{output_label}]")
        return
    for i, spec in enumerate(specs):
        start, end = spec["start"], spec["end"]
        frames = end - start
        # Decode a small tail so the CFR selector can flush its final frame.
        args.extend(["-ss", f"{spec['in']:.9f}", "-t", f"{spec['out']-spec['in']+.15:.9f}",
                     "-threads", "2", "-i", spec["src"]])
        graph.append(
            f"[{first_input+i}:v]settb=AVTB,setpts=(PTS-STARTPTS)/{spec['speed']:.10g},fps={fps},"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,format=yuv420p,trim=end_frame={frames},"
            f"settb=1/{fps},setpts=N[handle{i}]"
        )
        # Build opacity on a 2x2 plane, then expand it. This avoids evaluating a
        # keyframe expression for every pixel of a full-resolution gaming frame.
        graph.append(
            f"nullsrc=s=2x2:r={fps},trim=end_frame={frames},format=gray,"
            f"geq=lum='{_alpha_expr(spec['keys'])}',scale={width}:{height}:flags=neighbor,"
            f"setsar=1,settb=1/{fps},setpts=N[matte{i}]"
        )
        graph.append(f"[handle{i}][matte{i}]alphamerge,settb=1/{fps},setpts=PTS+{start}[optical{i}]")
        out = output_label if i == len(specs) - 1 else f"joined{i}"
        graph.append(f"[{last}][optical{i}]overlay=shortest=0:eof_action=pass:repeatlast=0:"
                     f"enable='between(n,{start},{end-1})'[{out}]")
        last = out
