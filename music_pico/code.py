"""K-ISAAC 1000 AM - music Pico (AM transmitter).

Copy this file (as code.py), songs.py, and nothing else to the music Pico.
The radio signal comes out of GP15 (physical pin 20). Attach a 20 to 40 cm
plain jumper wire there as the antenna. No extra libraries are needed.

The carrier is made by a PIO state machine. Each 32-bit word sent to the PIO
is (number_of_carrier_cycles << 1) | carrier_on. One carrier cycle is one
loop pass: 4 state-machine clocks, with the pin high for 2 clocks and low
for 2 clocks (50% duty). At the default 1 MHz carrier, one cycle is 1 us.
"Carrier off" holds the pin low for the same number of clocks. Switching the
carrier on and off at audio rates is AM: the old radio hears the notes.

PIO words go to the PIO through DMA (background_write). Python builds the
next small buffer while DMA plays the current one, so the sound stays smooth
and the UART is checked often.
"""

import array
import time

import board
import busio
import rp2pio
import supervisor

import songs

# ---------------------------------------------------------------------------
# CARRIER FREQUENCY
# Change CARRIER_HZ below to move the station. Good choices are 953_000 Hz to
# 1_050_000 Hz. The station name says "1000 AM", so the default is 1_000_000 Hz
# (1000 kHz). If a real station or noise is on 1000 kHz, try 990_000 or
# 1_010_000 Hz and tune the radio there. The note timing adjusts automatically.
# ---------------------------------------------------------------------------
CARRIER_HZ = 1_000_000

# The PIO makes one carrier cycle every 4 state-machine clocks (2 high, 2 low).
PIO_FREQUENCY_HZ = CARRIER_HZ * 4

# Pins on the music Pico (physical pin numbers in the README).
ANTENNA_PIN = board.GP15        # physical pin 20: antenna wire goes here
UART_TX_PIN = board.GP0         # physical pin 1  (goes to DJ Pico GP1/pin 2)
UART_RX_PIN = board.GP1         # physical pin 2  (comes from DJ Pico GP0/pin 1)
UART_BAUDRATE = 115200

# Sound settings.
DEFAULT_SONG = 1                # 1 = first song in songs.py
NOTE_GAP_MS = 10                # short quiet gap inside each note slot
NOTE_ENV_MS = 12                # soft attack and release
SONG_LOOP_GAP_MS = 700          # pause after a song before it loops
JINGLE_GAP_MS = 22
JINGLE_ENV_MS = 8
VOICE_GAP_MS = 28
VOICE_ENV_MS = 6
BREAK_LEAD_MS = 160             # silence before the jingle (clean pause)
BREAK_PAUSE_MS = 120            # silence between jingle and DJ voice
BREAK_TAIL_MS = 300             # silence after the DJ voice
VOLUME_STEPS = 8                # envelope softness (8 = smooth enough)
CHUNK_WORDS = 32                # most words in one DMA buffer
CHUNK_MAX_US = 40000            # aim for <= 40 ms per buffer (fast break start)
MAX_QUIET_WORD_US = 30000       # split long rests so commands are read quickly
RX_LINE_MAX = 320
RX_TIMEOUT_S = 1.5              # drop a half-received line if the DJ is unplugged

# Protocol limits. These match dj_pico/code.py.
MAX_BLIPS = 48
MIN_BLIP_MS = 20
MAX_BLIP_MS = 250
MIN_VOICE_HZ = 160
MAX_VOICE_HZ = 1600

# PIO program (13 instructions, assembled by hand for built-in rp2pio).
#
#   start:
#       pull block          ; wait for the next 32-bit word
#       out x, 1            ; X = carrier_on bit (bit 0 of the word)
#       out y, 31           ; Y = number of carrier cycles (at 1 MHz, = us)
#       jmp !x, quiet       ; X == 0 -> silence
#   loud:
#       set pins, 1 [1]     ; pin high for 2 clocks (0.5 us at 4 MHz)
#       set pins, 0         ; pin low for 1 clock
#       jmp y--, loud       ; pin low for 1 clock -> 1 MHz, 50% duty
#       jmp start
#   quiet:
#       set pins, 0
#       nop
#       nop
#       jmp y--, quiet
#       jmp start
#
# Every JMP takes one PIO clock, the same as every other instruction. A taken
# "jmp y--" is 1 clock and leaves Y one smaller. The loop always runs Y times.
CARRIER_PROGRAM = array.array('H', (
    0x80a0,  #  0: pull block
    0x6021,  #  1: out x, 1
    0x605f,  #  2: out y, 31
    0x0028,  #  3: jmp !x, 8 (quiet)
    0xe101,  #  4: set pins, 1 [1]
    0xe000,  #  5: set pins, 0
    0x0084,  #  6: jmp y--, 4 (loud)
    0x0000,  #  7: jmp 0 (start)
    0xe000,  #  8: set pins, 0
    0xa042,  #  9: nop
    0xa042,  # 10: nop
    0x0088,  # 11: jmp y--, 8 (quiet)
    0x0000,  # 12: jmp 0 (start)
))

# Station jingles. Each item is (frequency_hz, slot_ms).
JINGLES = (
    (),
    ((587, 130), (698, 130), (880, 130), (1175, 260)),            # 1: station ID
    ((698, 90), (880, 90), (1047, 90), (880, 90), (1175, 200)),   # 2: "now" riff
)


def log(message):
    """Print over USB only when a USB host is connected.

    The music Pico is normally powered from the DJ Pico, so its USB port may
    not be plugged into a computer. Skipping USB prints when nobody is there
    keeps the music running.
    """
    try:
        if supervisor.runtime.usb_connected:
            print(message)
    except Exception:
        pass


def open_uart():
    """Open the link to the DJ Pico. A large receive buffer holds long lines."""
    return busio.UART(
        UART_TX_PIN,
        UART_RX_PIN,
        baudrate=UART_BAUDRATE,
        timeout=0,
        receiver_buffer_size=1024,
    )


def create_transmitter():
    """Start the PIO state machine. The antenna pin starts low."""
    return rp2pio.StateMachine(
        CARRIER_PROGRAM,
        frequency=PIO_FREQUENCY_HZ,
        first_set_pin=ANTENNA_PIN,
        set_pin_count=1,
        initial_set_pin_state=0,
        initial_set_pin_direction=0x1,
        wait_for_txstall=False,
    )


def song_events(notes):
    """Turn (frequency_hz, duration_ms) notes into sound events.

    A note with frequency 0 is a rest. Inside every note slot the player adds
    a small quiet gap and a soft attack/release.
    """
    events = []
    for note in notes:
        freq, duration_ms = note[0], note[1]
        if freq > 0:
            events.append((freq, duration_ms, NOTE_GAP_MS, NOTE_ENV_MS))
        else:
            events.append((0, duration_ms, 0, 0))
    events.append((0, SONG_LOOP_GAP_MS, 0, 0))
    return events


def break_events(jingle_id, blip_ms, freqs):
    """Build one station break: silence, jingle, pause, robot voice, silence."""
    events = [(0, BREAK_LEAD_MS, 0, 0)]
    for freq, duration_ms in JINGLES[jingle_id]:
        events.append((freq, duration_ms, JINGLE_GAP_MS, JINGLE_ENV_MS))
    events.append((0, BREAK_PAUSE_MS, 0, 0))
    gap_ms = VOICE_GAP_MS
    if gap_ms > blip_ms // 2:
        gap_ms = blip_ms // 2
    for freq in freqs:
        events.append((freq, blip_ms, gap_ms, VOICE_ENV_MS))
    events.append((0, BREAK_TAIL_MS, 0, 0))
    return events


def cycles_for_us(us):
    """Convert a time in microseconds to carrier cycles at CARRIER_HZ.

    At the default 1 MHz this returns the same number. At another carrier
    frequency it keeps notes and gaps at the right length in time.
    """
    cycles = (us * CARRIER_HZ + 500000) // 1000000
    if cycles < 1:
        cycles = 1
    return cycles


def tone_chunks(events, loop=False):
    """Yield small array('I') chunks of PIO words for a list of sound events.

    Event = (frequency_hz, duration_ms, gap_ms, envelope_ms).
    Frequency 0 makes a quiet rest for duration_ms. If loop is True, the list
    repeats forever. A buffer is yielded when it reaches CHUNK_WORDS,
    CHUNK_MAX_US, or the end of a note.
    """
    buf = array.array('I')
    buf_us = 0

    while True:
        for event in events:
            freq = event[0]
            duration_ms = event[1]
            gap_ms = event[2]
            env_ms = event[3]

            if freq <= 0:
                quiet_us = duration_ms * 1000
                if quiet_us < 1:
                    quiet_us = 1
                while quiet_us > 0:
                    piece = quiet_us
                    if piece > MAX_QUIET_WORD_US:
                        piece = MAX_QUIET_WORD_US
                    buf.append(cycles_for_us(piece) << 1)   # carrier off
                    buf_us += piece
                    quiet_us -= piece
                    if len(buf) >= CHUNK_WORDS or buf_us >= CHUNK_MAX_US:
                        yield buf
                        buf = array.array('I')
                        buf_us = 0
                continue

            # Keep the rhythm of the note slot: sound + gap = duration_ms.
            max_gap = (duration_ms - 1) // 3
            if gap_ms > max_gap:
                gap_ms = max_gap
            if gap_ms < 0:
                gap_ms = 0
            sound_ms = duration_ms - gap_ms
            if sound_ms < 1:
                sound_ms = 1

            env = env_ms
            if env > sound_ms // 3:
                env = sound_ms // 3
            if env < 1:
                env = 1

            sound_us = sound_ms * 1000
            env_us = env * 1000
            half_us = int(500000.0 / freq + 0.5)
            if half_us < 20:
                half_us = 20

            elapsed = 0
            while elapsed < sound_us:
                dur = half_us
                if elapsed + dur > sound_us:
                    dur = sound_us - elapsed

                # Soft envelope: 1..VOLUME_STEPS. A lower level switches the
                # carrier on for a smaller part of each audio half-cycle.
                if elapsed < env_us:
                    level = 1 + (elapsed * VOLUME_STEPS) // env_us
                elif sound_us - elapsed <= env_us:
                    level = 1 + ((sound_us - elapsed) * VOLUME_STEPS) // env_us
                else:
                    level = VOLUME_STEPS
                if level > VOLUME_STEPS:
                    level = VOLUME_STEPS
                if level < 1:
                    level = 1

                on_us = (dur * level) // VOLUME_STEPS
                if on_us > 0:
                    buf.append((cycles_for_us(on_us) << 1) | 1)   # carrier on
                    buf_us += on_us
                    if len(buf) >= CHUNK_WORDS or buf_us >= CHUNK_MAX_US:
                        yield buf
                        buf = array.array('I')
                        buf_us = 0
                off_us = dur - on_us
                if off_us > 0:
                    buf.append(cycles_for_us(off_us) << 1)        # carrier off
                    buf_us += off_us
                    if len(buf) >= CHUNK_WORDS or buf_us >= CHUNK_MAX_US:
                        yield buf
                        buf = array.array('I')
                        buf_us = 0
                elapsed += dur

            gap_us = gap_ms * 1000
            if gap_us > 0:
                buf.append(cycles_for_us(gap_us) << 1)        # small quiet gap
                buf_us += gap_us
                if len(buf) >= CHUNK_WORDS or buf_us >= CHUNK_MAX_US:
                    yield buf
                    buf = array.array('I')
                    buf_us = 0

            # Flush at the end of every note, even for a tiny leftover.
            if len(buf) > 0:
                yield buf
                buf = array.array('I')
                buf_us = 0

        # Flush the last piece of a trailing rest before a break finishes.
        if len(buf) > 0:
            yield buf
            buf = array.array('I')
            buf_us = 0

        if not loop:
            return


def parse_song(line):
    """Return a song number from 'SONG 2', or None if the line is not valid."""
    parts = line.split()
    if len(parts) != 2 or parts[0].upper() != "SONG":
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def parse_break(line):
    """Return (jingle_id, blip_ms, freqs) from a BREAK line, or None."""
    parts = line.split()
    if len(parts) < 3 or parts[0].upper() != "BREAK":
        return None
    if len(parts) - 3 > MAX_BLIPS:
        return None
    try:
        jingle_id = int(parts[1])
        blip_ms = int(parts[2])
    except ValueError:
        return None
    if jingle_id < 1 or jingle_id >= len(JINGLES):
        return None
    if blip_ms < MIN_BLIP_MS or blip_ms > MAX_BLIP_MS:
        return None
    freqs = []
    for text in parts[3:]:
        try:
            freq = int(text)
        except ValueError:
            return None
        if freq < MIN_VOICE_HZ or freq > MAX_VOICE_HZ:
            return None
        freqs.append(freq)
    return (jingle_id, blip_ms, freqs)


class ChunkStream:
    """A sound generator plus one prefetched buffer waiting for DMA."""

    def __init__(self, generator):
        self.generator = generator
        self.buffer = None
        self.exhausted = False
        self.pull()

    def pull(self):
        if self.buffer is None and not self.exhausted:
            try:
                self.buffer = next(self.generator)
            except StopIteration:
                self.buffer = None
                self.exhausted = True
        return self.buffer

    def take(self):
        buf = self.buffer
        self.buffer = None
        return buf


class MusicStation:
    """Plays songs and inserts station breaks when the DJ asks."""

    def __init__(self, uart, transmitter):
        self.uart = uart
        self.transmitter = transmitter
        self.song_index = 0
        self.mode = "music"             # "music" or "break"
        self.music_stream = None        # ChunkStream for the current song
        self.break_stream = None        # ChunkStream for the active break
        self.break_info = None          # dict for the active break, if any
        self.breaks_played = 0
        self.dma_buffer = None          # buffer the DMA is reading (keep it alive)

        self._rx = bytearray()
        self._rx_overflow = False
        self._rx_last = 0.0

        self.set_song(DEFAULT_SONG, announce=False)
        self._log_ready()

    def _log_ready(self):
        song = songs.SONGS[self.song_index]
        note_count = 0
        for freq, _duration in song["notes"]:
            if freq > 0:
                note_count += 1
        log("[music] K-ISAAC music Pico ready")
        log("[music] antenna GP15 (pin 20), carrier %d Hz, UART %d baud" %
            (CARRIER_HZ, UART_BAUDRATE))
        log("[music] playing song %d: %s (%d notes)" %
            (self.song_index + 1, song["name"], note_count))

    def _new_music_stream(self):
        song = songs.SONGS[self.song_index]
        events = song_events(song["notes"])
        self.music_stream = ChunkStream(tone_chunks(events, loop=True))

    def set_song(self, number, announce=True):
        """Switch songs. The new song starts at its first note."""
        if number < 1 or number > len(songs.SONGS):
            log("[music] song %d does not exist; ignored" % number)
            return False
        self.song_index = number - 1
        self._new_music_stream()
        if announce:
            song = songs.SONGS[self.song_index]
            note_count = 0
            for freq, _duration in song["notes"]:
                if freq > 0:
                    note_count += 1
            log("[music] song %d: %s (%d notes)" %
                (number, song["name"], note_count))
        return True

    def start_break(self, jingle_id, blip_ms, freqs):
        """Pause the music and start a jingle + robot voice + resume."""
        if self.mode == "break":
            log("[music] already in a break; new BREAK ignored")
            return False
        self.mode = "break"
        self.breaks_played += 1
        self.break_info = {
            "jingle": jingle_id,
            "blip_ms": blip_ms,
            "freqs": freqs,
            "number": self.breaks_played,
        }
        events = break_events(jingle_id, blip_ms, freqs)
        self.break_stream = ChunkStream(tone_chunks(events, loop=False))
        log("[music] break %d: music paused, jingle %d, %d voice blips" %
            (self.breaks_played, jingle_id, len(freqs)))
        return True

    def handle_line(self, line):
        """Handle one complete command line from the DJ Pico."""
        line = line.strip()
        if not line:
            return

        upper = line.upper()
        if upper.startswith("SONG"):
            number = parse_song(line)
            if number is None:
                log("[music] bad SONG line ignored")
            else:
                self.set_song(number)
            return

        if upper.startswith("BREAK"):
            spec = parse_break(line)
            if spec is None:
                log("[music] bad BREAK line ignored")
            else:
                self.start_break(spec[0], spec[1], spec[2])
            return

        log("[music] unknown line ignored: %s" % line[:40])

    def poll_uart(self):
        """Read available UART bytes without ever waiting for the DJ."""
        data = self.uart.read(128)
        now = time.monotonic()
        if data:
            self._rx_last = now
            for byte in data:
                if byte == 10 or byte == 13:        # newline or carriage return
                    if self._rx_overflow:
                        self._rx = bytearray()
                        self._rx_overflow = False
                        log("[music] overlong line dropped")
                    elif len(self._rx) > 0:
                        line = bytes(self._rx).decode("ascii")
                        self._rx = bytearray()
                        self.handle_line(line)
                elif 32 <= byte < 127:              # printable ASCII
                    if len(self._rx) < RX_LINE_MAX:
                        self._rx.append(byte)
                    else:
                        self._rx_overflow = True
        elif len(self._rx) > 0 and (now - self._rx_last) > RX_TIMEOUT_S:
            # A half-received line is cleared after a short timeout, so an
            # unplugged DJ Pico can never leave stale bytes in the buffer.
            self._rx = bytearray()
            self._rx_overflow = False

    def _dma_pending(self):
        """Number of DMA buffers still being copied to the PIO FIFO."""
        try:
            return self.transmitter.pending_write
        except AttributeError:
            return self.transmitter.pending

    def _start_dma(self, buf):
        """Hand one buffer to DMA. Returns at once; DMA runs in the background."""
        self.transmitter.background_write(once=buf)
        self.dma_buffer = buf

    def step(self):
        """Do one small slice of work. Called forever by main()."""
        self.poll_uart()

        if self._dma_pending() == 0:
            # DMA has copied the last buffer into the PIO FIFO and no longer
            # reads it. The FIFO may still hold a few words of audio.
            self.dma_buffer = None

        if self.dma_buffer is None:
            started = False
            if self.mode == "break":
                buf = self.break_stream.take()
                if buf is not None:
                    self._start_dma(buf)
                    started = True
                elif self.break_stream.exhausted:
                    # All break audio is queued. Go straight back to music;
                    # its first words line up behind the break tail in the FIFO.
                    self.mode = "music"
                    self.break_stream = None
                    self.break_info = None
                    song = songs.SONGS[self.song_index]
                    log("[music] break done; back to song %d: %s" %
                        (self.song_index + 1, song["name"]))

            if not started and self.mode == "music":
                buf = self.music_stream.take()
                if buf is None:
                    # Songs loop forever, so this is only a safety net.
                    self._new_music_stream()
                    buf = self.music_stream.take()
                self._start_dma(buf)

        # Build the next buffer while DMA plays the current one.
        if self.mode == "break":
            self.break_stream.pull()
        else:
            self.music_stream.pull()


def main():
    uart = open_uart()
    transmitter = create_transmitter()
    station = MusicStation(uart, transmitter)
    while True:
        station.step()


if __name__ == "__main__":
    main()
