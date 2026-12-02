"""把指定时间点的 HUD 区域裁出来竖着拼成一张图，用来肉眼确认击杀提示。

用法：python hud_strip.py <录像> <out.png> <t1,t2,...> [bottom|feed|full] [宽度]
"""
import argparse
import subprocess
import io
from pathlib import Path

import imageio_ffmpeg
from PIL import Image

FF = imageio_ffmpeg.get_ffmpeg_exe()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("times", help="以逗号分隔的原片秒数")
    parser.add_argument("region", nargs="?", default="bottom", choices=["bottom", "feed", "full"])
    parser.add_argument("width", nargs="?", default=1200, type=int)
    args = parser.parse_args()
    src = args.source.resolve(strict=True)
    times = [float(x) for x in args.times.split(",") if x.strip()]

    tiles = []
    for t in times:
        data = subprocess.check_output([FF, "-v", "error", "-nostdin", "-ss", f"{t:.4f}",
                                        "-i", str(src), "-frames:v", "1", "-f", "image2pipe",
                                        "-c:v", "png", "-"])
        if not data:
            continue
        with Image.open(io.BytesIO(data)) as frame:
            im = frame.convert("RGB")
        W, H = im.size
        if args.region == "bottom":
            box = (int(W * 0.18), int(H * 0.60), int(W * 0.82), int(H * 0.86))
        elif args.region == "feed":
            box = (int(W * 0.18), int(H * 0.62), int(W * 0.82), int(H * 0.78))
        else:
            box = (0, 0, W, H)
        tile = im.crop(box)
        ratio = args.width / tile.width
        tile = tile.resize((args.width, max(1, int(tile.height * ratio))), Image.LANCZOS)
        tiles.append((t, tile))
        print(f"  t={t:.1f}s tile={tile.size}")

    if not tiles:
        parser.error("这些时间点没有可解码画面")
    gap = 6
    total_h = sum(t.height for _, t in tiles) + gap * (len(tiles) - 1)
    canvas = Image.new("RGB", (tiles[0][1].width, total_h), (20, 20, 20))
    y = 0
    for t, tile in tiles:
        canvas.paste(tile, (0, y))
        y += tile.height + gap
    args.output.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(args.output)
    print(f"saved {args.output}  ({canvas.width}x{canvas.height})")
    print("顺序（从上到下）: " + ", ".join(f"{t:.1f}s" for t, _ in tiles))


if __name__ == "__main__":
    main()
