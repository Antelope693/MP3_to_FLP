"""Stream two equally formatted integer PCM WAV renders without alignment or gain changes."""

import argparse
import json
import math
import struct
import wave
from pathlib import Path


def samples(buf, width):
    if width == 1:
        return (n - 128 for n in buf)
    if width == 3:
        # Sign extend the top 16 bits while keeping the low byte unsigned.
        return (lo + (hi << 8) for lo, hi in struct.iter_unpack("<Bh", buf))
    return (n for n, in struct.iter_unpack({2: "<h", 4: "<i"}[width], buf))


def compare(before: Path, after: Path):
    with wave.open(str(before), "rb") as a, wave.open(str(after), "rb") as b:
        if a.getparams()[:3] != b.getparams()[:3]:
            raise ValueError("声道数、位深或采样率不一致，请用相同设置重新导出")
        channels, width, rate = a.getparams()[:3]
        if width not in (1, 2, 3, 4) or not rate:
            raise ValueError("需要整数 PCM WAV")
        frames = (a.getnframes(), b.getnframes())
        if not min(frames):
            raise ValueError("导出文件为空")
        result = dict(sample_rate=rate, channels=channels, bit_depth=8*width, frames=frames)
        if frames[0] != frames[1]:
            return dict(**result, status="length_mismatch", delta_frames=frames[1]-frames[0])
        power = noise = peak = 0
        first = worst = None
        for start in range(0, frames[0], 32768):
            count = min(32768, frames[0]-start)
            x, y = a.readframes(count), b.readframes(count)
            if len(x) != count * channels * width or len(x) != len(y):
                raise ValueError("音频数据被截断")
            if x == y:
                power += sum(i*i for i in samples(x, width))
                continue
            for i, (left, right) in enumerate(zip(samples(x, width), samples(y, width))):
                power += left*left
                diff = abs(left-right)
                noise += diff*diff
                if diff > peak:
                    peak, worst = diff, start + i // channels
                    if first is None:
                        first = worst
    status = "identical" if not noise else "changed" if power else "silent_reference"
    return dict(**result, status=status, first_different_frame=first, worst_frame=worst,
                worst_s=worst/rate if worst is not None else None,
                max_difference_lsb=peak,
                relative_rms_db=10 * math.log10(noise/power) if noise and power else None)


def main():
    p = argparse.ArgumentParser(description="比较两次同设置的整曲 PCM WAV 渲染，不修改、不平移、不匹配响度。")
    p.add_argument("before", type=Path)
    p.add_argument("after", type=Path)
    limit = p.add_mutually_exclusive_group()
    limit.add_argument("--exact", action="store_true", help="任一样本值不同即返回 1")
    limit.add_argument("--max-relative-db", type=float, help="指定允许的差值相对参考 RMS 上限")
    args = p.parse_args()
    if args.max_relative_db is not None and not math.isfinite(args.max_relative_db):
        p.error("阈值应为有限 dB 数值")
    try:
        result = compare(args.before, args.after)
    except (ValueError, OSError, EOFError, wave.Error, struct.error) as exc:
        p.error(f"无法比较。请提供同设置的整数 PCM WAV。{exc}")
    print(json.dumps(result, indent=2))
    if result["status"] == "identical":
        return 0
    if args.exact or result["status"] in ("length_mismatch", "silent_reference"):
        return 1
    return int(args.max_relative_db is not None and result["relative_rms_db"] > args.max_relative_db)


if __name__ == "__main__":
    raise SystemExit(main())
