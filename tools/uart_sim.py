#!/usr/bin/env python3
"""Plain-Python simulation of the DJ Pico <-> music Pico link.

This does not need Pico hardware. It loads the real music_pico/code.py and
dj_pico/code.py, replaces CircuitPython modules with small fakes, and runs
both stations against a virtual clock, a virtual UART wire, and a fake PIO
state machine with an 8-word TX FIFO fed by DMA (background_write).

It checks:
  1. The music Pico starts song 1 by itself, with no DJ commands.
  2. Typing "now" makes the music Pico pause, play jingle 2, play the robot
     voice, and resume the same song.
  3. Typing "id" plays jingle 1 and the STATION_ID line from lines.py.
  4. Typing "song 2" switches the music Pico to song 2.
  5. Unplugging the DJ Pico (cutting the UART wire) does not stop the music.
  6. Bad UART lines are ignored.
  7. An automatic DJ break works.
  8. The PIO FIFO never runs dry during about 10.7 s of simulated audio.

Run:  python3 tools/uart_sim.py
"""

import contextlib
import importlib.util
import io
import sys
import types
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUSIC_DIR = ROOT / "music_pico"
DJ_DIR = ROOT / "dj_pico"
sys.path.insert(0, str(MUSIC_DIR))
sys.path.insert(0, str(DJ_DIR))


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

def run_simulation():
    clock = FakeClock()
    console = FakeConsole()
    sys.stdin = console
    wire = FakeWire(clock)
    rp2pio.CURRENT.clock = clock
    supervisor.runtime = FakeRuntime(console)

    # Load the real music Pico code and build its objects.
    busio.UART = lambda *a, **k: FakeUART("music", wire, clock, *a, **k)
    music = load_module("music_code", MUSIC_DIR / "code.py")
    music.time = clock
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

    import songs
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

    # --- 1. Music starts alone, with the DJ link cut ----------------------
    wire.connected = False
    for _ in range(1700):             # 0.85 s of simulated time
        clock.advance_us(TICK_US)
        station.step()
    assert station.mode == "music" and station.song_index == 0
    assert transmitter.words_written > 200
    assert transmitter.underruns == 0, transmitter.underruns
    solo_bursts = decode_bursts(transmitter.timeline)
    song1_first = [freq for freq, _dur in songs.SONGS[0]["notes"][:3]]
    got_first = [burst["freq"] for burst in solo_bursts[:3]]
    assert freqs_match(got_first, song1_first), (got_first, song1_first)
    results["solo"] = {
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

    # --- 4. "song 2": switch songs ---------------------------------------
    mark_switch = len(transmitter.timeline)
    console.feed("song 2\r")
    run_until(lambda: station.song_index == 1, 3000)
    for _ in range(4500):             # 2.25 s of simulated time
        tick_both()
    assert transmitter.underruns == 0, transmitter.underruns
    switch_bursts = decode_bursts(transmitter.timeline[mark_switch:])
    song2_first = [freq for freq, _dur in songs.SONGS[1]["notes"][:8]]
    got_song2 = [burst["freq"] for burst in switch_bursts]
    found_at = find_sequence(got_song2, song2_first)
    assert found_at >= 0, (got_song2, song2_first)
    results["song2"] = {
        "name": songs.SONGS[1]["name"],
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
    assert wire.dropped > 0
    assert transmitter.underruns == 0, transmitter.underruns
    results["unplug"] = {
        "words_added": words_added,
        "carrier_words_added": carrier_words_added,
        "seconds": round(clock.monotonic() - time_before, 2),
        "mode": station.mode,
        "song": station.song_index + 1,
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
    }

    assert transmitter.underruns == 0, transmitter.underruns
    results["final_time_s"] = round(clock.monotonic(), 2)
    results["total_words"] = transmitter.words_written
    results["dma_buffers"] = transmitter.background_calls
    results["underruns"] = transmitter.underruns
    results["uart_lines"] = [data.decode("ascii", "replace").strip()
                             for _t, sender, data in wire.log if sender == "dj"]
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

    print("UART / PIO / DMA simulation (plain Python, no hardware)")
    print("=" * 60)
    print("Fake PIO FIFO: 8 words (as on Pico 2 W); DMA fills it in the background.")
    print()
    print("Hardware config: " + results["config"])
    print()
    solo = results["solo"]
    print("PASS 1  Music starts alone (DJ link cut):")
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
    print("PASS 4  Typed \"song 2\": switched to %s" % item["name"])
    print("        first notes %s Hz (expected %s)" %
          (item["first_notes"], item["expected"]))
    item = results["unplug"]
    print("PASS 5  DJ unplugged (UART cut): music kept playing")
    print("        %d more PIO words (%d carrier-on) in %.2f s; mode=%s, song=%d" %
          (item["words_added"], item["carrier_words_added"], item["seconds"],
           item["mode"], item["song"]))
    print("PASS 6  Bad UART lines: %s" % results["bad_lines"])
    item = results["auto"]
    print("PASS 7  Automatic DJ break: jingle %d, %d voice blips, resumed song %d" %
          (item["jingle"], item["blips"], item["resumed_song"]))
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
    print("Note: this checks logic and the UART protocol only. It does not")
    print("test real radio waves, real audio, or real Pico hardware.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
