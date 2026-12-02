"""Create editable game, original music and accent tracks for a publication mix."""
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from publish_music import resolve_music_cues, shape_music
from publish_score import render_score


RATE = 48000
TAU = 2 * math.pi
FF = imageio_ffmpeg.get_ffmpeg_exe()


def _seconds(count):
    return np.arange(count, dtype=np.float64) / RATE


def _hz(note):
    return 440.0 * 2 ** ((note - 69) / 12)


def _envelope(t, attack, release):
    return np.minimum(t / attack, 1) * np.minimum((len(t) / RATE - t) / release, 1)


def _pan(mono, pan):
    angle = (pan + 1) * math.pi / 4
    return np.column_stack((math.cos(angle) * mono, math.sin(angle) * mono))


def _place(track, at, stereo):
    first = round(at * RATE)
    count = min(len(stereo), len(track) - first)
    if first >= 0 and count > 0:
        track[first:first + count] += stereo[:count]


def _bell(note, length, pan, color):
    t = _seconds(max(1, round(length * RATE)))
    phase = TAU * _hz(note) * t
    tone = np.sin(phase + color * np.exp(-t * 11) * np.sin(phase * 2))
    tone += 0.14 * np.sin(phase * 3.002) * np.exp(-t * 9)
    return _pan(tone * np.exp(-t * 5.8) * _envelope(t, .009, .11), pan)


def _air(count, rng):
    noise = rng.standard_normal(count)
    # Two moving averages leave a soft, band-limited electronic breath.
    return np.convolve(noise, np.ones(5) / 5, mode="same") - np.convolve(noise, np.ones(37) / 37, mode="same")


def _duck_music(bed, game, shots, fps, original=False):
    count = len(bed)
    duration = count / RATE
    # Print the ducking into the editable music stem itself. Both renders then
    # inherit identical, gentle breathing under loud game moments and key hits.
    hop = round(.08 * RATE)
    starts = np.arange(0, count, hop)
    levels = np.sqrt(np.add.reduceat(np.mean(game ** 2, axis=1), starts) /
                     np.minimum(hop, count - starts))
    level_db = 20 * np.log10(np.maximum(levels, 1e-6))
    wanted = np.interp(level_db, [-43, -18], [1, .62])
    for i in range(1, len(wanted)):
        step = .55 if wanted[i] < wanted[i - 1] else .14
        wanted[i] = wanted[i - 1] + step * (wanted[i] - wanted[i - 1])
    t = _seconds(count)
    gain = np.interp(t * RATE, starts, wanted)
    times = [-.29, -.075, .055, .35] if original else [-.18, 0, .20, .65]
    levels = [1, .54, .54, 1] if original else [1, .78, .78, 1]
    for shot in shots:
        pivot = shot["hit_frame"] / fps
        if pivot >= duration:
            break
        # Endings often have a visible reveal followed by an audible result.
        knots = [-.29, -.075, .59, .92] if original and shot["music_cue"] == "resolve" else times
        a = max(0, round((pivot+knots[0])*RATE))
        b = min(count, round((pivot+knots[-1])*RATE))
        gain[a:b] *= np.interp(t[a:b]-pivot, knots, levels)
    gain *= _envelope(t, min(.26, duration / 3), min(.82, duration / 2))
    return bed * gain.astype(np.float32)[:, None]


def _local_music(path, start_seconds, max_samples):
    if not math.isfinite(start_seconds) or start_seconds < 0:
        raise ValueError("指定配乐的入点必须是非负秒数")
    source = Path(path).resolve(strict=True)
    decoded = subprocess.run([FF, "-nostdin", "-v", "error", "-ss", str(start_seconds),
                              "-i", str(source), "-map", "0:a:0", "-vn", "-t", f"{max_samples / RATE:.9f}",
                              "-ar", str(RATE), "-ac", "2", "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"],
                             capture_output=True)
    if decoded.returncode:
        raise ValueError(f"无法解码指定配乐：{source}\n{decoded.stderr.decode('utf-8','replace')}")
    pcm = np.frombuffer(decoded.stdout, dtype="<f4").reshape(-1, 2)[:max_samples]
    if not len(pcm):
        raise ValueError(f"指定配乐在入点 {start_seconds:g} 秒之后没有音频：{source}")
    return pcm


def _rush_music(bed, game, shots, fps):
    """Keep the riff up front; punch short holes in it for game transients."""
    t = _seconds(len(bed))
    duration = len(bed) / RATE
    gain = _envelope(t, min(.024, duration / 3), min(.14, duration / 2))
    for index, shot in enumerate(shots):
        pivot = shot["hit_frame"] / fps
        if pivot >= duration:
            break
        entrance = shot["start_frame"] / fps
        end = min(duration, shot["end_frame"] / fps)
        a, b = max(0, round(entrance * RATE)), min(len(t), round(end * RATE))
        local = t[a:b] - pivot
        if not len(local):
            continue
        audible = np.max(np.abs(game[a:b])) > .015
        if not audible:
            continue
        if index == len(shots) - 1 and end-pivot >= .40:
            # Land together, then stop the band. The later explosion/tail plays alone.
            gain[a:b] *= np.interp(local, [-.13, -.02, .035, .13, .31], [1, .77, .86, .36, 0])
        elif shot["music_cue"] in ("suspense", "punchline"):
            # Keep the natural breakdown in the recording; one short stop sells the turn.
            gain[a:b] *= np.interp(local, [-1.8, -.7, -.29, -.13, .04, .22],
                                   [1, .70, .55, .10, .10, 1])
        else:
            gain[a:b] *= np.interp(local, [-.10, -.012, .055, .20], [1, .70, .70, 1])
    return bed * gain.astype(np.float32)[:, None]


def _rush_master(mix):
    """One stereo-linked lookahead gain, printed identically into all editable stems."""
    loudness, _ = _meter(mix)
    gain = 1.0 if loudness <= -69 else 10 ** (min(8, -15.1 - loudness) / 20)
    block = max(1, round(.003 * RATE))
    starts = np.arange(0, len(mix), block)
    peaks = np.maximum.reduceat(np.max(np.abs(mix), axis=1), starts) * gain
    ceiling = 10 ** (-1.6 / 20)
    needed = np.minimum(1, ceiling / np.maximum(peaks, 1e-9))
    # The two knots bounding any block both respect its maximum. Recover in
    # about 65 ms so that large game transients do not squash the next riff.
    previous = np.r_[needed[0], needed[:-1]]
    following = np.r_[needed[1:], needed[-1]]
    limited = np.minimum(needed, np.minimum(previous, following))
    release = 1 - math.exp(-block / (RATE * .065))
    for i in range(1, len(limited)):
        limited[i] = min(limited[i], limited[i-1] + release * (1-limited[i-1]))
    envelope = (gain * np.interp(np.arange(len(mix)), starts, limited)).astype(np.float32)
    integrated, true_peak = _meter(mix * envelope[:, None])
    trim = min(.8, -14.9 - integrated, -1.55 - true_peak)
    return envelope * 10 ** (trim / 20)


def _accent(count, style, variant, lead=0):
    t = _seconds(count)
    rng = np.random.default_rng(8300 + variant)
    duration = count / RATE
    if style == "action":
        # A muted octave follows the real transient. Keep the first 70 ms clear
        # so the impact neither sounds doubled nor imitates a game notification.
        tail = np.maximum(t-.07, 0)
        base = (73.416, 87.307, 98.0)[variant % 3]
        phase = TAU*base*tail
        string = (np.sin(phase)+.36*np.sin(phase*2))*(1-np.exp(-tail*37))*np.exp(-tail*9)
        sound = _pan(.46*string, .1*(-1)**variant)
    elif style == "sweep":
        pivot = max(1/RATE, lead)
        air = _air(max(37, count), rng)[:count]
        wind = np.interp(t, [0, .8*pivot, pivot, max(pivot+1/RATE,duration)], [0, .38, 1, 0])
        stereo = _pan(air*.55, .35*(-1)**variant)
        sound = stereo * (wind**1.8)[:,None]
    elif style == "cut":
        air = _air(max(37, count), rng)[:count]
        pivot = max(1 / RATE, lead)
        shape = np.interp(t, [0, .55 * pivot, pivot, max(pivot + 1 / RATE, duration)],
                          [0, .15, 1, 0])
        chirp = np.sin(TAU * (280 * t + 190 * t ** 2 / pivot))
        sound = _pan((air * .65 + chirp * .09) * shape ** 2, (-1) ** variant * .24)
        after = np.maximum(t - pivot, 0)
        tone = np.sin(TAU * 185 * after) * np.exp(-after * 43) * (1 - np.exp(-after * 500))
        sound += _pan(.13 * tone, 0)
    else:
        note = (69, 74, 77)[variant % 3]
        sound = .34 * _bell(note, duration, -.22, 1.5)
        reply = .15 * _bell(note + 7, max(.002, duration - .086), .32, .8)
        _place(sound, .086, reply)
    return (sound * _envelope(t, .003, min(.05, duration / 2))[:, None]).astype(np.float32)


def _float_bytes(audio):
    return np.ascontiguousarray(audio, dtype="<f4").tobytes()


def _write_wave(path, audio):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write each WAV atomically so retries cannot leave truncated stems.
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".wav", delete=False) as temp:
        staging = Path(temp.name)
    try:
        subprocess.run([FF, "-nostdin", "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE),
                        "-ac", "2", "-i", "pipe:0", "-c:a", "pcm_f32le", str(staging)],
                       input=_float_bytes(audio), check=True)
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def _meter(audio):
    run = subprocess.run([FF, "-nostats", "-hide_banner", "-f", "f32le", "-ar", str(RATE),
                          "-ac", "2", "-i", "pipe:0", "-af", "ebur128=peak=true:framelog=verbose",
                          "-f", "null", "-"], input=_float_bytes(audio), stderr=subprocess.PIPE, check=True)
    report = run.stderr.decode("utf-8", "replace").rsplit("Summary:", 1)[-1]
    integrated = float(re.search(r"(?m)^\s*I:\s*([-\d.inf]+)\s+LUFS", report)[1])
    peak = float(re.search(r"(?m)^\s*Peak:\s*([-\d.inf]+)\s+dBFS", report)[1])
    return integrated, peak


def make_audio(clean_mp4, shots, fps, assets, music=True, music_file=None, music_start=0, *, style="cinematic"):
    """Return frame-based editable track instructions and a matching stereo WAV."""
    assets = Path(assets)
    if not shots or not math.isfinite(fps) or fps <= 0:
        raise ValueError("A positive frame rate and at least one shot are required.")
    if (music_file and not music) or (music_start and not music_file):
        raise ValueError("指定配乐、入点和关闭配乐的组合有误")
    resolve_music_cues(shots)
    frames = int(shots[-1]["end_frame"])
    rush = style == "rush"
    pending_stems = {}

    def stem(file, audio, timeline_sample=0):
        if rush:
            pending_stems[file] = (audio, timeline_sample)
        else:
            _write_wave(assets / file, audio)

    def sample(frame):
        return round(frame * RATE / fps)

    cursor = 0
    for shot in shots:
        if shot["start_frame"] != cursor or not cursor <= shot["hit_frame"] < shot["end_frame"]:
            raise ValueError("Shot boundaries must be contiguous and contain their hit frame.")
        cursor = shot["end_frame"]
    count = sample(frames)
    run = subprocess.run([FF, "-nostdin", "-v", "error", "-i", str(clean_mp4), "-map", "0:a:0",
                          "-vn", "-t", f"{count / RATE:.9f}", "-ac", "2", "-ar", str(RATE),
                          "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"], stdout=subprocess.PIPE, check=True)
    game = np.frombuffer(run.stdout, dtype="<f4").reshape(-1, 2)[:count]
    if count - len(game) > math.ceil(RATE / fps):
        raise ValueError("The clean MP4 audio is shorter than the shot timeline.")
    if len(game) < count:
        game = np.pad(game, ((0, count - len(game)), (0, 0)))
    track_mix = game.copy()
    game_file = "audio/game.wav"
    stem(game_file, game)
    game_clips = []
    scene_levels = []
    is_original = music and music_file is None
    for shot in shots:
        first, end = shot["start_frame"], shot["end_frame"]
        window = track_mix[sample(first):sample(end)]
        correction_db = 0.0
        loudness = -70.0
        if len(window) >= .4 * RATE:
            loudness, peak = _meter(window)
            if (is_original or rush) and loudness > -42:
                if not -22 <= loudness <= -18:
                    correction_db = float(np.clip((-20-loudness)*.83, -10, 13))
                    if correction_db > 0:
                        correction_db = min(correction_db, max(0.0, -2-peak))
            elif -42 < loudness < -23.5:
                correction_db = min(2.0, (-23.5 - loudness) * .4, max(0.0, -2.0 - peak))
            elif loudness > -17:
                correction_db = max(-3.5, (-17 - loudness) * .5)
        gain = 10 ** (correction_db / 20)
        window *= gain
        scene_levels.append(loudness + correction_db)
        game_clips.append({"file": game_file, "start": first, "end": end, "offset": first, "gain": gain})
    tracks = [{"name": "游戏原声", "clips": game_clips}]

    if music:
        if music_file:
            bed = _local_music(music_file, music_start, count)
            track_name = "指定配乐 · " + Path(music_file).stem
        else:
            bed = render_score(count, shots, fps, RATE)
            track_name = "原创配乐"
        n = len(bed)
        if rush:
            # Measure the untouched recording so a deliberate stop does not
            # raise the rest of the song through integrated normalisation.
            lufs, _ = _meter(bed)
            gain = min(3.0, 10 ** ((-17.2 - lufs) / 20))
            bed = _rush_music(bed, track_mix[:n], shots, fps)
        else:
            bed = _duck_music(bed, track_mix[:n], shots, fps, original=is_original)
            lufs, _ = _meter(bed)
            music_lufs = -21.8 if is_original else -25.5
            gain = min(2.0, 10 ** ((music_lufs - lufs) / 20))
            bed = shape_music(bed, shots, fps, RATE, original=False)
        if is_original and not rush:
            # OBS gain can vary by tens of dB between engagements. Make room for
            # quieter but audible gameplay; genuinely silent scenes retain the score.
            points, values = [], []
            for shot, level in zip(shots, scene_levels):
                a, b = sample(shot["start_frame"]), sample(shot["end_frame"])
                ramp = min(round(.11*RATE), (b-a)//3)
                value = np.interp(level, [-27, -22, -17], [.59, .84, 1]) if level > -42 else 1
                points.extend((a+ramp, b-ramp))
                values.extend((value, value))
            bed *= np.interp(np.arange(n), points, values).astype(np.float32)[:,None]
        file = "audio/selected_music.wav" if music_file else "audio/score.wav"
        # A short local recording ends naturally; pad at most one frame for Jianying.
        music_frames = min(frames, math.ceil(n * fps / RATE))
        if sample(music_frames) > n:
            bed = np.pad(bed, ((0, sample(music_frames) - n), (0, 0)))
        stem(file, bed)
        music_clips = []
        last_cue = None
        for shot in shots:
            first = shot["start_frame"]
            if first >= music_frames:
                break
            end = min(shot["end_frame"], music_frames)
            cue = shot["music_cue"]
            if music_clips and cue == last_cue:
                music_clips[-1]["end"] = end
            else:
                music_clips.append({"file": file, "start": first, "end": end, "offset": first, "gain": gain})
            last_cue = cue
        tracks.append({"name": track_name, "clips": music_clips})
        track_mix[:len(bed)] += bed * gain

    cues = {"cut": [], "mark": []}
    featured = {0, len(shots) // 2, len(shots) - 1}
    for i, s in enumerate(shots):
        boundary = s["start_frame"]
        quiet_scene = music and s["music_cue"] in ("suspense", "punchline")
        if s.get("transition") and not quiet_scene:
            start = max(0, boundary - round(.39 * fps))
            end = min(frames, boundary + max(1, round(.17 * fps)))
            cues["cut"].append((start, end, boundary, i))
        if i in featured and not quiet_scene:
            hit = s["hit_frame"]
            end = min(s["end_frame"], hit + max(1, round(.45 * fps)))
            cues["mark"].append((hit, end, hit, i))
    for cue_type, events in cues.items():
        clips = []
        for start, end, hit, idx in events:
            if clips:
                start = max(start, clips[-1]["end"])
            if end <= start:
                continue
            lo, hi = sample(start), sample(end)
            accent_style = {"cut":"sweep", "mark":"action"}[cue_type] if is_original or rush else cue_type
            sound = _accent(hi - lo, accent_style, idx, max(0, sample(hit) - lo) / RATE)
            file = f"audio/{cue_type}_{idx + 1:02}.wav"
            stem(file, sound, lo)
            gain = .39 if cue_type == "cut" else .30
            track_mix[lo:hi] += sound * gain
            clips.append({"file": file, "start": start, "end": end, "offset": 0, "gain": gain})
        if clips:
            tracks.append({"name": "转场音效" if cue_type == "cut" else "重点提示音", "clips": clips})

    if rush:
        curve = _rush_master(track_mix)
        for file, (audio, start) in pending_stems.items():
            _write_wave(assets / file, audio * curve[start:start+len(audio), None])
        track_mix *= curve[:, None]
    else:
        loudness, peak = _meter(track_mix)
        trim = min(1.2, 10 ** ((-16 - loudness) / 20), 10 ** ((-1.85 - peak) / 20))
        for track in tracks:
            for clip in track["clips"]:
                clip["gain"] *= trim
        track_mix *= trim
    mix_file = "audio/publish_mix.wav"
    _write_wave(assets / mix_file, track_mix)
    loudness, peak = _meter(track_mix)
    print(f"Publish audio: {loudness:.1f} LUFS, {peak:.1f} dBTP, {RATE} Hz stereo", flush=True)
    return {"tracks": tracks, "mix": mix_file}
