"""No downloads, plug-ins, project files or song recordings needed."""

import csv
import io
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from fractions import Fraction

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/mp3-to-flp"
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))

import clock
import compare
import flp
import start


def command(tool, *args):
    return subprocess.run([sys.executable, "-B", SCRIPTS / tool, *args],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)


class Workspace(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_documented_example(self):
        project = self.root / "一首 新歌"
        run = command("start.py", project)
        self.assertEqual(run.returncode, 0, run.stderr)
        for name in ("source", "work", "renders", "delivery"):
            self.assertTrue((project / name).is_dir())
        table = project / "work/test.csv"
        midi = project / "work/test.mid"
        run = command("clock.py", SKILL / "assets/example.csv", "--bpm", "76", "--ppq", "960",
                      "--pad", "1.10", "--out", table, "--midi", midi)
        self.assertEqual(run.returncode, 0, run.stderr)
        with table.open(encoding="utf-8-sig", newline="") as handle:
            rows = {r["id"]: r for r in csv.DictReader(handle)}
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows["hit-a"]["start_tick"], "1520")
        self.assertEqual(rows["hit-a"]["duration_tick"], "608")
        self.assertEqual(rows["hit-b"]["start_tick"], "2128")
        self.assertEqual(rows["hit-b"]["end_tick"], "2432")
        self.assertEqual(rows["in"]["end_tick"], "")
        data = midi.read_bytes()
        self.assertEqual(struct.unpack(">4sIHHH", data[:14]), (b"MThd", 6, 1, 2, 960))
        self.assertEqual(data.count(b"MTrk"), 2)
        self.assertIn(b"\x80\x3c\x00\x00\x90\x3c\x3c", data)
        self.assertTrue(data.endswith(b"\x00\xff\x2f\x00"))

    def test_init_is_non_destructive(self):
        existing = self.root / "session.md"
        existing.write_bytes(b"unchanged")
        with self.assertRaises(FileExistsError):
            start.create(self.root)
        self.assertEqual(existing.read_bytes(), b"unchanged")

    def test_clock_does_not_replace_files(self):
        with (SKILL / "assets/example.csv").open(encoding="utf-8") as source:
            rows = clock.convert(source, CLOCK)
        a, b = self.root / "new.csv", self.root / "occupied.mid"
        b.write_bytes(b"keep")
        with self.assertRaises(ValueError):
            clock.write_outputs(rows, CLOCK, a, b)
        self.assertFalse(a.exists())
        self.assertEqual(b.read_bytes(), b"keep")
        with self.assertRaises(ValueError):
            clock.write_outputs(rows, CLOCK, a, a)


CLOCK = clock.Clock(Fraction(76), 960, Fraction("1.10"))


def table(*lines, grid=CLOCK):
    return clock.convert(io.StringIO(",".join(clock.FIELDS) + "\n" + "\n".join(lines)), grid)


class Timing(unittest.TestCase):
    def test_boundaries_and_negative_pickup(self):
        rows = table("a,cue,,,-1.10,,,,", "b,span,,,0.12,1.30,,,")
        self.assertEqual(rows[0]["start_tick"], 0)
        self.assertEqual(rows[1]["duration_tick"], 1434)
        # Rounding the duration independently would yield 1435 ticks.
        self.assertEqual(clock.nearest(Fraction("1.18") * CLOCK.rate), 1435)
        self.assertLess(abs(float(rows[1]["end_error_ms"])), 0.412)

    def test_unrelated_tempo_does_not_drift(self):
        grid = clock.Clock(Fraction("127.5"), 480, Fraction(0))
        for s in ("0.001", "0.193", "1.009", "899.987321"):
            _, tick, _ = grid.place(s)
            self.assertLessEqual(abs(tick - Fraction(s) * grid.rate), Fraction(1, 2))
        self.assertEqual(clock.nearest(Fraction("4.5")), 5)

    def test_invalid_rows(self):
        for row in ("a,cue,,,-2,,,,", "a,span,,,2,1,,,", "a,span,,,1,1.00001,,,",
                    "a,note,X,0,1,2,60,80,", "a,note,X,1,1,2,128,80,",
                    "a,note,X,1,1,2,60,0,", "a,cue,,,0,1,,,", "a,cue,,,NaN,,,,",
                    "a,wrong,,,0,,,,", "a,cue,,,1,,", ",cue,,,1,,,,"):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "第 2 行"):
                table(row)
        with self.assertRaisesRegex(ValueError, "第 3 行"):
            table("a,cue,,,1,,,,", "a,cue,,,2,,,,")
        with self.assertRaises(ValueError):
            table()

    def test_midi_validation(self):
        with self.assertRaises(ValueError):
            clock.make_midi(table("a,cue,,,0,,,,"), CLOCK)
        for row in ("b,note,X,1,1.51,3,45,80,", "b,note,Y,1,2,3,46,80,"):
            with self.assertRaises(ValueError):
                clock.make_midi(table("a,note,X,1,1,2,45,70,", row), CLOCK)
        rows = table("a,note,X,1,2,3,60,65,", "b,note,Y,2,2,3,60,65,")
        self.assertEqual(clock.make_midi(rows, CLOCK).count(b"MTrk"), 3)

    def test_vlq(self):
        self.assertEqual(clock.vlq(127), b"\x7f")
        self.assertEqual(clock.vlq(128), b"\x81\x00")
        self.assertEqual(clock.vlq(0x0fffffff), b"\xff\xff\xff\x7f")
        with self.assertRaises(ValueError):
            clock.vlq(1 << 28)


class Renders(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def make(self, name, values, width=3, rate=48000):
        path = self.root / name
        with wave.open(str(path), "wb") as stream:
            stream.setparams((2, width, rate, 0, "NONE", "not compressed"))
            stream.writeframes(b"".join((v + (128 if width == 1 else 0))
                                       .to_bytes(width, "little", signed=width != 1) for v in values))
        return path

    def test_pcm_widths(self):
        for width in (1, 2, 3, 4):
            with self.subTest(width=width):
                a = self.make("a.wav", [-90, 20, -1, 0], width)
                b = self.make("b.wav", [-90, 20, 1, 0], width)
                r = compare.compare(a, b)
                self.assertEqual(r["first_different_frame"], 1)
                self.assertEqual(r["max_difference_lsb"], 2)
                self.assertAlmostEqual(r["relative_rms_db"], 10*math.log10(4/8501))
                self.assertEqual(compare.compare(a, a)["status"], "identical")

    def test_difference_after_first_block(self):
        values = [0, 1] * 33000
        a = self.make("a.wav", values)
        values[-1] = 2
        b = self.make("b.wav", values)
        r = compare.compare(a, b)
        self.assertEqual(r["worst_frame"], 32999)
        self.assertAlmostEqual(r["relative_rms_db"], 10*math.log10(1/33000))

    def test_mismatch_and_limits(self):
        a = self.make("a.wav", [0, 0])
        b = self.make("b.wav", [110, 0])
        c = self.make("c.wav", [111, 0])
        d = self.make("d.wav", [0, 0, 0, 0])
        e = self.make("e.wav", [0, 0], rate=44100)
        self.assertEqual(compare.compare(a, b)["status"], "silent_reference")
        self.assertEqual(compare.compare(a, d)["status"], "length_mismatch")
        with self.assertRaises(ValueError):
            compare.compare(a, e)
        for extra, rc in ((["--exact"], 1), (["--max-relative-db", "-30"], 0),
                          (["--max-relative-db", "-60"], 1), ([], 0)):
            self.assertEqual(command("compare.py", b, c, *extra).returncode, rc)


class ProjectChecks(unittest.TestCase):
    """Minimal in-memory records, not a playable project or a real FL template."""

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def project(self, name, *, onset=0, controls=False, version=b"25.1.4", note_flags=0):
        def blob(tag, data):
            return bytes([tag, len(data)]) + data

        data = blob(199, version + b"\0") + struct.pack("<BI", 156, 76000)
        data += struct.pack("<BH", 65, 1) + blob(193, "Test\0".encode("utf-16-le"))
        data += blob(224, struct.pack("<IHH", 0, note_flags, 0) + bytes(16))
        data += blob(233, struct.pack("<4I", onset, 20481 << 16 | 20480, 720, 499) + bytes(64))
        if controls:
            data += blob(227, struct.pack("<5I", 0, 2, 0x40000005, 0, 0))
            data += blob(216, struct.pack("<3I", 0, 0x40000005, 76000))
        path = self.root / name
        path.write_bytes(struct.pack("<4sIHHH4sI", b"FLhd", 6, 0, 1, 960, b"FLdt", len(data)) + data)
        return path

    def test_structure_distinct_from_performance(self):
        path = self.project("base.flp")
        saved = path.read_bytes()
        a = flp.read_layout(path)
        b = flp.read_layout(self.project("shift.flp", onset=5))
        c = flp.read_layout(self.project("slide.flp", note_flags=8))
        d = flp.read_layout(self.project("tempo.flp", controls=True))
        self.assertEqual(a.differences(b), ["clips"])
        self.assertEqual(a.differences(c), [])
        self.assertEqual((c.slides, c.notes), (1, 0))
        self.assertEqual(a.differences(d), ["tempo_links", "tempo_initializers"])
        self.assertNotIn("pattern_names", a.summary())
        self.assertEqual(a.summary(True)["pattern_names"], {1: "Test"})
        self.assertEqual(command("flp.py", path, "--bpm", "90").returncode, 1)
        self.assertEqual(path.read_bytes(), saved)

    def test_invalid_input(self):
        unsupported = self.project("new.flp", version=b"0.0")
        with self.assertRaises(ValueError):
            flp.read_layout(unsupported)
        broken = self.project("broken.flp")
        broken.write_bytes(broken.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            flp.read_layout(broken)


if __name__ == "__main__":
    unittest.main()
