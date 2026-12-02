"""Small, centered gameplay moves shared by the MP4 and Jianying timeline."""


def build_camera(shots, fps, *, style="cinematic"):
    moves = []
    for index, shot in enumerate(shots):
        mode = shot.get("camera_move")
        if mode is None or mode == "none":
            continue
        if mode not in ("impact", "focus"):
            raise ValueError(f"第 {index + 1} 段 camera_move 需要是 impact、focus 或 none")
        start, end = shot["start_frame"], shot["end_frame"]
        last = end - start - 1
        hit = shot["hit_frame"] - start
        # Near a cut there is too little time to stage and release the move cleanly.
        if min(hit, last - hit) < max(3, round(.12 * fps)):
            continue
        if mode == "focus":
            approach, release, peak = .56, .47, 1.075
        else:
            approach, release, peak = .13, .32, 1.055
            if style == "rush":
                approach, release, peak = .095, .23, 1.085
        begin = max(0, hit - round(approach * fps))
        finish = min(last, hit + round(release * fps))
        # Endpoints with intermediate knots approximate ease-in/ease-out on both renderers.
        anchors = {0: 1.0, last: 1.0, begin: 1.0, finish: 1.0}
        for a, b, z0, z1 in ((begin, hit, 1.0, peak), (hit, finish, peak, 1.0)):
            for frac in (.25, .5, .75, 1.0):
                frame = round(a + (b - a) * frac)
                t = (frame - a) / max(1, b - a)
                ease = t * t * (3 - 2 * t)
                anchors[frame] = round(z0 + (z1 - z0) * ease, 7)
        moves.append({"shot_index": index, "start": start, "end": end, "keys": sorted(anchors.items())})
    return moves


def camera_filter(visuals, width, height, fps):
    """Piecewise linear ramps expressed on global output frames; centered on the reticle."""
    ramps = []
    for move in visuals.get("camera", []):
        for (a, za), (b, zb) in zip(move["keys"], move["keys"][1:]):
            if za == zb:
                continue
            first = move["start"] + a
            ramps.append(f"({zb-za:.8f})*clip((on-{first})/{b-a},0,1)")
    if not ramps:
        return None
    zoom = "round(1000000*(1+" + "+".join(ramps) + "))/1000000"
    return (f"zoompan=z='{zoom}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2':"
            f"d=1:s={width}x{height}:fps={fps}")
