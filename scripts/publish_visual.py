"""Editable title typography, photographic transitions and cut-specific motion graphics."""
import os
import subprocess
import tempfile
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from publish_camera import camera_filter
from publish_transition import append_transition_filters, build_transitions


GOLD = "#FFB166"
PAPER = "#FFF3DF"


def _font_path(bold=False, display=False):
    custom = os.environ.get("DELTA_CUT_FONT")
    if custom:
        return Path(custom).expanduser().resolve(strict=True)
    root = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    faces = ["STZHONGS.TTF", "simsun.ttc"] if display else []
    faces += ["msyhbd.ttc" if bold else "msyh.ttc", "msyh.ttc", "simhei.ttf",
              "simsun.ttc", "msjh.ttc", "Deng.ttf", "YuGothM.ttc"]
    for file in faces:
        if (root / file).is_file():
            return root / file
    raise FileNotFoundError("未找到中文字体。请安装中文补充字体，或将 DELTA_CUT_FONT 设为本地中文字体文件路径。")


def _font(size, bold=False, file=None):
    return ImageFont.truetype(str(file or _font_path(bold)), max(1, int(size)))


def _shade(size, density):
    """Vignette only behind type. Feather it into the actual exposure on all sides."""
    w, h = size
    y, x = np.mgrid[-1:1:complex(0, max(8, h//4)), -1:1:complex(0, max(8, w//4))]
    opacity = np.maximum(0, 1 - ((x + 0.25) / 1.3)**2) ** 2 * np.maximum(0, 1-y*y)**2
    result = Image.new("RGBA", (opacity.shape[1], opacity.shape[0]), (8, 15, 24))
    result.putalpha(Image.fromarray(np.uint8(density * opacity)))
    return result.resize(size, Image.Resampling.BILINEAR)


def _line(width, height):
    image = Image.new("RGBA", (max(2, width), max(2, height)))
    d = ImageDraw.Draw(image)
    h = image.height
    d.rectangle((0, 0, width * .72, h - 1), fill=GOLD)
    d.rectangle((min(width-1, round(width * .80)), 0, width - 1, h - 1), fill=(255, 205, 145, 136))
    return image


def _source_still(shot, source_time, width, height):
    source = shot.get("src")
    if not source or not Path(source).is_file():
        return None
    filt = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1"
    run = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-ss",
                          f"{max(0, source_time):.6f}", "-threads", "2", "-i", str(source),
                          "-map", "0:v:0", "-an", "-frames:v", "1", "-vf", filt,
                          "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
                         stdout=subprocess.PIPE, check=True)
    if len(run.stdout) != width * height * 3:
        return None
    return Image.frombytes("RGB", (width, height), run.stdout)


def _film_strip(frame, width, height, vertical):
    """A feathered, travelling strip printed with the outgoing shot's actual image."""
    if vertical:
        w, h = width, max(8, round(height * .53))
        crop = (.0, .22, 1., .75)
        shift = .075
    else:
        w, h = max(8, round(width * .56)), height
        crop = (.16, .0, .72, 1.)
        shift = .145
    # Use a neutral optical gate when a caller supplied timing without source media.
    if frame is None:
        image = Image.new("RGB", (w, h), (29, 39, 45))
    else:
        box = tuple(round(v * (width if i % 2 == 0 else height)) for i, v in enumerate(crop))
        image = frame.crop(box).resize((w, h), Image.Resampling.BILINEAR)
        motion = (w, max(4, h // 28)) if vertical else (max(4, w // 36), h)
        smear = image.resize(motion, Image.Resampling.BILINEAR).resize((w, h), Image.Resampling.BILINEAR)
        toned = ImageOps.colorize(ImageOps.grayscale(image), (6, 19, 26), (255, 220, 167))
        image = Image.blend(Image.blend(image, toned, .32), smear, .50)
    y, x = np.ogrid[:h, :w]
    unit = y / max(1,h-1) + shift * (x / max(1,w-1)-.5) if vertical else x / max(1,w-1) + shift * (y / max(1,h-1)-.5)
    opacity = np.interp(unit, [0,.10,.23,.78,.89,1], [0,0,228,246,12,0])
    # A narrow, imperfect optical seam follows one edge of the moving image.
    seam = np.exp(-((unit - .82) / .011)**2) * .55
    image = Image.composite(Image.new("RGB", (w,h),(244,182,112)), image,
                            Image.fromarray(np.uint8(255 * seam)))
    image.putalpha(Image.fromarray(np.uint8(opacity)))
    return image


def _edge_echo(frame, width, height):
    """Outer-field afterimage: the reticle, game text and interface corners are transparent."""
    if frame is None:
        return None
    box = (round(width*.023), round(height*.023), round(width*.977), round(height*.977))
    spread = frame.crop(box).resize((width, height), Image.Resampling.BILINEAR)
    pigments = ImageOps.colorize(ImageOps.grayscale(spread), (8,19,26), (255,199,126))
    image = Image.blend(spread, pigments, .35)
    y, x = np.ogrid[:height, :width]
    px, py = x / max(1,width-1), y / max(1,height-1)
    flank = np.exp(-((px-.20)/.12)**2) + np.exp(-((px-.80)/.12)**2)
    centre_clear = np.clip((np.abs(px-.5)-.15)/.12, 0, 1)
    alpha = 208 * flank * np.exp(-((py-.47)/.20)**4) * centre_clear
    image.putalpha(Image.fromarray(np.uint8(alpha)))
    return image


def _interval_keys(n, cx, cy, dx=0.0, dy=0.0, rise=.17, fall=.17):
    if n < 4:
        return [[0, 1.0, cx, cy, 1.0]]
    last = n - 1
    first = max(1, min(last - 2, round(last * rise)))
    hold = min(last - 1, max(first + 1, round(last * (1 - fall))))
    return [[0, 0, cx-dx, cy+dy, 1], [first, 1, cx, cy, 1],
            [hold, 1, cx, cy, 1], [last, 0, cx+.25*dx, cy-.22*dy, 1]]


def _shot_kind(shot):
    text = (shot.get("short_title") or "") + (shot.get("note") or "")
    if any(word in text for word in ("远射", "转火", "狙击", "远距离击败", "固定机枪")):
        return "range"
    if any(word in text for word in ("烟幕", "烟后", "烟雾", "破烟")):
        return "smoke"
    if any(word in text for word in ("炮击", "载具", "步战车", "炸车", "车载炮", "开炮", "炮火")):
        return "heavy"
    if any(word in text for word in ("守点", "门内", "绕箱", "换弹", "近战")):
        return "close"
    return "other"


def _chapter_picks(shots):
    """Choose new action/settings near chapter beats; honour explicit chapter captions."""
    supplied = [i for i, shot in enumerate(shots) if i and shot.get("chapter_title")]
    if supplied:
        return supplied
    last = len(shots) - 1
    pool = [i for i in range(1, len(shots)) if shots[i].get("short_title")]
    used = {_shot_kind(shots[0])}
    picks = []
    for fraction in (.20, .53, .90):
        if not pool:
            break
        target = fraction * last
        best = min(pool, key=lambda i: abs(i-target) + (.9 if _shot_kind(shots[i]) in used else 0))
        if any(abs(best-i) < 2 for i in picks):
            continue
        pool.remove(best)
        used.add(_shot_kind(shots[best]))
        picks.append(best)
    return sorted(picks)


def _rush_font():
    if os.environ.get("DELTA_CUT_FONT"):
        return _font_path(True)
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Windows/Fonts"
    system = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for root in (local, system):
        if root.is_dir():
            for font in sorted(root.glob("DFGAMETYPECURVE-BOLD*.TTF")):
                return font
    return _font_path(True)


def _snap_keys(count, x, y):
    if count < 5:
        return [[0, 1, x, y, 1]]
    last = count - 1
    arrive = max(1, min(last - 2, round(count * .10)))
    leave = min(last - 1, max(arrive + 1, round(count * .83)))
    return [[0, 0, x-.045, y+.008, 1], [arrive, 1, x, y, 1],
            [leave, 1, x, y, 1], [last, 0, x+.030, y-.005, 1]]


def _rush_hit_ink(frame, size):
    """Print the impact at the sides of the picture, leaving the crosshair clear."""
    w, h = size
    if frame is None:
        return None
    # Design at print resolution and expand once; grain remains visible after platform encoding.
    sw, sh = max(8, w//2), max(8, h//2)
    photo = frame.convert("L").resize((sw, sh), Image.Resampling.BICUBIC)
    photo = ImageOps.autocontrast(photo, cutoff=1)
    paper = np.asarray(photo, dtype=np.float32)/255
    y, x = np.ogrid[:sh, :sw]
    u, v = x / max(1, sw-1), y / max(1, sh-1)
    flank = abs(u - .5) - .074 * (v - .5)
    mask = np.interp(flank, [.15,.20,.31,.37,.48], [0,0,.92,.72,0])
    mask *= np.interp(v, [.13,.27,.56,.72], [0,.85,.83,0])
    pattern = np.mod(.92*x+.59*y, max(3, sw*.008)) / max(3, sw*.008)
    strength = np.clip(paper * 1.25 - .12, 0, 1)
    mask *= np.where(pattern < .50 * strength, .91, .31) * strength
    tint = np.stack((238*paper+16, 80*paper+14, 42*paper+14), axis=2)
    rgba = np.dstack((np.clip(tint, 0, 255), np.clip(mask, 0, 1)*245)).astype(np.uint8)
    return Image.fromarray(rgba).resize(size, Image.Resampling.BILINEAR)


def _rush_flashplate(w, h):
    """Red squeegee edge and tapered underprint, cropped to the title's left edge."""
    image = _shade((w,h), 215)
    d = ImageDraw.Draw(image)
    d.polygon([(w*.018,h*.22), (w*.042,h*.22), (w*.025,h*.58), (w*.002,h*.58)],
              fill=(255,61,39,255))
    d.polygon([(w*.032,h*.62), (w*.26,h*.62), (w*.248,h*.682), (w*.025,h*.682)],
              fill=(244,62,41,250))
    return image


def _rush_visuals(shots, width, height, fps, title, image_event, type_event):
    def frames(seconds):
        return max(1, round(seconds * fps))

    first, total = shots[0], shots[-1]["end_frame"]
    start, first_end = first["start_frame"], first["end_frame"]
    # When the first action lands early, let it play clean, then stamp the title on its recoil.
    early = first["hit_frame"] - start < frames(.70)
    a = min(first["hit_frame"] + frames(.075), total-1) if early else start
    b = min(total if early else first_end, a + frames(.94 if early else 1.12))
    if b <= a:
        b = a + 1
    face = _rush_font()
    width_px, height_px = max(6,round(width*.52)), max(6,round(height*.55))
    image_event("rush-title-print.png", "片头 · 朱红套印", _rush_flashplate(width_px,height_px), a,b,
                _snap_keys(b-a, .288,.438))
    type_event(title, "片头 · 主标题", a,b,.058,.384,height*.226,width*.395,"#FFFBED",
               bold=True,face=face,animate=_snap_keys)
    type_event("三角洲行动", "片头 · 游戏名", a,b,.051,.515,height*.027,width*.100,"#161719",
               bold=True,face=face,animate=_snap_keys)

    # Reserve captions for the initial setup and the final escalation. They exit before each hit.
    candidates = [s for s in shots[1:] if s.get("chapter_title")]
    previous_end = b
    for shot in candidates if len(candidates) <= 2 else [candidates[0], candidates[-1]]:
        a = max(shot["start_frame"] + frames(.09), previous_end)
        end = min(shot["hit_frame"]-frames(.12), shot["end_frame"], a+frames(.84))
        if end-a >= frames(.36):
            cw, ch = max(6,round(width*.32)), max(6,round(height*.148))
            strip = _shade((cw,ch), 215)
            ImageDraw.Draw(strip).polygon([(cw*.05,ch*.22),(cw*.072,ch*.22),
                                           (cw*.059,ch*.77),(cw*.037,ch*.77)],fill=(252,64,40,255))
            image_event("rush-chapter.png","章节 · 切线",strip,a,end,_snap_keys(end-a,.189,.618))
            type_event(str(shot["chapter_title"]),"章节 · 动作",a,end,.061,.614,height*.058,
                       width*.26,"#FFF9EB",bold=True,face=face,animate=_snap_keys)
            previous_end = end

    transitions = []
    count = len(shots)
    targets = sorted({max(1, min(count-1, round(f*(count-1)))) for f in (.31,.76)}) if count > 1 else []
    for index in targets:
        shot, prev = shots[index], shots[index-1]
        cut = shot["start_frame"]
        a, b = max(prev["start_frame"],cut-frames(.055)), min(shot["end_frame"],cut+frames(.09))
        if (b-a < 4 or cut-prev["hit_frame"] < frames(.20)
                or shot["hit_frame"]-cut < frames(.18) or prev.get("out") is None):
            continue
        transitions.append(cut)

    # Choose just two separated hits. The original action supplies the flash of the actual shot.
    native_flash = any(word in str(first.get("note","")) for word in ("爆闪","全屏火光"))
    first_accent = min(2, count-1) if native_flash else 0
    for index in sorted({first_accent, count-1}):
        shot = shots[index]
        hit = shot["hit_frame"]
        a, b = max(shot["start_frame"],hit-frames(.025)), min(shot["end_frame"],hit+frames(.120))
        if b-a < 4 or not shot.get("src") or shot.get("in") is None:
            continue
        if index and hit-first["hit_frame"] < frames(1.3):
            continue
        when = shot.get("hit_src_time", shot["in"]+(hit-shot["start_frame"])*shot.get("speed",1)/fps)
        plate = _rush_hit_ink(_source_still(shot, when, width, height),(width,height))
        pivot = min(b-a-2,max(1,hit-a))
        keys = [[0,0,.49,.5,1], [pivot,1,.5,.5,1], [b-a-1,0,.517,.5,1]]
        image_event(f"rush-hit-{index:02}.png","动作 · 现场套色",plate,a,b,keys)
    return transitions


def make_visuals(shots, width, height, fps, title, assets, *, style="cinematic"):
    if not shots or width < 2 or height < 2 or fps <= 0:
        raise ValueError("Provide shots, a positive frame rate and a valid canvas.")
    if style not in ("cinematic", "rush"):
        raise ValueError(f"Unknown visual style: {style}")
    assets = Path(assets)
    assets.mkdir(parents=True, exist_ok=True)
    start, total = int(shots[0]["start_frame"]), int(shots[-1]["end_frame"])
    if any(s["end_frame"] <= s["start_frame"] for s in shots):
        raise ValueError("A shot has no frames.")
    images, texts, transitions = [], [], []
    written = set()
    title = str(title or "火线之间").strip() or "火线之间"

    def frames(seconds):
        return max(1, round(seconds * fps))

    def image_event(file, label, image, a, b, keys):
        if image is not None and b > a:
            if file not in written:
                image.save(assets / file, compress_level=2)
                written.add(file)
            images.append(dict(file=file, name=label, start=a, end=b, keys=keys))

    def type_event(value, label, a, b, left, cy, size, max_width, color, *, display=False, bold=False,
                   face=None, animate=None):
        face = str(face or _font_path(bold, display))
        size = max(1, round(size))
        font = _font(size, file=face)
        bounds = font.getbbox(value)
        measured = max(1, bounds[2]-bounds[0])
        if measured > max_width:
            size = max(1, int(size * max_width / measured))
            bounds = _font(size, file=face).getbbox(value)
            measured = bounds[2]-bounds[0]
        cx = left + measured / (2*width)
        keys = animate(b-a,cx,cy) if animate else _interval_keys(b-a, cx, cy, dx=.004, dy=.015 if display else .008)
        texts.append(dict(text=value,name=label,start=a,end=b,keys=keys,size=size,font_file=face,
                          color=color,bold=bold))

    authored_joins = any("join" in s for s in shots)
    if style == "rush":
        defaults = _rush_visuals(shots, width, height, fps, title, image_event, type_event)
        if not authored_joins:
            for shot in shots:
                if shot["start_frame"] in defaults and shot.get("src"):
                    shot.update(join="pre", join_frames=max(3, round(.20 * fps)))
        motion = build_transitions(shots, width, height, fps)
        return {"images": images, "texts": texts, "transitions": [s["cut"] for s in motion],
                "motion_transitions": motion}

    first_end = shots[0]["end_frame"]
    first_hit = shots[0]["hit_frame"]
    intro_frames = min(first_end-start, frames(2.18), max(frames(.48), first_hit-start-frames(.10)))
    intro_end = start + intro_frames
    # Large ZhongSong title against a soft local exposure; retain scene detail through the type.
    dim = (max(4, round(width*.57)), max(4, round(height*.42)))
    image_event("opening-exposure.png", "片头 · 局部压光", _shade(dim, 182), start, intro_end,
                _interval_keys(intro_frames, .186, .436))
    line_dim = max(2,round(width*.032)), max(2,round(height*.0033))
    rule = _line(*line_dim)
    image_event("copper-rule.png", "片头 · 铜色引线", rule, start, intro_end,
                _interval_keys(intro_frames, .075, .348, dx=.015))
    type_event("三角洲行动", "片头 · 游戏名", start, intro_end, .10, .348, height*.028,
               width*.26, GOLD, bold=True)
    type_event(title, "片头 · 主标题", start, intro_end, .053, .455, height*.153, width*.404,
               PAPER, display=True)

    chapters = _chapter_picks(shots)
    if len(shots) > 1 and not authored_joins:
        cuts = chapters or [max(1, len(shots)//2)]
        for order, i in enumerate(cuts):
            shot, prev = shots[i], shots[i-1]
            point = shot["start_frame"]
            if shot["hit_frame"] - point < frames(.28) or point - prev["hit_frame"] < frames(.24):
                continue
            a = max(prev["start_frame"], point-frames(.10))
            b = min(shot["end_frame"], point+frames(.16))
            if b-a < 5:
                continue
            image = None
            if prev.get("in") is not None and prev.get("out") is not None:
                when = max(prev["in"], prev["out"] - max(.06, prev.get("speed",1)/fps))
                image = _source_still(prev, when, width, height)
            kind = _shot_kind(shot)
            soft = kind == "smoke" and image is not None
            n = b-a
            pivot = min(n-2, max(1, point-a))
            if soft:
                sprite = _edge_echo(image, width, height)
                keys = [[0,0,.5,.5,1], [pivot,1,.5,.5,1], [n-1,0,.5,.5,1]]
                label = "转场 · 烟幕余像"
            else:
                vertical = kind == "heavy" or (kind == "other" and order % 2 == 1)
                sprite = _film_strip(image, width, height, vertical)
                if vertical:
                    keys = [[0,0,.5,1.27,1], [pivot,1,.5,.50,1], [n-1,0,.5,-.27,1]]
                    label = "转场 · 纵向跳格"
                else:
                    left_to_right = kind != "range"
                    x0, x1 = (-.28,1.28) if left_to_right else (1.28,-.28)
                    keys = [[0,0,x0,.5,1], [pivot,1,.50,.5,1], [n-1,0,x1,.5,1]]
                    label = "转场 · 横向甩切"
            image_event(f"transition-{i:02}.png", label, sprite, a, b, keys)
            transitions.append(point)

    for i in chapters:
        shot = shots[i]
        value = str(shot.get("chapter_title") or shot.get("short_title") or "").strip()
        a = max(shot["start_frame"]+frames(.17), intro_end)
        b = min(a+frames(1.52), shot["end_frame"], shot["hit_frame"]-frames(.18))
        if not value or b-a < frames(.48):
            continue
        dim = (max(4,round(width*.41)), max(4,round(height*.15)))
        image_event("chapter-exposure.png", "章节 · 柔边压光", _shade(dim, 205), a,b,
                    _interval_keys(b-a, .131,.642))
        image_event("copper-rule.png", "章节 · 铜色引线", rule, a,b,
                    _interval_keys(b-a,.076,.602, dx=.01))
        type_event(value,"章节 · "+value,a,b,.057,.647,height*.052,width*.30,PAPER,bold=True)

    # Keep the HUD centre and its score feed intact; reserve photochemical echoes for major beats.
    preferred = [i for i,s in enumerate(shots) if _shot_kind(s) in ("heavy","smoke","range")]
    picks = [preferred[j] for j in sorted({round(q*(len(preferred)-1)) for q in (0,.50,1)})] if preferred else []
    for i in picks:
        shot = shots[i]
        if not shot.get("src") or shot.get("in") is None:
            continue
        hit = shot["hit_frame"]
        a, b = max(shot["start_frame"], hit-frames(.028)), min(shot["end_frame"], hit+frames(.15))
        if b-a < 4:
            continue
        when = shot.get("hit_src_time", shot["in"]+(hit-shot["start_frame"])*shot.get("speed",1)/fps)
        photo = _source_still(shot, when, width, height)
        peak = min(b-a-2, max(1, hit-a))
        keys = [[0,0,.5,.5,1],[peak,1,.5,.5,1],[b-a-1,0,.5,.5,1]]
        image_event(f"action-{i:02}.png", "动作 · 光学余像", _edge_echo(photo,width,height), a, b, keys)

    end_start = max(shots[-1]["start_frame"], intro_end, shots[-1]["hit_frame"]+frames(.36), total-frames(1.02))
    if total-end_start >= frames(.40):
        dim = (max(4,round(width*.34)), max(4,round(height*.16)))
        image_event("end-exposure.png","片尾 · 柔边压光",_shade(dim,174),end_start,total,
                    _interval_keys(total-end_start,.129,.630))
        type_event(title,"片尾 · 片名",end_start,total,.061,.636,height*.058,width*.26,PAPER,display=True)
    motion = build_transitions(shots, width, height, fps) if authored_joins else []
    return {"images":images, "texts":texts, "transitions":transitions + [s["cut"] for s in motion],
            "motion_transitions":motion}


def _expr(keys, column, frame_var):
    # Interpolate keyframes and clamp both tails exactly as the editable timeline does.
    points = [(k[0], k[column]) for k in keys]
    result = f"{points[-1][1]:.8g}"
    for (a, va), (b, vb) in reversed(list(zip(points[:-1], points[1:]))):
        part = f"{va:.8g}" if va == vb else f"({va:.8g}+({vb-va:.8g})*({frame_var}-{a})/{b-a})"
        result = f"if(lt({frame_var},{b}),{part},{result})"
    return result


def _opacity(keys):
    values = [k[1] for k in keys]
    peak = max(values)
    first = values.index(peak)
    last = len(values) - 1 - list(reversed(values)).index(peak)
    if (not first or (first == 1 and values[0] == 0)) and (last == len(values)-1 or
            (last == len(values)-2 and values[-1] == 0)) and all(v == peak for v in values[first:last+1]):
        parts = []
        if peak != 1:
            parts += [f"colorchannelmixer=aa={peak:.8g}"]
        if first:
            parts += [f"fade=t=in:s={keys[0][0]}:n={keys[first][0]-keys[0][0]}:alpha=1"]
        if last < len(values)-1:
            parts += [f"fade=t=out:s={keys[last][0]}:n={keys[-1][0]-keys[last][0]}:alpha=1"]
        return parts
    return ["format=gbrap", "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='alpha(X,Y)*" + _expr(keys, 1, "N") + "'"]


def _text_png(event, dest):
    font = _font(event["size"], event["bold"], event.get("font_file"))
    box = font.getbbox(event["text"])
    w, h = max(1, box[2]-box[0]), max(1, box[3]-box[1])
    # Two transparent pixels on all sides protect antialiasing and preserve the centre.
    im = Image.new("RGBA", (w + 4, h + 4))
    ImageDraw.Draw(im).text((2-box[0], 2-box[1]), event["text"], font=font, fill=event["color"])
    im.save(dest)


def render_visual(base_mp4, output_mp4, visuals, assets, width, height, fps, *, ffmpeg=None):
    """Overlay a manifest onto a CFR master, preserving any existing audio stream."""
    ffmpeg = str(ffmpeg or imageio_ffmpeg.get_ffmpeg_exe())
    assets, base, output = Path(assets), Path(base_mp4), Path(output_mp4)
    output.parent.mkdir(parents=True, exist_ok=True)
    if base.resolve() == output.resolve():
        raise ValueError("The rendered output must differ from the base video.")
    with tempfile.TemporaryDirectory(prefix="publish-graphics-", dir=output.parent) as tmp:
        tmp = Path(tmp)
        events = [(event, assets / event["file"]) for event in visuals["images"]]
        for idx, event in enumerate(visuals["texts"]):
            path = tmp / f"text-{idx}.png"
            _text_png(event, path)
            events.append((event, path))
        args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-filter_complex_threads", "3", "-i", str(base)]
        base_filters = [f"fps={fps}", "setsar=1", "setpts=PTS-STARTPTS"]
        camera = camera_filter(visuals, width, height, fps)
        if camera:
            base_filters.append(camera)
        motion = visuals.get("motion_transitions", [])
        base_label = "camera" if motion else "v0"
        graph = ["[0:v]" + ",".join(base_filters) + f"[{base_label}]"]
        if motion:
            append_transition_filters(args, graph, motion, width, height, fps,
                                      base_label=base_label, output_label="v0", first_input=1)
        for idx, (event, path) in enumerate(events, 1):
            args += ["-framerate", str(fps), "-threads", "1", "-i", str(path)]
            start, end = event["start"], event["end"]
            count = end - start
            keys = event["keys"]
            chain = [f"loop=loop={count-1}:size=1:start=0", f"setpts=N/({fps}*TB)", "format=rgba"]
            with Image.open(path) as im:
                dim = im.size
            if any(k[4] != 1 for k in keys):
                factor = _expr(keys, 4, "n")
                chain += [f"scale=w='max(1,round({dim[0]}*({factor})))':h='max(1,round({dim[1]}*({factor})))':eval=frame"]
            chain += _opacity(keys)
            chain += ["format=yuva420p", f"setpts=PTS+{start}/({fps}*TB)"]
            graph.append(f"[{idx + len(motion)}:v]" + ",".join(chain) + f"[g{idx}]")
            # overlay's n starts at one, unlike setpts N and the authored keyframes.
            frame = f"(n-1-{start})"
            x, y = _expr(keys, 2, frame), _expr(keys, 3, frame)
            graph.append(f"[v{idx-1}][g{idx}]overlay=x='{width}*({x})-w/2':y='{height}*({y})-h/2':"
                         f"enable='gte(n,{start})*lt(n,{end})':eof_action=pass:repeatlast=0[v{idx}]")
        # Store long expressions outside the process command line on Windows.
        graph_file = tmp / "graph.txt"
        graph_file.write_text(";\n".join(graph), encoding="ascii")
        args += ["-/filter_complex", str(graph_file), "-map", f"[v{len(events)}]", "-map", "0:a?",
                 "-c:a", "copy", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
        dest = tmp / "rendered.mp4"
        failures = []
        for encoder in (["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "18", "-b:v", "0"],
                        ["-c:v", "libx264", "-threads", "6", "-preset", "veryfast", "-crf", "18"]):
            result = subprocess.run(args + encoder + [str(dest)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if result.returncode == 0:
                os.replace(dest, output)
                return output
            failures.append(result.stderr.decode("utf-8", "replace")[-2200:])
        raise RuntimeError("Could not composite the publication graphics.\n" + "\n".join(failures))

