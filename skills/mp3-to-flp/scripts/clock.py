"""Place supplied performance events on a fixed clock. No audio analysis or FLP editing."""

import argparse
import csv
import io
import re
import struct
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

FIELDS = "id kind part channel start_s end_s key velocity label".split()
EXTRA = ("project_start_s project_end_s start_tick end_tick duration_tick "
         "start_error_ms end_error_ms").split()


def seconds(value: str) -> Fraction:
    if not re.fullmatch(r"-?\d{1,12}(?:\.\d{1,12})?", value):
        raise ValueError(f"应为十进制数，收到 {value!r}")
    return Fraction(value)


def nearest(num: Fraction) -> int:
    """Nonnegative values, halves round up."""
    return (2 * num.numerator + num.denominator) // (2 * num.denominator)


def integer(value: str, name: str, low: int, high: int) -> int:
    if not value.isdecimal() or not low <= int(value) <= high:
        raise ValueError(f"{name} 应为 {low} 至 {high} 的整数")
    return int(value)


@dataclass(frozen=True)
class Clock:
    bpm: Fraction
    ppq: int
    pad: Fraction

    def __post_init__(self):
        if self.bpm <= 0 or not 1 <= self.ppq <= 32767 or self.pad < 0:
            raise ValueError("BPM 需大于零，PPQ 取 1 至 32767，预留秒数不能为负")

    @property
    def rate(self):
        return self.bpm * self.ppq / 60

    def place(self, value: str):
        t = seconds(value) + self.pad
        if t < 0:
            raise ValueError("事件早于工程零点，请检查预留秒数")
        tick = nearest(t * self.rate)
        error = (tick / self.rate - t) * 1000
        return f"{float(t):.12f}".rstrip("0").rstrip("."), tick, f"{float(error):.6f}"


def convert(source, clock: Clock):
    reader = csv.DictReader(source, strict=True)
    if reader.fieldnames != FIELDS:
        raise ValueError("请保留模板的列名和顺序 " + ",".join(FIELDS))
    seen = set()
    result = []
    for row in reader:
        try:
            if None in row or None in row.values():
                raise ValueError("列数有误")
            item = {k: v.strip() for k, v in row.items()}
            ident, kind = item["id"], item["kind"]
            if not ident or ident in seen:
                raise ValueError("id 为空或重复")
            seen.add(ident)
            if kind not in ("cue", "span", "note"):
                raise ValueError("kind 应为 cue、span 或 note")
            if kind == "note":
                if not item["part"]:
                    raise ValueError("音符缺少声部名")
                for field, low, high in (("channel", 1, 16), ("key", 0, 127), ("velocity", 1, 127)):
                    item[field] = integer(item[field], field, low, high)
            elif any(item[key] for key in ("channel", "key", "velocity")):
                raise ValueError("cue 或 span 不能包含 MIDI 通道、键位或力度")
            item["project_start_s"], start, item["start_error_ms"] = clock.place(item["start_s"])
            item["start_tick"] = start
            if kind == "cue":
                if item["end_s"]:
                    raise ValueError("cue 只有起点，区间请用 span")
            else:
                item["project_end_s"], end, item["end_error_ms"] = clock.place(item["end_s"])
                if seconds(item["end_s"]) <= seconds(item["start_s"]):
                    raise ValueError("结束时间必须晚于起点")
                if end <= start:
                    raise ValueError("时长量化后为零，请提高 PPQ 或核对时间")
                item.update(end_tick=end, duration_tick=end-start)
            result.append(item)
        except ValueError as exc:
            raise ValueError(f"CSV 第 {reader.line_num} 行，{exc}") from exc
    if not result:
        raise ValueError("时间表还没有事件")
    return result


def vlq(value: int) -> bytes:
    if not 0 <= value <= 0x0FFFFFFF:
        raise ValueError("MIDI 时间间隔超出范围")
    buf = [value & 127]
    value >>= 7
    while value:
        buf.append(128 | (value & 127))
        value >>= 7
    return bytes(reversed(buf))


def track(data: bytes) -> bytes:
    data += b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(data)) + data


def make_midi(rows, clock: Clock) -> bytes:
    """Type 1. One track per MIDI channel. No implicit notes, programs or articulations."""
    tempo = nearest(Fraction(60_000_000) / clock.bpm)
    if not 1 <= tempo <= 0xFFFFFF:
        raise ValueError("目标速度超出 MIDI 速度字段的范围")
    tracks = [track(b"\x00\xff\x51\x03" + tempo.to_bytes(3, "big"))]
    notes = [x for x in rows if x["kind"] == "note"]
    if not notes:
        raise ValueError("没有 note 行可导出 MIDI，请只生成时间表")
    for channel in sorted({x["channel"] for x in notes}):
        part = [x for x in notes if x["channel"] == channel]
        if len({x["part"] for x in part}) != 1:
            raise ValueError(f"通道 {channel} 对应多个声部，请把不同声部分到不同通道")
        name = part[0]["part"].encode("utf-8")
        body = bytearray(b"\x00\xff\x03" + vlq(len(name)) + name)
        events = []
        ends = {}
        for item in sorted(part, key=lambda x: x["start_tick"]):
            key, onset, end = item["key"], item["start_tick"], item["end_tick"]
            if onset < ends.get(key, 0):
                raise ValueError(f"{item['id']} 同通道同键重叠，请分通道或检查释放时刻")
            ends[key] = end
            events.append((onset, 0x90, key, item["velocity"]))
            events.append((end, 0x80, key, 0))
        prev = 0
        # Note-off must precede note-on on the same tick, including a repeated key.
        for tick, status, key, value in sorted(events):
            body.extend(vlq(tick - prev))
            body.extend((status + channel - 1, key, value))
            prev = tick
        tracks.append(track(bytes(body)))
    return struct.pack(">4sIHHH", b"MThd", 6, 1, len(tracks), clock.ppq) + b"".join(tracks)


def write_outputs(rows, clock: Clock, output: Path, midi: Path | None) -> None:
    if midi and midi.resolve() == output.resolve():
        raise ValueError("CSV 和 MIDI 须使用不同路径")
    table = io.StringIO(newline="")
    writer = csv.DictWriter(table, fieldnames=FIELDS + EXTRA, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    files = [(output, table.getvalue().encode("utf-8-sig"))]
    if midi:
        files.append((midi, make_midi(rows, clock)))
    for path, _ in files:
        if path.exists() or path.is_symlink() or not path.parent.is_dir():
            raise ValueError(f"请使用已存在目录中的新文件名 {path}")
    for path, data in files:
        with path.open("xb") as stream:
            stream.write(data)


def main():
    parser = argparse.ArgumentParser(description="按绝对秒数映射固定 BPM 的 tick，可导出用户提供的 note 行。")
    parser.add_argument("csv", type=Path, help="UTF-8 事件表")
    parser.add_argument("--bpm", required=True, help="目标四分音符 BPM")
    parser.add_argument("--ppq", type=int, required=True, help="每四分音符的 tick 数")
    parser.add_argument("--pad", default="0", help="源音频之前保留的秒数，默认 0")
    parser.add_argument("--out", required=True, type=Path, help="新 CSV 文件")
    parser.add_argument("--midi", type=Path, help="可选的新 MIDI 文件，包含普通音符")
    args = parser.parse_args()
    try:
        clock = Clock(seconds(args.bpm), args.ppq, seconds(args.pad))
        with args.csv.open("r", encoding="utf-8-sig", newline="") as source:
            rows = convert(source, clock)
        write_outputs(rows, clock, args.out, args.midi)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    errors = [abs(float(x[k])) for x in rows for k in ("start_error_ms", "end_error_ms") if k in x]
    print(f"{len(rows)} 条事件，{sum(x['kind']=='note' for x in rows)} 个音符，"
          f"最大取整误差 {max(errors):.6f} ms。")


if __name__ == "__main__":
    main()
