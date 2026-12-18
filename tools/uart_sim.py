#!/usr/bin/env python3
"""Plain-Python simulation of the DJ Pico <-> music Pico link.

This does not need Pico hardware. It loads the real music_pico/code.py and
dj_pico/code.py, replaces CircuitPython modules with small fakes, and runs
both stations against a virtual clock, a virtual UART wire, and a fake PIO
state machine with an 8-word TX FIFO fed by DMA (background_write).

It also loads the vendored music_pico/lib/adafruit_midi_parser.py and reads
the two real MIDI files in downloads/ through a temporary /midi folder.

It checks:
  1. The music Pico lists /midi/*.mid in sorted order, parses the first file
     with adafruit_midi_parser, and plays it with no DJ commands.
  2. Typing "now" makes the music Pico pause, play jingle 2, play the robot
     voice, and resume the same song.
  3. Typing "id" plays jingle 1 and the STATION_ID line from lines.py.
  4. Typing "song 2" picks the second .mid file alphabetically.
  5. Unplugging the DJ Pico (cutting the UART wire) does not stop the music.
  6. Bad UART lines are ignored.
  7. An automatic DJ break works.
  8. Parsed notes for both real .mid files match tools/midi_to_notes.py.
  9. A fake MemoryError in one .mid prints its name, skips to the next .mid.
 10. An empty /midi folder, a bad-only /midi folder, and a missing parser
     library stay idle with a clear message; a .mid added later starts
     without a reset.
 11. preferred.mid is picked at boot; song 1/2 still use sorted order.
 12. The PIO FIFO never runs dry, and the parser is released after loading.

Needs downloads/deltarune-ish.mid and
 downloads/the-world-revolving-ish.mid.

Run:  python3 tools/uart_sim.py
"""

import contextlib
import gc
import importlib.util
import io
import shutil
import sys
import tempfile
import types
import weakref
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUSIC_DIR = ROOT / "music_pico"
DJ_DIR = ROOT / "dj_pico"
sys.path.insert(0, str(MUSIC_DIR))
sys.path.insert(0, str(DJ_DIR))
sys.path.insert(0, str(MUSIC_DIR / "lib"))   # vendored adafruit_midi_parser.py

REAL_MIDI_NAMES = ("deltarune-ish.mid", "the-world-revolving-ish.mid")


# ---------------------------------------------------------------------------
# Fake hardware
# ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self):
        self.now_us = 0
        self.listeners = []

    def add_listener(self, function):
        self.listeners.append(function)

    def monotonic(self):
        return self.now_us / 1_000_000.0

    def sleep(self, seconds):
        self.advance_us(int(round(seconds * 1_000_000)))

    def sleep_ms(self, ms):
        self.advance_us(int(ms) * 1000)

    def advance_us(self, us):
        self.now_us += int(us)
        for function in self.listeners:
            function(self.now_us)


class FakePin:
    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return "board." + self.name


class FakeWire:
    def __init__(self, clock):
        self.clock = clock
        self.connected = True
        self.rx = {"music": bytearray(), "dj": bytearray()}
        self.limits = {"music": 1024, "dj": 256}
        self.log = []
        self.dropped = 0

    def send(self, sender, data):
        if not self.connected:
            self.dropped += len(data)
            return
        target = "dj" if sender == "music" else "music"
        buf = self.rx[target]
        limit = self.limits[target]
        for byte in data:
            if len(buf) < limit:
                buf.append(byte)
            else:
                self.dropped += 1
        self.log.append((self.clock.now_us, sender, bytes(data)))


class FakeUART:
    def __init__(self, side, wire, clock, tx, rx, baudrate=9600, timeout=1.0,
                 receiver_buffer_size=64, **kwargs):
        self.side = side
        self.wire = wire
        self.clock = clock
        self.tx = tx
        self.rx_pin = rx
        self.baudrate = baudrate
        self.timeout = timeout
        self.receiver_buffer_size = receiver_buffer_size
        self.extra_kwargs = kwargs
        wire.limits[side] = receiver_buffer_size

    def write(self, data):
        data = bytes(data)
        self.wire.send(self.side, data)
        # The bytes arrive in the other Pico's receive buffer. The DJ Pico and
        # music Pico run at the same time, so no virtual time is added here.
        return len(data)

    def read(self, count):
        buf = self.wire.rx[self.side]
        if not buf:
            return None
        take = min(count, len(buf))
        data = bytes(buf[:take])
        del buf[:take]
        return data

    @property
    def in_waiting(self):
        return len(self.wire.rx[self.side])


FIFO_DEPTH = 8      # Pico 2 W (RP2350) has an 8-word PIO TX FIFO
TICK_US = 500       # one simulated main-loop pass lets 0.5 ms of audio play


class FakeStateMachine:
    """Models the PIO FIFO and DMA playback of background_write buffers.

    DMA copies a buffer into the FIFO whenever there is room. The PIO pulls
    one word at a time and spends its encoded duration on it. pending_write
    stays 1 until DMA has copied the whole buffer into the FIFO. If the FIFO
    runs dry at the end of a word, that is counted as an underrun.
    """

    def __init__(self, program, frequency, **kwargs):
        self.program = list(program)
        self.frequency = frequency
        self.kwargs = kwargs
        self.clock = rp2pio.CURRENT.clock
        rp2pio.CURRENT.sm = self

        self.timeline = []          # (start_us, end_us, carrier_on, count)
        self.words_written = 0
        self.background_calls = 0
        self.fifo = deque()
        self.fifo_depth = FIFO_DEPTH
        self.current = None         # (start_us, end_us, carrier_on, count)
        self.dma_buffer = None
        self.dma_index = 0
        self._pending = 0
        self.underruns = 0
        self.clock.add_listener(self._advance_to)

    @property
    def pending_write(self):
        return self._pending

    @property
    def pending(self):
        return self._pending

    @property
    def writing(self):
        return self._pending > 0

    def _dma_refill(self, now):
        if self._pending == 0 or self.dma_buffer is None:
            return
        buf = self.dma_buffer
        while (self._pending and len(self.fifo) < self.fifo_depth
               and self.dma_index < len(buf)):
            word = int(buf[self.dma_index])
            if word < 0 or word > 0xFFFFFFFF:
                raise AssertionError("PIO word out of range: %r" % word)
            if (word >> 1) < 1:
                raise AssertionError("PIO word has zero duration")
            self.fifo.append(word)
            self.dma_index += 1
        if self.dma_index >= len(buf):
            self._pending = 0

    def _start_next(self, now):
        if self.current is not None:
            return
        if not self.fifo and self._pending:
            self._dma_refill(now)
        if not self.fifo:
            return
        word = self.fifo.popleft()
        count = word >> 1
        carrier_on = bool(word & 1)
        # Each count is 4 state-machine clocks (2 high, 2 low).
        duration_us = int(round(count * 4_000_000 / self.frequency))
        if duration_us < 1:
            duration_us = 1
        self.current = (now, now + duration_us, carrier_on, count)
        self.timeline.append(self.current)
        self.words_written += 1
        if self._pending:
            self._dma_refill(now)

    def _advance_to(self, now):
        while self.current is not None and self.current[1] <= now:
            end = self.current[1]
            self.current = None
            if not self.fifo:
                if self._pending:
                    self._dma_refill(end)
                if not self.fifo and self._pending == 0:
                    self.underruns += 1
            self._start_next(end)
        if self.current is None and self.fifo:
            self._start_next(now)

    def stop(self):
        """Stop simulating this state machine so later clock jumps do not underrun."""
        self.fifo.clear()
        self.current = None
        self.dma_buffer = None
        self.dma_index = 0
        self._pending = 0

    def background_write(self, once=None, loop=None, loop2=None, swap=False):
        if loop is not None or loop2 is not None:
            raise NotImplementedError("uart_sim models background_write(once=...)")
        if once is None or len(once) == 0:
            return
        if self._pending != 0:
            raise AssertionError(
                "background_write would block: previous DMA buffer is still pending")
        self.background_calls += 1
        self.dma_buffer = once
        self.dma_index = 0
        self._pending = 1
        now = self.clock.now_us
        self._dma_refill(now)
        self._start_next(now)


class FakeConsole:
    def __init__(self):
        self.pending = ""

    def feed(self, text):
        self.pending += text

    @property
    def available(self):
        return len(self.pending)

    def read(self, count):
        if not self.pending:
            return ""
        data = self.pending[:count]
        self.pending = self.pending[count:]
        return data


class FakeRuntime:
    def __init__(self, console):
        self._console = console
        self.usb_connected = True

    @property
    def serial_bytes_available(self):
        return self._console.available


# Fake CircuitPython modules, installed before loading the real code files.
board = types.ModuleType("board")
for _number in range(29):
    setattr(board, "GP%d" % _number, FakePin("GP%d" % _number))

busio = types.ModuleType("busio")
busio.UART = None

rp2pio = types.ModuleType("rp2pio")
rp2pio.StateMachine = FakeStateMachine
rp2pio.CURRENT = types.SimpleNamespace(clock=None, sm=None)

supervisor = types.ModuleType("supervisor")
supervisor.runtime = None

sys.modules["board"] = board
sys.modules["busio"] = busio
sys.modules["rp2pio"] = rp2pio
sys.modules["supervisor"] = supervisor


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_converter():
    return load_module("old_midi_converter", ROOT / "tools" / "midi_to_notes.py")


# ---------------------------------------------------------------------------
# Timeline helpers
# ---------------------------------------------------------------------------

def decode_bursts(segments, gap_threshold_us=5000):
    """Group carrier-on words into bursts separated by quiet gaps.

    Returns a list of dicts. The frequency is estimated from the longest
    carrier-on word in the burst: at full volume that word is one half-cycle.
    """
    bursts = []
    counts = []
    start = None
    end = None
    last_on_end = None

    def finish():
        if not counts:
            return
        max_count = max(counts)
        bursts.append({
            "freq": int(round(500000.0 / max_count)),
            "start": start,
            "end": end,
            "max_count": max_count,
            "on_us": sum(counts),
            "words": len(counts),
        })

    for seg_start, seg_end, carrier_on, count in segments:
        if not carrier_on:
            continue
        if counts and (seg_start - last_on_end) >= gap_threshold_us:
            finish()
            counts = []
            start = None
        if not counts:
            start = seg_start
        counts.append(count)
        end = seg_end
        last_on_end = seg_end
    finish()
    return bursts


def quiet_runs(segments):
    """Return (start_us, end_us, length_us) for each run of quiet words."""
    runs = []
    start = None
    end = None
    for seg_start, seg_end, carrier_on, _count in segments:
        if not carrier_on:
            if start is None:
                start = seg_start
            end = seg_end
        elif start is not None:
            runs.append((start, end, end - start))
            start = None
            end = None
    if start is not None:
        runs.append((start, end, end - start))
    return runs


def freqs_match(got, expected, tolerance=2):
    if len(got) != len(expected):
        return False
    for have, want in zip(got, expected):
        if abs(have - want) > max(tolerance, int(want * 0.01)):
            return False
    return True


def find_sequence(got, expected):
    """Return the first index where expected appears in got, or -1."""
    for index in range(0, len(got) - len(expected) + 1):
        if freqs_match(got[index:index + len(expected)], expected):
            return index
    return -1


def extract_break_slice(timeline, mark_before, mark_end):
    """Start at the 160 ms lead silence that begins a break."""
    slice_before = timeline[mark_before:mark_end]
    lead_start = None
    for start, _end, length in quiet_runs(slice_before):
        if length >= 150000:
            lead_start = start
            break
    if lead_start is None:
        raise AssertionError("could not find the break's 160 ms lead silence")
    return [seg for seg in slice_before if seg[0] >= lead_start]


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------

def song_table(song):
    """Return a list of (freq, ms) pairs from a loaded song."""
    return list(zip(song["freqs"], song["durations"]))


def run_simulation():
    clock = FakeClock()
    console = FakeConsole()
    sys.stdin = console
    wire = FakeWire(clock)
    rp2pio.CURRENT.clock = clock
    supervisor.runtime = FakeRuntime(console)

    source_dir = ROOT / "downloads"
    for name in REAL_MIDI_NAMES:
        assert (source_dir / name).is_file(), "missing MIDI test file: downloads/%s" % name
    temp = tempfile.TemporaryDirectory(prefix="pico-radio-sim-")
    temp_root = Path(temp.name)
    midi_dir = temp_root / "midi"
    midi_dir.mkdir()
    for name in REAL_MIDI_NAMES:
        shutil.copyfile(source_dir / name, midi_dir / name)

    # Old converter output: the expected notes for both real MIDI files.
    converter = load_converter()
    old_tables = {}
    for name in REAL_MIDI_NAMES:
        old_tables[name] = list(converter.convert_midi(source_dir / name)["table"])

    # Load the real music Pico code and build its objects.
    busio.UART = lambda *a, **k: FakeUART("music", wire, clock, *a, **k)
    music = load_module("music_code", MUSIC_DIR / "code.py")
    music.time = clock
    music.MIDI_DIR = str(midi_dir)
    music_uart = music.open_uart()
    transmitter = music.create_transmitter()
    station = music.MusicStation(music_uart, transmitter)

    # Load the real DJ Pico code and build its objects.
    busio.UART = lambda *a, **k: FakeUART("dj", wire, clock, *a, **k)
    dj = load_module("dj_code", DJ_DIR / "code.py")
    dj.time = clock
    dj.AUTO_BREAKS = False          # manual commands first; auto is tested last
    dj.random.seed(2026)
    dj_uart = dj.open_uart()
    dj_station = dj.DjStation(dj_uart)

    import lines

    results = {}

    # --- Hardware configuration checks -----------------------------------
    assert len(transmitter.program) == 13, "PIO program should have 13 instructions"
    assert transmitter.frequency == 4_000_000, "PIO should run at 4 MHz for a 1 MHz carrier"
    assert transmitter.kwargs["first_set_pin"].name == "GP15"
    assert transmitter.kwargs["set_pin_count"] == 1
    assert transmitter.kwargs["initial_set_pin_state"] == 0
    assert transmitter.kwargs["initial_set_pin_direction"] == 0x1
    assert transmitter.kwargs["wait_for_txstall"] is False
    assert music.CARRIER_HZ == 1_000_000
    assert music.PIO_FREQUENCY_HZ == 4_000_000
    for uart, expected_buffer in ((music_uart, 1024), (dj_uart, 256)):
        assert uart.tx.name == "GP0" and uart.rx_pin.name == "GP1"
        assert uart.baudrate == 115200 and uart.timeout == 0
        assert uart.receiver_buffer_size == expected_buffer
    results["config"] = "PIO 13 instructions at 4 MHz -> 1 MHz carrier on GP15; UART GP0/GP1 at 115200"
    assert music.adafruit_midi_parser is not None
    results["library_version"] = music.adafruit_midi_parser.__version__

    # --- MIDI folder boot checks -----------------------------------------
    assert station.midi_files == list(REAL_MIDI_NAMES), station.midi_files
    assert station.song_index == 0
    assert station.current_song["name"] == REAL_MIDI_NAMES[0]
    boot_table = song_table(station.current_song)
    assert boot_table == old_tables[REAL_MIDI_NAMES[0]], \
        "loaded deltarune-ish.mid does not match old converter output"
    results["midi_parse"] = [
        {
            "name": REAL_MIDI_NAMES[0],
            "notes": station.current_song["note_count"],
            "rests": station.current_song["rest_count"],
            "entries": len(boot_table),
            "first": boot_table[:8],
            "matches_old": True,
            "old_notes": sum(1 for f, _d in old_tables[REAL_MIDI_NAMES[0]] if f > 0),
            "old_first": old_tables[REAL_MIDI_NAMES[0]][:8],
        }
    ]

    # --- 1. Music starts alone, with the DJ link cut ----------------------
    wire.connected = False
    for _ in range(1700):             # 0.85 s of simulated time
        clock.advance_us(TICK_US)
        station.step()
    assert station.mode == "music" and station.song_index == 0
    assert transmitter.words_written > 200
    assert transmitter.underruns == 0, transmitter.underruns
    solo_bursts = decode_bursts(transmitter.timeline)
    song1_first = [freq for freq, _dur in boot_table[:3]]
    got_first = [burst["freq"] for burst in solo_bursts[:3]]
    assert freqs_match(got_first, song1_first), (got_first, song1_first)
    results["solo"] = {
        "file": REAL_MIDI_NAMES[0],
        "words": transmitter.words_written,
        "first_notes": got_first,
        "expected": song1_first,
        "seconds": clock.monotonic(),
    }
    wire.connected = True

    def tick_both():
        clock.advance_us(TICK_US)
        dj_station.tick()
        station.step()

    def run_until(predicate, max_steps=50000):
        for step in range(max_steps):
            if predicate():
                return step
            tick_both()
        raise AssertionError("simulation did not reach the expected state")

    def run_break(command_text, jingle_id, expected_freqs, label, candidate_lines=None):
        """Type a command, wait for pause/jingle/voice/resume, and check it."""
        stream_before = station.music_stream
        song_before = station.song_index
        breaks_before = station.breaks_played
        mark_before = len(transmitter.timeline)
        console.feed(command_text + "\r")
        run_until(lambda: station.mode == "break", 3000)
        info = dict(station.break_info)
        assert info["jingle"] == jingle_id, info
        if expected_freqs is None:
            # "now" picks a random line, so match the sent pitches to a line.
            line_text = None
            for candidate in candidate_lines:
                if dj.text_to_blips(candidate) == info["freqs"]:
                    line_text = candidate
                    break
            assert line_text is not None, "voice pitches do not match any DJ line"
            expected_freqs = list(info["freqs"])
        else:
            assert info["freqs"] == expected_freqs, (info["freqs"], expected_freqs)
            line_text = None
        run_until(lambda: station.mode == "music", 40000)

        assert station.breaks_played == breaks_before + 1
        assert station.song_index == song_before
        assert station.music_stream is stream_before, "music stream was not resumed"
        assert station.break_info is None
        assert transmitter.underruns == 0, transmitter.underruns

        # The music is queued behind the break tail in the PIO FIFO as soon as
        # mode returns to "music". Let 0.6 s of audio play so the whole tail is
        # in the recorded timeline, then check the break part.
        for _ in range(1200):
            tick_both()
        mark_end = len(transmitter.timeline)

        break_slice = extract_break_slice(transmitter.timeline, mark_before, mark_end)
        all_bursts = decode_bursts(break_slice)
        expected = [freq for freq, _dur in music.JINGLES[jingle_id]] + expected_freqs
        assert len(all_bursts) >= len(expected), (all_bursts, expected)
        bursts = all_bursts[:len(expected)]        # ignore resumed music after the break
        got = [burst["freq"] for burst in bursts]
        assert freqs_match(got, expected), (got, expected)

        runs = quiet_runs(break_slice)
        long_runs = [length for _start, _end, length in runs if length >= 100000]
        # The lead silence is 160 ms.  The pause and tail also include the
        # quiet gap at the end of the previous note (22 ms for a jingle,
        # 28 ms for a voice blip).
        assert any(150000 <= length <= 170000 for length in long_runs), long_runs
        if expected_freqs:
            assert any(110000 <= length <= 160000 for length in long_runs), long_runs
            assert any(length >= 315000 for length in long_runs), long_runs
        else:
            assert any(length >= 280000 for length in long_runs), long_runs

        # Gap between the last jingle burst and the first voice burst.
        jingle_count = len(music.JINGLES[jingle_id])
        if expected_freqs:
            pause_us = bursts[jingle_count]["start"] - bursts[jingle_count - 1]["end"]
            assert pause_us >= 100000, pause_us
        else:
            pause_us = 0

        return {
            "label": label,
            "line": line_text,
            "jingle": [freq for freq, _dur in music.JINGLES[jingle_id]],
            "voice": expected_freqs,
            "blips": len(expected_freqs),
            "decoded": got,
            "lead_ms": round(min(length for length in long_runs if length >= 150000) / 1000.0, 1),
            "pause_ms": round(pause_us / 1000.0, 1),
            "tail_ms": round(max(long_runs) / 1000.0, 1),
            "break_seconds": round((transmitter.timeline[mark_end - 1][1] - bursts[0]["start"]) / 1_000_000.0, 2),
            "resumed_song": station.song_index + 1,
        }

    # --- 2. "now": pause, jingle 2, robot voice, resume -------------------
    results["now"] = run_break("now", dj.JINGLE_NOW, None, "now", lines.LINES)

    # --- 3. "id": jingle 1 and the station ID line ------------------------
    id_freqs = dj.text_to_blips(lines.STATION_ID)
    results["id"] = run_break("id", dj.JINGLE_ID, id_freqs, "id")
    results["id"]["line"] = lines.STATION_ID

    # --- 4. "song 2": pick the second .mid file alphabetically -----------
    mark_switch = len(transmitter.timeline)
    console.feed("song 2\r")
    run_until(lambda: (station.song_index == 1 and
                       station.current_song["name"] == REAL_MIDI_NAMES[1]), 3000)
    assert station.midi_files[station.song_index] == REAL_MIDI_NAMES[1]
    song2_table = song_table(station.current_song)
    assert song2_table == old_tables[REAL_MIDI_NAMES[1]], \
        "loaded the-world-revolving-ish.mid does not match old converter output"
    assert station.current_song["note_count"] == 667
    assert station.current_song["rest_count"] == 2
    results["midi_parse"].append({
        "name": REAL_MIDI_NAMES[1],
        "notes": station.current_song["note_count"],
        "rests": station.current_song["rest_count"],
        "entries": len(song2_table),
        "first": song2_table[:8],
        "matches_old": True,
        "old_notes": sum(1 for f, _d in old_tables[REAL_MIDI_NAMES[1]] if f > 0),
        "old_first": old_tables[REAL_MIDI_NAMES[1]][:8],
    })
    for _ in range(4500):             # 2.25 s of simulated time
        tick_both()
    assert transmitter.underruns == 0, transmitter.underruns
    switch_bursts = decode_bursts(transmitter.timeline[mark_switch:])
    song2_first = [freq for freq, _dur in song2_table[:8]]
    got_song2 = [burst["freq"] for burst in switch_bursts]
    found_at = find_sequence(got_song2, song2_first)
    assert found_at >= 0, (got_song2, song2_first)
    results["song2"] = {
        "name": station.current_song["name"],
        "sorted_index": station.song_index + 1,
        "notes": station.current_song["note_count"],
        "rests": station.current_song["rest_count"],
        "matches_old": True,
        "first_notes": got_song2[found_at:found_at + 8],
        "expected": song2_first,
    }

    # --- 5. Unplug the DJ Pico: music must keep playing -------------------
    wire.connected = False
    console.feed("now\r")
    for _ in range(3):
        dj_station.tick()
    words_before = transmitter.words_written
    timeline_before = len(transmitter.timeline)
    time_before = clock.monotonic()
    for _ in range(600):              # 0.3 s of simulated time
        clock.advance_us(TICK_US)
        station.step()
    words_added = transmitter.words_written - words_before
    carrier_words_added = sum(1 for seg in transmitter.timeline[timeline_before:]
                              if seg[2])
    assert words_added > 100, words_added
    assert carrier_words_added > 0, carrier_words_added
    assert station.mode == "music" and station.song_index == 1
    assert station.current_song["name"] == REAL_MIDI_NAMES[1]
    assert wire.dropped > 0
    assert transmitter.underruns == 0, transmitter.underruns
    results["unplug"] = {
        "words_added": words_added,
        "carrier_words_added": carrier_words_added,
        "seconds": round(clock.monotonic() - time_before, 2),
        "mode": station.mode,
        "song": station.song_index + 1,
        "file": station.current_song["name"],
    }
    wire.connected = True

    # --- 6. Bad UART lines are ignored ------------------------------------
    words_before = transmitter.words_written
    wire.send("inject", b"BREAK 9 0 1 2\nSONG 99\nWHAT IS THIS\n")
    for _ in range(20):
        clock.advance_us(TICK_US)
        station.step()
    assert station.mode == "music" and station.song_index == 1
    assert transmitter.words_written > words_before
    results["bad_lines"] = "ignored; music kept playing"

    # --- 7. Automatic DJ break --------------------------------------------
    dj.AUTO_BREAKS = True
    dj_station.next_auto = clock.monotonic() + 0.01
    breaks_before = station.breaks_played
    run_until(lambda: station.mode == "break", 3000)
    auto_info = dict(station.break_info)
    assert auto_info["jingle"] == dj.JINGLE_NOW
    assert len(auto_info["freqs"]) > 0
    run_until(lambda: station.mode == "music", 40000)
    assert station.breaks_played == breaks_before + 1
    results["auto"] = {
        "jingle": auto_info["jingle"],
        "blips": len(auto_info["freqs"]),
        "resumed_song": station.song_index + 1,
        "file": station.current_song["name"],
    }

    # --- 8. MemoryError: print the file name and skip to the next .mid ---
    old_midi_dir = music.MIDI_DIR
    skip_dir = temp_root / "skip_midi"
    skip_dir.mkdir()
    shutil.copyfile(source_dir / REAL_MIDI_NAMES[0], skip_dir / "00-big.mid")
    shutil.copyfile(source_dir / REAL_MIDI_NAMES[0], skip_dir / "01-good.mid")
    parser_class = music.adafruit_midi_parser.MIDIParser
    real_parse = parser_class.parse

    def fake_parse(self, filename, debug=False):
        if str(filename).endswith("00-big.mid"):
            raise MemoryError("simulated out of RAM")
        return real_parse(self, filename, debug)

    parser_class.parse = fake_parse
    music.MIDI_DIR = str(skip_dir)
    skip_log = io.StringIO()
    try:
        with contextlib.redirect_stdout(skip_log):
            skip_station = music.MusicStation(music_uart, transmitter)
    finally:
        parser_class.parse = real_parse
        music.MIDI_DIR = old_midi_dir
    skip_text = skip_log.getvalue()
    assert "00-big.mid" in skip_text, skip_text
    assert "MemoryError" in skip_text, skip_text
    assert "skipping" in skip_text, skip_text
    assert skip_station.current_song["name"] == "01-good.mid"
    assert song_table(skip_station.current_song) == old_tables[REAL_MIDI_NAMES[0]]
    message_line = ""
    for line in skip_text.splitlines():
        if "00-big.mid" in line:
            message_line = line.strip()
    results["memory_error"] = {
        "message": message_line,
        "loaded_after_skip": skip_station.current_song["name"],
    }

    # --- 9. Idle states: empty /midi, bad-only /midi, missing library ---
    transmitter.stop()       # main playback checks are done; idle tests use new transmitters
    empty_dir = temp_root / "empty_midi"
    empty_dir.mkdir()
    music.MIDI_DIR = str(empty_dir)
    idle_log = io.StringIO()
    try:
        with contextlib.redirect_stdout(idle_log):
            idle_station = music.MusicStation(music_uart, music.create_transmitter())
            idle_song_ignored = idle_station.set_song(1)
            idle_station.handle_line("BREAK 1 90 440")
        idle_text = idle_log.getvalue()
        assert idle_station.current_song is None
        assert not idle_song_ignored
        assert idle_station.mode == "break"
        assert "[music] no .mid files in /midi" in idle_text, idle_text

        # A break while idle finishes and goes back to waiting.
        for _ in range(20000):
            clock.advance_us(TICK_US)
            idle_station.step()
            if idle_station.mode == "music":
                break
        assert idle_station.mode == "music"
        assert idle_station.current_song is None

        # Add a .mid later: no reset needed, the idle check finds it.
        shutil.copyfile(source_dir / REAL_MIDI_NAMES[0],
                        empty_dir / REAL_MIDI_NAMES[0])
        recovery_log = io.StringIO()
        with contextlib.redirect_stdout(recovery_log):
            for _ in range(3000):
                clock.advance_us(TICK_US)
                idle_station.step()
                if idle_station.current_song is not None:
                    break
        assert idle_station.current_song is not None
        assert idle_station.current_song["name"] == REAL_MIDI_NAMES[0]
        assert song_table(idle_station.current_song) == old_tables[REAL_MIDI_NAMES[0]]
        assert "found a readable .mid file" in recovery_log.getvalue()
    finally:
        music.MIDI_DIR = old_midi_dir

    broken_dir = temp_root / "broken_midi"
    broken_dir.mkdir()
    (broken_dir / "broken.mid").write_text("this is not a MIDI file", encoding="ascii")
    music.MIDI_DIR = str(broken_dir)
    broken_log = io.StringIO()
    try:
        with contextlib.redirect_stdout(broken_log):
            broken_station = music.MusicStation(music_uart, music.create_transmitter())
        broken_text = broken_log.getvalue()
        assert broken_station.current_song is None
        assert "broken.mid" in broken_text, broken_text
        assert "waiting for a readable .mid file" in broken_text, broken_text

        # Add a good file beside the bad one: the idle check recovers.
        shutil.copyfile(source_dir / REAL_MIDI_NAMES[0], broken_dir / "good.mid")
        with contextlib.redirect_stdout(io.StringIO()):
            for _ in range(3000):
                clock.advance_us(TICK_US)
                broken_station.step()
                if broken_station.current_song is not None:
                    break
        assert broken_station.current_song["name"] == "good.mid"
        assert song_table(broken_station.current_song) == old_tables[REAL_MIDI_NAMES[0]]
    finally:
        music.MIDI_DIR = old_midi_dir

    # Missing parser library: stay idle with a message, then recover when the
    # library becomes importable again (no reset).
    lib_dir = temp_root / "lib_midi"
    lib_dir.mkdir()
    shutil.copyfile(source_dir / REAL_MIDI_NAMES[0], lib_dir / REAL_MIDI_NAMES[0])
    saved_parser_module = sys.modules.get("adafruit_midi_parser")
    original_parser_module = music.adafruit_midi_parser
    music.MIDI_DIR = str(lib_dir)
    music.adafruit_midi_parser = None
    sys.modules["adafruit_midi_parser"] = None
    lib_log = io.StringIO()
    try:
        with contextlib.redirect_stdout(lib_log):
            lib_station = music.MusicStation(music_uart, music.create_transmitter())
            lib_song_ignored = lib_station.set_song(2)
        lib_text = lib_log.getvalue()
        assert lib_station.current_song is None
        assert not lib_song_ignored
        assert "adafruit_midi_parser is missing from /lib" in lib_text, lib_text
    finally:
        sys.modules["adafruit_midi_parser"] = saved_parser_module
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            for _ in range(3000):
                clock.advance_us(TICK_US)
                lib_station.step()
                if lib_station.current_song is not None:
                    break
        assert lib_station.current_song is not None
        assert lib_station.current_song["name"] == REAL_MIDI_NAMES[0]
        assert music.adafruit_midi_parser is saved_parser_module
    finally:
        music.adafruit_midi_parser = original_parser_module
        music.MIDI_DIR = old_midi_dir

    results["idle"] = {
        "empty_message": [line.strip() for line in idle_text.splitlines()
                          if "no .mid files" in line][:1],
        "empty_recovered_without_reset": idle_station.current_song["name"],
        "broken_message": [line.strip() for line in broken_text.splitlines()
                           if "broken.mid" in line][:1],
        "broken_plus_good": broken_station.current_song["name"],
        "missing_library_message": [line.strip() for line in lib_text.splitlines()
                                    if "missing from /lib" in line][:1],
        "library_recovered_without_reset": lib_station.current_song["name"],
    }

    # --- 10. preferred.mid boots first; song numbers stay alphabetical ---
    pref_dir = temp_root / "pref_midi"
    pref_dir.mkdir()
    shutil.copyfile(source_dir / REAL_MIDI_NAMES[0], pref_dir / "a.mid")
    shutil.copyfile(source_dir / REAL_MIDI_NAMES[1], pref_dir / "preferred.mid")
    shutil.copyfile(source_dir / REAL_MIDI_NAMES[0], pref_dir / "z.mid")
    music.MIDI_DIR = str(pref_dir)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            pref_station = music.MusicStation(music_uart, transmitter)
            pref_boot_name = pref_station.current_song["name"]
            pref_boot_index = pref_station.song_index + 1
            pref_song2_ok = pref_station.set_song(2)
            pref_song2_name = pref_station.current_song["name"]
            pref_song1_ok = pref_station.set_song(1)
            pref_song1_name = pref_station.current_song["name"]
    finally:
        music.MIDI_DIR = old_midi_dir
    assert pref_station.midi_files == ["a.mid", "preferred.mid", "z.mid"], pref_station.midi_files
    assert pref_boot_name == "preferred.mid" and pref_boot_index == 2
    assert pref_song2_ok and pref_song2_name == "preferred.mid"
    assert pref_song1_ok and pref_song1_name == "a.mid"
    results["preferred"] = {
        "boot_file": pref_boot_name,
        "boot_index_in_sorted_list": pref_boot_index,
        "song2_file": pref_song2_name,
        "song1_file": pref_song1_name,
    }

    # --- 11. Parser instance is released after loading -------------------
    created_parsers = []
    original_parser_class = music.adafruit_midi_parser.MIDIParser

    class TrackingParser(original_parser_class):
        def __init__(self):
            super().__init__()
            created_parsers.append(self)

    music.adafruit_midi_parser.MIDIParser = TrackingParser
    try:
        tracked_song = music.load_midi_file(str(midi_dir / REAL_MIDI_NAMES[0]))
    finally:
        music.adafruit_midi_parser.MIDIParser = original_parser_class
    assert song_table(tracked_song) == old_tables[REAL_MIDI_NAMES[0]]
    parser_ref = weakref.ref(created_parsers[0])
    del created_parsers
    gc.collect()
    assert parser_ref() is None, "parser was still kept in memory after load"
    results["parser_released"] = True

    assert transmitter.underruns == 0, transmitter.underruns
    results["final_time_s"] = round(clock.monotonic(), 2)
    results["total_words"] = transmitter.words_written
    results["dma_buffers"] = transmitter.background_calls
    results["underruns"] = transmitter.underruns
    results["uart_lines"] = [data.decode("ascii", "replace").strip()
                             for _t, sender, data in wire.log if sender == "dj"]
    temp.cleanup()
    return results


def main():
    real_stdin = sys.stdin
    real_stdout = sys.stdout
    log_stream = io.StringIO()
    try:
        with contextlib.redirect_stdout(log_stream):
            results = run_simulation()
    except Exception:
        sys.stdout = real_stdout
        print("Captured serial output before the failure:")
        print(log_stream.getvalue())
        raise
    finally:
        sys.stdin = real_stdin
        sys.stdout = real_stdout

    print("UART / PIO / DMA / MIDI-folder simulation (plain Python, no hardware)")
    print("=" * 68)
    print("Fake PIO FIFO: 8 words (as on Pico 2 W); DMA fills it in the background.")
    print()
    print("Hardware config: " + results["config"])
    print("Vendored library: adafruit_midi_parser " + results["library_version"])
    print()
    print("MIDI files parsed from the fake /midi folder, compared with tools/midi_to_notes.py:")
    for item in results["midi_parse"]:
        print("  %s: %d notes (+ %d rests, %d entries)" %
              (item["name"], item["notes"], item["rests"], item["entries"]))
        print("    parsed first notes: %s" % item["first"])
        print("    old converter:      %s (full table match: %s)" %
              (item["old_first"], item["matches_old"]))
    print()
    solo = results["solo"]
    print("PASS 1  Music starts alone from %s (DJ link cut):" % solo["file"])
    print("        %d PIO words in %.2f s; first notes %s Hz (expected %s)" %
          (solo["words"], solo["seconds"], solo["first_notes"], solo["expected"]))
    for key, title in (("now", 'PASS 2  Typed "now": pause -> jingle -> voice -> resume'),
                       ("id", 'PASS 3  Typed "id": pause -> jingle -> voice -> resume')):
        item = results[key]
        print(title)
        print("        DJ line: %s" % item["line"])
        print("        jingle:  %s Hz" % item["jingle"])
        print("        voice:   %d blips %s Hz" % (item["blips"], item["voice"]))
        print("        decoded from PIO words: %s Hz" % item["decoded"])
        print("        lead %.0f ms, jingle-to-voice pause %.0f ms, tail %.0f ms; resumed song %d" %
              (item["lead_ms"], item["pause_ms"], item["tail_ms"], item["resumed_song"]))
    item = results["song2"]
    print("PASS 4  Typed \"song 2\": picked sorted file #%d %s (%d notes + %d rests)" %
          (item["sorted_index"], item["name"], item["notes"], item["rests"]))
    print("        old converter table match: %s" % item["matches_old"])
    print("        first notes %s Hz (expected %s)" %
          (item["first_notes"], item["expected"]))
    item = results["unplug"]
    print("PASS 5  DJ unplugged (UART cut): music kept playing")
    print("        %d more PIO words (%d carrier-on) in %.2f s; mode=%s, song=%d (%s)" %
          (item["words_added"], item["carrier_words_added"], item["seconds"],
           item["mode"], item["song"], item["file"]))
    print("PASS 6  Bad UART lines: %s" % results["bad_lines"])
    item = results["auto"]
    print("PASS 7  Automatic DJ break: jingle %d, %d voice blips, resumed song %d" %
          (item["jingle"], item["blips"], item["resumed_song"]))
    item = results["memory_error"]
    print("PASS 8  MemoryError path: skipped big file, loaded %s" % item["loaded_after_skip"])
    print("        message: %s" % item["message"])
    item = results["idle"]
    print("PASS 9  Empty /midi stays idle and recovers when a .mid appears:")
    print("        %s; later played %s without a reset" %
          (item["empty_message"][0] if item["empty_message"] else "",
           item["empty_recovered_without_reset"]))
    print("        bad-only /midi logged %s; then loaded %s" %
          (item["broken_message"][0] if item["broken_message"] else "",
           item["broken_plus_good"]))
    print("        missing library logged %s; then loaded %s" %
          (item["missing_library_message"][0] if item["missing_library_message"] else "",
           item["library_recovered_without_reset"]))
    item = results["preferred"]
    print("PASS 10 preferred.mid boots first (sorted #%d: %s); \"song 1\"=%s, \"song 2\"=%s" %
          (item["boot_index_in_sorted_list"], item["boot_file"],
           item["song1_file"], item["song2_file"]))
    print("PASS 11 Parser instance released after load (weakref gone): %s" %
          results["parser_released"])
    print()
    print("UART lines sent by the DJ Pico:")
    for line in results["uart_lines"]:
        print("  " + line)
    print()
    print("Simulated %.2f s, %d PIO words in %d DMA buffers; PIO FIFO underruns: %d." %
          (results["final_time_s"], results["total_words"],
           results["dma_buffers"], results["underruns"]))
    print("ALL SIMULATION CHECKS PASSED")
    print()
    print("Note: this checks logic, the MIDI parser path, and the UART protocol only.")
    print("It does not test real radio waves, real audio, or real Pico hardware,")
    print("and it does not measure the RAM use of the parser on a Pico 2 W.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
