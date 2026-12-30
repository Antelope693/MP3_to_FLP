"""Read-only checks for the FL 2025 project layout seen in this workflow."""

import argparse
import json
import struct
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

HEADER = struct.Struct("<4sIHHH4sI")
CLIP = struct.Struct("<20I")
NOTE = struct.Struct("<IHHIHH8B")
TEMPO = 0x40000005


def number(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("FLP 事件被截断")
    return int.from_bytes(data, "little")


def length(stream, tag):
    if tag < 192:
        return 1 << (tag // 64)
    result = 0
    for shift in range(0, 35, 7):
        value = number(stream, 1)
        result |= (value & 127) << shift
        if value < 128:
            return result
    raise ValueError("不支持的事件长度")


def units(size, width):
    if size % width:
        raise ValueError(f"不支持的记录布局，{size} 字节无法按 {width} 字节分组")
    return range(size // width)


@dataclass
class Layout:
    ppq: int
    channels: int
    version: str = ""
    milli_bpm: int = 0
    patterns: dict = field(default_factory=dict)
    clips: Counter = field(default_factory=Counter)
    markers: list = field(default_factory=list)
    marker_labels: list = field(default_factory=list)
    notes: int = 0
    slides: int = 0
    tempo_links: int = 0
    tempo_initializers: int = 0
    automation_blocks: int = 0
    playlists: int = 0

    def summary(self, names=False):
        data = {
            "fl_version": self.version, "base_bpm": self.milli_bpm / 1000, "ppq": self.ppq,
            "channels": self.channels, "patterns": len(self.patterns),
            "playlist_pattern_clips": self.clips.total(), "markers": len(self.markers),
            "note_events": self.notes, "slide_events": self.slides,
            "tempo_links_detected": self.tempo_links,
            "tempo_initializers_detected": self.tempo_initializers,
            "automation_blocks_all_targets": self.automation_blocks,
        }
        if names:
            data["pattern_names"] = self.patterns
        return data

    def differences(self, other):
        # Mixer and performance edits may legitimately change channel and note counts.
        fields = ("ppq", "milli_bpm", "patterns", "clips", "markers", "marker_labels",
                  "tempo_links", "tempo_initializers")
        return [k for k in fields if getattr(self, k) != getattr(other, k)]


def read_layout(path: Path) -> Layout:
    size = path.stat().st_size
    with path.open("rb") as stream:
        if size < HEADER.size:
            raise ValueError("文件太短")
        magic, n, kind, channels, ppq, block, payload = HEADER.unpack(stream.read(HEADER.size))
        if (magic, n, kind, block) != (b"FLhd", 6, 0, b"FLdt") or not ppq:
            raise ValueError("仅支持已验证布局的原生 FLP 工程")
        if HEADER.size + payload != size:
            raise ValueError("FLP 数据块长度与文件大小不一致")
        data = Layout(ppq, channels)
        pid = None
        while stream.tell() < size:
            tag = number(stream, 1)
            count = length(stream, tag)
            end = stream.tell() + count
            if end > size:
                raise ValueError("FLP 事件越过文件末尾")
            if tag in (193, 199, 205):
                if count > 65536:
                    raise ValueError("名称字段过长，无法确认此布局")
                text = stream.read(count).decode("ascii" if tag == 199 else "utf-16-le").rstrip("\0")
                if tag == 199:
                    data.version = text
                    if not text.startswith(("24.2.", "25.1.")):
                        raise ValueError("未验证此 FL 版本，请在 FL 中人工核对")
                elif tag == 193:
                    if pid is None:
                        raise ValueError("找不到 Pattern 编号")
                    data.patterns[pid] = text
                else:
                    data.marker_labels.append(text)
            elif tag == 65:
                pid = number(stream, count)
                data.patterns.setdefault(pid, "")
            elif tag == 156:
                data.milli_bpm = number(stream, count)
            elif tag == 148:
                data.markers.append(number(stream, count))
            elif tag == 224:
                for _ in units(count, NOTE.size):
                    flags = NOTE.unpack(stream.read(NOTE.size))[1]
                    if flags & 8:
                        data.slides += 1
                    else:
                        data.notes += 1
            elif tag == 233:
                data.playlists += 1
                for _ in units(count, CLIP.size):
                    row = CLIP.unpack(stream.read(CLIP.size))
                    base, ref = row[1] & 0xffff, row[1] >> 16
                    if base != 20480:
                        raise ValueError("无法确认播放列表记录的格式")
                    if ref > base:
                        data.clips[ref-base, row[3], row[0], row[2], row[6], row[7]] += 1
            elif tag in (216, 227):
                width, offset = (12, 4) if tag == 216 else (20, 8)
                for _ in units(count, width):
                    if struct.unpack_from("<I", stream.read(width), offset)[0] == TEMPO:
                        if tag == 216:
                            data.tempo_initializers += 1
                        else:
                            data.tempo_links += 1
            elif tag == 234:
                data.automation_blocks += 1
            # Never load samples, instantiate plug-ins or change project data.
            stream.seek(end)
        if not data.version or not data.milli_bpm or data.playlists != 1:
            raise ValueError("仅支持具有单个播放列表、明确版本和基础速度的工程")
        if any(clip[0] not in data.patterns for clip in data.clips):
            raise ValueError("播放列表含未识别的 Pattern 引用")
        return data


def main():
    p = argparse.ArgumentParser(description="只读检查工程结构，不能替代 FL 实际打开和播放。")
    p.add_argument("project", type=Path)
    p.add_argument("--against", type=Path, help="对照已有工程的 Pattern 布局、标记和时基")
    p.add_argument("--names", action="store_true", help="显示 Pattern 名称，默认隐藏")
    p.add_argument("--bpm", type=float, help="期望的基础速度，不验证整曲速度恒定")
    p.add_argument("--ppq", type=int)
    args = p.parse_args()
    try:
        value = read_layout(args.project)
        issues = value.differences(read_layout(args.against)) if args.against else []
    except (OSError, ValueError, struct.error) as exc:
        p.error(str(exc))
    if args.bpm is not None and value.milli_bpm / 1000 != args.bpm:
        issues.append("expected_base_bpm")
    if args.ppq is not None and args.ppq != value.ppq:
        issues.append("expected_ppq")
    print(json.dumps({**value.summary(args.names), "differences": issues},
                     ensure_ascii=False, indent=2))
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
