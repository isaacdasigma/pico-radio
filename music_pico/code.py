"""K-ISAAC 1000 AM - music Pico (AM transmitter).

Paste this whole file into CIRCUITPY/code.py on the music Pico, and put your
.mid files in the midi folder. The radio signal comes out of GP15 (physical
pin 20). Attach a 20 to 40 cm plain jumper wire there as the antenna. Only
/code.py and /midi/*.mid are needed on the music Pico.

At boot this file lists the .mid files in /midi in sorted order, picks the
first one (or preferred.mid if it exists), parses it once with
adafruit_midi_parser, and copies only compact note arrays into RAM. The
parser and its events are deleted and gc.collect() runs before playback.

The Adafruit MIDI parser (adafruit_midi_parser 1.3.0, MIT license) is built
into this file, so no /lib folder is needed.

If /midi is missing or empty, or no .mid file can be read, the Music Pico
prints a clear message over USB serial and stays running idle. It checks
/midi again about once per second, so a .mid file added later starts playing
without a reset.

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
import gc
import os
import time

import board
import busio
import rp2pio
import supervisor

# ---------------------------------------------------------------------------
# Embedded copy of Adafruit's adafruit_midi_parser 1.3.0 (MIT license).
# The library code is unmodified. It is placed inside this file so the Music
# Pico needs only /code.py and /midi/*.mid.
# ---------------------------------------------------------------------------
# SPDX-FileCopyrightText: Copyright (c) 2025 Liz Clark for Adafruit Industries
#
# SPDX-License-Identifier: MIT
"""
`adafruit_midi_parser`
================================================================================

CircuitPython helper for parsing MIDI files

This library provides classes for parsing and playing Standard MIDI Files (SMF) in CircuitPython.
It supports Format 0 (single track) and Format 1 (multiple tracks) MIDI files, and provides
a flexible playback system that can be extended for custom MIDI applications.

* Author(s): Liz Clark

Implementation Notes
--------------------

**Software and Dependencies:**

* Adafruit CircuitPython firmware for the supported boards:
  https://circuitpython.org/downloads
"""

try:
    from typing import Any, BinaryIO, Dict, List, Optional, Tuple, Union
except ImportError:
    pass
import time

__version__ = "1.3.0"
__repo__ = "https://github.com/adafruit/Adafruit_CircuitPython_MIDI_Parser.git"


class MIDIParseError(Exception):
    """Exception raised when there's an error parsing a MIDI file."""

    pass


class MIDIParser:
    """
    Class for parsing and playing Standard MIDI files.
    Supports Format 0 (single track) and Format 1 (multiple tracks) MIDI files.

    :param str filename: Path to the MIDI file
    """

    def __init__(self) -> None:
        """
        Initialize the MIDI parser.

        :param str filename: Path to the MIDI file
        """
        self._filename: Optional[str] = None
        self._events: List[Dict[str, Any]] = []
        self._tempo: int = 500000  # Default tempo (microseconds per quarter note)
        self._ticks_per_beat: int = 480  # Default time division
        self._current_event_index: int = 0
        self._format_type: int = 0
        self._num_tracks: int = 0
        self._parsed: bool = False
        self._last_absolute_time: int = 0

    @property
    def filename(self) -> str:
        """The filename of the MIDI file being parsed."""
        return self._filename

    @property
    def events(self) -> List[Dict[str, Any]]:
        """List of all MIDI events in the file, sorted by absolute time."""
        return self._events

    @property
    def tempo(self) -> int:
        """
        Current tempo in microseconds per quarter note.
        Default is 500,000 (120 BPM).
        """
        return self._tempo

    @tempo.setter
    def tempo(self, value: int) -> None:
        if value <= 0:
            raise ValueError("Tempo must be a positive number of microseconds per quarter note")
        self._tempo = value

    @property
    def ticks_per_beat(self) -> int:
        """
        Number of ticks per quarter note (time division) from the MIDI file.
        """
        return self._ticks_per_beat

    @property
    def format_type(self) -> int:
        """
        MIDI file format type (0, 1, or 2).
        0 = single track, 1 = multiple tracks, 2 = multiple songs
        """
        return self._format_type

    @property
    def num_tracks(self) -> int:
        """Number of tracks in the MIDI file."""
        return self._num_tracks

    @property
    def parsed(self) -> bool:
        """Whether the MIDI file has been successfully parsed."""
        return self._parsed

    @property
    def current_event_index(self) -> int:
        """Index of the next event to be played."""
        return self._current_event_index

    @property
    def current_event(self) -> Optional[Dict[str, Any]]:
        """
        The current event to be played, or None if at the end.
        Does not advance the event index.

        :return: A dictionary containing event data or None if at the end of events
        :rtype: Optional[Dict[str, Any]]
        """
        if self._current_event_index < len(self._events):
            return self._events[self._current_event_index]
        return None

    @property
    def next_event(self) -> Optional[Dict[str, Any]]:
        """
        The next event to be played, or None if at the end.
        Advances the event index.

        :return: A dictionary containing event data or None if at the end of events
        :rtype: Optional[Dict[str, Any]]
        """
        event = self.current_event
        if event:
            self._current_event_index += 1
        return event

    @property
    def more_events(self) -> bool:
        """Whether there are more events to be played."""
        return self._current_event_index < len(self._events)

    @property
    def bpm(self) -> float:
        """
        Current tempo in beats per minute (BPM).

        :return: The current BPM calculated from the tempo
        :rtype: float
        """
        return 60000000 / self._tempo

    @bpm.setter
    def bpm(self, value: float) -> None:
        if value <= 0:
            raise ValueError("BPM must be a positive number")
        self._tempo = round(60000000 / value)

    @property
    def note_count(self) -> int:
        """
        Number of note-on events in the MIDI file.

        :return: Count of note-on events
        :rtype: int
        """
        return sum(1 for e in self._events if e["type"] == "note_on")

    @staticmethod
    def _read_variable_length(data: bytes, offset: int) -> Tuple[int, int]:
        """
        Read a variable length quantity from the data starting at offset.

        :param bytes data: MIDI file data
        :param int offset: Current offset into the data
        :return: A tuple containing (value, new_offset)
        :rtype: Tuple[int, int]
        :raises MIDIParseError: If the variable length value is invalid or extends beyond the data
        """
        value = 0
        byte_count = 0
        while byte_count < 4:  # Prevent infinite loop
            if offset >= len(data):
                raise MIDIParseError(
                    f"Variable length value extends beyond data at offset {offset}"
                )
            byte = data[offset]
            offset += 1
            value = (value << 7) | (byte & 0x7F)
            byte_count += 1
            if not (byte & 0x80):
                break
        return value, offset

    def clear(self) -> None:
        """
        Clear all parsed data and reset the parser state.
        """
        self._filename = None
        self._events = []
        self._tempo = 500000  # Default tempo
        self._ticks_per_beat = 480  # Default division
        self._current_event_index = 0
        self._format_type = 0
        self._num_tracks = 0
        self._parsed = False
        self._last_absolute_time = 0

    def parse(self, filename: str, debug: bool = False) -> bool:  # noqa: PLR0912 PLR0915 PLR0914
        """
        Parse the MIDI file and extract events.

        :param bool debug: Whether to print detailed parsing information
        :return: True if parsing was successful
        :rtype: bool
        :raises MIDIParseError: If the file doesn't exist or is not a valid MIDI file
        """
        self.clear()
        self._filename = filename
        try:  # noqa: PLR1702
            with open(self._filename, "rb") as file:
                data = file.read()
            if len(data) < 14:
                raise MIDIParseError("File too short to be a valid MIDI file")
            if data[0:4] != b"MThd":
                raise MIDIParseError("Not a valid MIDI file - missing MThd header")
            # header_length = (data[4] << 24) | (data[5] << 16) | (data[6] << 8) | data[7]
            self._format_type = (data[8] << 8) | data[9]
            self._num_tracks = (data[10] << 8) | data[11]
            self._ticks_per_beat = (data[12] << 8) | data[13]
            if debug:
                print(
                    f"Format: {self._format_type}, Tracks: {self._num_tracks},"
                    + f"Ticks per beat: {self._ticks_per_beat}"
                )
            offset = 14
            for track_num in range(self._num_tracks):
                if debug:
                    print(f"Parsing track {track_num + 1}")
                if offset + 8 > len(data):
                    raise MIDIParseError(
                        f"Unexpected end of file while reading track {track_num + 1}"
                    )
                if data[offset : offset + 4] != b"MTrk":
                    if debug:
                        print(f"Track {track_num + 1} chunk not found at offset {offset}")
                    next_track = data.find(b"MTrk", offset)
                    if next_track >= 0:
                        offset = next_track
                    else:
                        raise MIDIParseError(f"Could not find track {track_num + 1}")
                track_length = (
                    (data[offset + 4] << 24)
                    | (data[offset + 5] << 16)
                    | (data[offset + 6] << 8)
                    | data[offset + 7]
                )
                if debug:
                    print(f"Track length: {track_length} bytes")
                track_start = offset + 8
                track_end = track_start + track_length
                if track_end > len(data):
                    raise MIDIParseError(
                        f"Track {track_num + 1} extends beyond file end: {track_end} > {len(data)}"
                    )
                offset = track_start
                absolute_time = 0
                last_status = 0
                while offset < track_end:
                    delta_time, offset = self._read_variable_length(data, offset)
                    absolute_time += delta_time
                    if offset >= len(data):
                        raise MIDIParseError(f"Reached end of file unexpectedly at offset {offset}")
                    if data[offset] & 0x80:
                        status = data[offset]
                        offset += 1
                        last_status = status
                    else:
                        status = last_status
                    if offset >= len(data):
                        raise MIDIParseError(
                            f"Reached end of file after status byte at offset {offset}"
                        )
                    event_type = status & 0xF0
                    channel = status & 0x0F
                    if event_type == 0x80:
                        if offset + 1 >= len(data):
                            raise MIDIParseError(f"Incomplete Note Off event at offset {offset}")
                        note = data[offset]
                        velocity = data[offset + 1]
                        offset += 2
                        self._events.append(
                            {
                                "type": "note_off",
                                "delta": delta_time,
                                "absolute": absolute_time,
                                "track": track_num,
                                "channel": channel,
                                "note": note,
                                "velocity": velocity,
                            }
                        )
                        if debug:
                            print(
                                f"Note Off: note={note}, velocity={velocity}, time={absolute_time}"
                            )
                    elif event_type == 0x90:
                        if offset + 1 >= len(data):
                            raise MIDIParseError(f"Incomplete Note On event at offset {offset}")
                        note = data[offset]
                        velocity = data[offset + 1]
                        offset += 2
                        if velocity == 0:
                            self._events.append(
                                {
                                    "type": "note_off",
                                    "delta": delta_time,
                                    "absolute": absolute_time,
                                    "track": track_num,
                                    "channel": channel,
                                    "note": note,
                                    "velocity": 0,
                                }
                            )
                            if debug:
                                print(
                                    "Note Off (via note-on velocity=0):"
                                    + f"note={note}, time={absolute_time}"
                                )
                        else:
                            self._events.append(
                                {
                                    "type": "note_on",
                                    "delta": delta_time,
                                    "absolute": absolute_time,
                                    "track": track_num,
                                    "channel": channel,
                                    "note": note,
                                    "velocity": velocity,
                                }
                            )
                            if debug:
                                print(
                                    f"Note On: note={note},"
                                    + f"velocity={velocity}, time={absolute_time}"
                                )
                    elif event_type == 0xB0:
                        if offset + 1 >= len(data):
                            raise MIDIParseError(f"Incomplete Controller event at offset {offset}")
                        controller = data[offset]
                        value = data[offset + 1]
                        offset += 2
                        self._events.append(
                            {
                                "type": "controller",
                                "delta": delta_time,
                                "absolute": absolute_time,
                                "track": track_num,
                                "channel": channel,
                                "controller": controller,
                                "value": value,
                            }
                        )
                    elif event_type == 0xC0:
                        if offset >= len(data):
                            raise MIDIParseError(
                                f"Incomplete Program Change event at offset {offset}"
                            )
                        program = data[offset]
                        offset += 1
                        self._events.append(
                            {
                                "type": "program_change",
                                "delta": delta_time,
                                "absolute": absolute_time,
                                "track": track_num,
                                "channel": channel,
                                "program": program,
                            }
                        )
                    elif event_type == 0xE0:
                        if offset + 1 >= len(data):
                            raise MIDIParseError(f"Incomplete Pitch Bend event at offset {offset}")
                        lsb = data[offset]
                        msb = data[offset + 1]
                        offset += 2
                        value = (msb << 7) | lsb
                        self._events.append(
                            {
                                "type": "pitch_bend",
                                "delta": delta_time,
                                "absolute": absolute_time,
                                "track": track_num,
                                "channel": channel,
                                "value": value,
                            }
                        )
                    elif status == 0xFF:
                        if offset >= len(data):
                            raise MIDIParseError(f"Incomplete Meta event at offset {offset}")
                        meta_type = data[offset]
                        offset += 1
                        if offset >= len(data):
                            raise MIDIParseError(f"Incomplete Meta event length at offset {offset}")
                        length, offset = self._read_variable_length(data, offset)
                        if offset + length > len(data):
                            raise MIDIParseError(
                                "Meta event extends beyond file end:"
                                + f"{offset + length} > {len(data)}"
                            )
                        if meta_type == 0x51 and length == 3:
                            self._tempo = (
                                (data[offset] << 16) | (data[offset + 1] << 8) | data[offset + 2]
                            )
                            self._events.append(
                                {
                                    "type": "tempo",
                                    "delta": delta_time,
                                    "absolute": absolute_time,
                                    "track": track_num,
                                    "tempo": self._tempo,
                                }
                            )
                            if debug:
                                print(f"Tempo: {self._tempo} microseconds per quarter note")
                        elif meta_type == 0x2F:
                            self._events.append(
                                {
                                    "type": "end_of_track",
                                    "delta": delta_time,
                                    "absolute": absolute_time,
                                    "track": track_num,
                                }
                            )
                            if debug:
                                print(f"End of Track {track_num}")
                        offset += length
                    elif status in {0xF0, 0xF7}:
                        if offset >= len(data):
                            raise MIDIParseError(f"Incomplete SysEx event at offset {offset}")
                        length, offset = self._read_variable_length(data, offset)
                        if offset + length > len(data):
                            raise MIDIParseError(
                                "SysEx event extends beyond file end:"
                                + f"{offset + length} > {len(data)}"
                            )
                        offset += length
                    else:
                        raise MIDIParseError(
                            f"Unknown event type: {hex(status)} at offset {offset - 1}"
                        )
                offset = track_end
            self._events.sort(key=lambda x: x["absolute"])
            self._parsed = len(self._events) > 0
            if not self._parsed:
                raise MIDIParseError("No valid MIDI events found in file")
        except Exception as e:
            raise MIDIParseError(f"Error parsing MIDI file: {e}") from e

    def reset(self) -> None:
        """
        Reset playback to the beginning of the file.

        This resets the current event index and absolute time tracking.
        """
        self._current_event_index = 0
        self._last_absolute_time = 0

    def calculate_delay(self, event: Dict[str, Any]) -> float:
        """
        Calculate the delay in seconds until the next event.

        :param dict event: The current event
        :return: Delay in seconds until the next event
        :rtype: float
        """
        if self._current_event_index < len(self._events):
            next_event = self._events[self._current_event_index]
            time_diff = next_event["absolute"] - event["absolute"]
            if time_diff > 0:
                return (time_diff / self._ticks_per_beat) * (self._tempo / 1000000)
        return 0.1


class MIDIPlayer:
    """
    Class for playing MIDI files with timing control.
    Subclass this and override the event handler methods to customize behavior.

    :param MIDIParser midi_parser: A MIDIParser instance with a parsed MIDI file
    """

    def __init__(self, midi_parser: MIDIParser) -> None:
        """
        Initialize the MIDI player.

        :param MIDIParser midi_parser: A MIDIParser instance
        :raises MIDIParseError: If the provided parser hasn't parsed a file yet
        """
        if not midi_parser.parsed:
            raise MIDIParseError("MIDI parser must parse a file before creating a player")

        self._parser: MIDIParser = midi_parser
        self._playing: bool = False
        self._last_event_time: float = 0
        self._next_event_delay: float = 0
        self._loop_playback: bool = False
        self._finished: bool = False
        self._restart_delay: float = 3.0

    @property
    def restart_delay(self) -> float:
        """
        Delay in seconds before restarting playback when looping.
        Default is 3.0 seconds.
        """
        return self._restart_delay

    @restart_delay.setter
    def restart_delay(self, delay: float) -> None:
        """
        The delay in seconds before restarting playback when looping.

        :param float delay: Delay in seconds (minimum 0.1s)
        """
        self._restart_delay = max(0.1, float(delay))  # Minimum 0.1 second

    @property
    def playing(self) -> bool:
        """Whether the player is currently playing."""
        return self._playing

    @property
    def parser(self) -> MIDIParser:
        """The MIDIParser instance used by this player."""
        return self._parser

    @property
    def loop_playback(self) -> bool:
        """Whether playback should automatically loop when finished."""
        return self._loop_playback

    @loop_playback.setter
    def loop_playback(self, value: bool) -> None:
        """

        :param bool value: True to enable looping, False to disable
        """
        self._loop_playback = bool(value)

    @property
    def finished(self) -> bool:
        """Whether playback has completed (and not set to loop)."""
        return self._finished

    def stop(self) -> None:
        """
        Stop playback.

        This halts playback completely. Use reset() on the parser to
        return to the beginning of the file.
        """
        self._playing = False

    def pause(self) -> None:
        """
        Pause playback.

        Temporarily stops playback, which can be resumed from the current position.
        """
        self._playing = False

    def resume(self) -> None:
        """
        Resume playback from current position.

        If playback has finished, call reset() on the parser first to restart from the beginning.
        """
        if not self._playing and not self._finished:
            self._playing = True
            self._last_event_time = time.monotonic()

    def on_note_on(self, note: int, velocity: int, channel: int) -> None:
        """
        Called when a note-on event is processed.

        Override this method in a subclass to handle note-on events.

        :param int note: MIDI note number (0-127)
        :param int velocity: Note velocity (0-127)
        :param int channel: MIDI channel (0-15)
        """
        pass

    def on_note_off(self, note: int, velocity: int, channel: int) -> None:
        """
        Called when a note-off event is processed.

        Override this method in a subclass to handle note-off events.

        :param int note: MIDI note number (0-127)
        :param int velocity: Note velocity (0-127)
        :param int channel: MIDI channel (0-15)
        """
        pass

    def on_tempo_change(self, tempo: int) -> None:
        """
        Called when a tempo change event is processed.

        Override this method in a subclass to handle tempo changes.

        :param int tempo: New tempo in microseconds per quarter note
        """
        pass

    def on_end_of_track(self, track: int) -> None:
        """
        Called when an end-of-track event is processed.

        Override this method in a subclass to handle end-of-track events.

        :param int track: Track number, or -1 for end of all tracks
        """
        pass

    def on_playback_complete(self) -> None:
        """
        Called when playback reaches the end of the file.

        Override this method in a subclass to handle playback completion.
        If loop_playback is True, playback will restart automatically
        after this method returns.
        """
        pass

    def on_controller(self, controller: int, value: int, channel: int) -> None:
        """
        Called when a controller event is processed.

        Override this method in a subclass to handle controller events.

        :param int controller: Controller number
        :param int value: Controller value
        :param int channel: MIDI channel (0-15)
        """
        pass

    def on_program_change(self, program: int, channel: int) -> None:
        """
        Called when a program change event is processed.

        Override this method in a subclass to handle program change events.

        :param int program: Program number
        :param int channel: MIDI channel (0-15)
        """
        pass

    def play(self, loop: Optional[bool] = None) -> bool:  # noqa: PLR0912
        """
        Play the MIDI file. If already playing, process the next event.

        Call this method in your main loop to continuously play the MIDI file.

        :param Optional[bool] loop: Set to True to enable looping, False to disable, or None
        :return: True if an event was processed, False otherwise
        :rtype: bool
        """
        if loop is not None:
            self.loop_playback = bool(loop)
        if not self._playing:
            self._parser.reset()
            self._finished = False
            self._last_event_time = time.monotonic()
            self._next_event_delay = 0.05
            self._playing = True
        if not self._parser.parsed:
            raise MIDIParseError("Cannot play: MIDI parser must parse a file first")

        current_time = time.monotonic()
        if current_time - self._last_event_time >= self._next_event_delay:
            event = self._parser.current_event
            if event:
                current_absolute_time = event["absolute"]
                while (
                    self._parser.current_event
                    and self._parser.current_event["absolute"] == current_absolute_time
                ):
                    event = self._parser.next_event
                    if event["type"] == "note_on":
                        self.on_note_on(event["note"], event["velocity"], event["channel"])
                    elif event["type"] == "note_off":
                        self.on_note_off(event["note"], event["velocity"], event["channel"])
                    elif event["type"] == "tempo":
                        self.on_tempo_change(event["tempo"])
                    elif event["type"] == "controller":
                        self.on_controller(event["controller"], event["value"], event["channel"])
                    elif event["type"] == "program_change":
                        self.on_program_change(event["program"], event["channel"])
                    elif event["type"] == "end_of_track":
                        self.on_end_of_track(event["track"])
                if self._parser.current_event:
                    time_diff = self._parser.current_event["absolute"] - current_absolute_time
                    self._next_event_delay = (time_diff / self._parser.ticks_per_beat) * (
                        self._parser.tempo / 1000000
                    )
                else:
                    self._next_event_delay = 0.1
                self._last_event_time = current_time
            else:
                self._playing = False
                self._finished = True
                self.on_playback_complete()
                if self._loop_playback:
                    self._parser.reset()
                    self._playing = True
                    self._finished = False
                    self._last_event_time = current_time
                    self._next_event_delay = self._restart_delay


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

# MIDI files on the CIRCUITPY drive. Files are played in sorted name order.
MIDI_DIR = "/midi"
MIDI_EXTENSION = ".mid"
PREFERRED_MIDI = "preferred.mid"  # optional: start with this file at boot
IDLE_SCAN_INTERVAL_S = 1.0      # while idle, check /midi again at this rate
DRUM_CHANNEL = 9                # MIDI channel 10 (zero-based 9) is drums
REST_GAP_MS = 250.0             # gaps longer than this become (0, rest_ms) rests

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


class SongEvents:
    """Reusable iterable of sound events for one song.

    A MIDI song stores compact arrays (freqs, durations). The player never
    builds a big event list for a MIDI file.
    """

    def __init__(self, song):
        self.song = song

    def __iter__(self):
        song = self.song
        freqs = song["freqs"]
        durations = song["durations"]
        for index in range(len(freqs)):
            freq = freqs[index]
            duration_ms = durations[index]
            if freq > 0:
                yield (freq, duration_ms, NOTE_GAP_MS, NOTE_ENV_MS)
            else:
                yield (0, duration_ms, 0, 0)
        yield (0, SONG_LOOP_GAP_MS, 0, 0)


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


def _filename_only(path):
    pos = path.rfind("/")
    if pos >= 0:
        return path[pos + 1:]
    return path


def list_midi_files(midi_dir):
    """Return sorted .mid file names in midi_dir, or [] if missing."""
    try:
        entries = os.listdir(midi_dir)
    except Exception:
        return []
    files = []
    for entry in entries:
        if entry.lower().endswith(MIDI_EXTENSION):
            files.append(entry)
    files.sort()
    return files


def _scan_track_name(data):
    """Read the track name meta event from one MTrk chunk, if present."""
    pos = 0
    end = len(data)
    status = 0
    while pos < end:
        # Skip the delta time (variable-length quantity, 1 to 4 bytes).
        for _ in range(4):
            if pos >= end:
                return ""
            byte = data[pos]
            pos += 1
            if not (byte & 0x80):
                break
        if pos >= end:
            return ""
        if data[pos] & 0x80:
            status = data[pos]
            pos += 1
        if status == 0xFF:
            if pos >= end:
                return ""
            meta = data[pos]
            pos += 1
            length = 0
            for _ in range(4):
                if pos >= end:
                    return ""
                byte = data[pos]
                pos += 1
                length = (length << 7) | (byte & 0x7F)
                if not (byte & 0x80):
                    break
            if meta == 0x03:                 # track name
                try:
                    return bytes(data[pos:pos + length]).decode("utf-8", "replace").strip("\x00 ")
                except Exception:
                    return ""
            pos += length
            if meta == 0x2F:                 # end of track
                return ""
        elif status == 0xF0 or status == 0xF7:   # SysEx
            length = 0
            for _ in range(4):
                if pos >= end:
                    return ""
                byte = data[pos]
                pos += 1
                length = (length << 7) | (byte & 0x7F)
                if not (byte & 0x80):
                    break
            pos += length
        else:
            kind = status & 0xF0
            if kind == 0xC0 or kind == 0xD0:     # one data byte
                pos += 1
            else:
                pos += 2
    return ""


def _read_track_names(path):
    """Read track names with very little RAM (the parser does not keep them)."""
    names = []
    try:
        with open(path, "rb") as file:
            header = file.read(14)
            if len(header) < 14 or header[:4] != b"MThd":
                return names
            header_len = ((header[4] << 24) | (header[5] << 16) |
                          (header[6] << 8) | header[7])
            num_tracks = (header[10] << 8) | header[11]
            extra = header_len - 6
            while extra > 0:
                chunk = file.read(64 if extra > 64 else extra)
                if not chunk:
                    return names
                extra -= len(chunk)
            for _ in range(num_tracks):
                chunk_header = file.read(8)
                if len(chunk_header) < 8 or chunk_header[:4] != b"MTrk":
                    break
                length = ((chunk_header[4] << 24) | (chunk_header[5] << 16) |
                          (chunk_header[6] << 8) | chunk_header[7])
                # Track names normally come first. Read a small prefix only.
                take = 4096 if length > 4096 else length
                data = file.read(take)
                names.append(_scan_track_name(data))
                del data
                left = length - take
                while left > 0:
                    dump = file.read(1024 if left > 1024 else left)
                    if not dump:
                        break
                    left -= len(dump)
    except Exception:
        return names
    return names


def _is_memory_error(error):
    if isinstance(error, MemoryError):
        return True
    cause = getattr(error, "__cause__", None)
    if isinstance(cause, MemoryError):
        return True
    text = str(error).lower()
    return ("memoryerror" in text or "memory allocation" in text or
            "out of memory" in text)


def _extract_midi_song(events, ticks_per_beat, track_names, path):
    """Copy one lead track into compact arrays, ignoring drums channel 10."""
    if ticks_per_beat <= 0:
        raise ValueError("bad ticks per beat")

    # Count note-on events per track, skipping drums (MIDI channel 10).
    counts = {}
    for event in events:
        if event["type"] == "note_on" and event["channel"] != DRUM_CHANNEL:
            track = event["track"]
            counts[track] = counts.get(track, 0) + 1
    if not counts:
        raise ValueError("no melody notes")

    # Prefer a track named lead/melody; otherwise use the busiest track.
    lead_tracks = []
    for track in counts:
        if track < len(track_names):
            low = track_names[track].lower()
            if "lead" in low or "melody" in low:
                lead_tracks.append(track)
    pool = lead_tracks if lead_tracks else list(counts.keys())
    target = pool[0]
    for track in pool[1:]:
        if counts[track] > counts[target]:
            target = track
        elif counts[track] == counts[target] and track < target:
            target = track

    # Pair note-on and note-off events on the selected track.
    open_notes = {}
    notes = []
    order = 0
    for event in events:
        kind = event["type"]
        if kind != "note_on" and kind != "note_off":
            continue
        if event["track"] != target or event["channel"] == DRUM_CHANNEL:
            continue
        key = (event["channel"], event["note"])
        if kind == "note_on":
            stack = open_notes.get(key)
            if stack is None:
                open_notes[key] = [event["absolute"]]
            else:
                stack.append(event["absolute"])
        else:
            stack = open_notes.get(key)
            if stack:
                start_tick = stack.pop(0)
                notes.append((start_tick, event["absolute"], event["note"], order))
                order += 1
    if not notes:
        raise ValueError("no notes on lead track")

    # The Pico plays one tone at a time: keep the highest note per start tick.
    notes.sort(key=lambda item: (item[0], item[3]))
    by_start = {}
    for start_tick, end_tick, pitch, note_order in notes:
        old = by_start.get(start_tick)
        if old is None or pitch > old[2]:
            by_start[start_tick] = (start_tick, end_tick, pitch, note_order)
    selected = [by_start[tick] for tick in sorted(by_start)]

    # Tempo changes can appear on any track; the parser sorted events by time.
    tempo_events = []
    for event in events:
        if event["type"] == "tempo":
            tempo_events.append((event["absolute"], event["tempo"]))

    def tick_to_us(tick):
        total = 0.0
        last_tick = 0
        tempo = 500000
        for change_tick, new_tempo in tempo_events:
            if change_tick >= tick:
                break
            total += (change_tick - last_tick) * tempo / ticks_per_beat
            last_tick = change_tick
            tempo = new_tempo
        total += (tick - last_tick) * tempo / ticks_per_beat
        return total

    freqs = array.array('H')
    durations = array.array('I')
    note_count = 0
    for index in range(len(selected)):
        start_tick, end_tick, pitch, _note_order = selected[index]
        start_ms = tick_to_us(start_tick) / 1000.0
        end_ms = tick_to_us(end_tick) / 1000.0
        actual_ms = int(round(end_ms - start_ms))
        if actual_ms < 1:
            actual_ms = 1
        freq = int(round(440.0 * (2.0 ** ((pitch - 69) / 12.0))))

        if index + 1 < len(selected):
            next_start_ms = tick_to_us(selected[index + 1][0]) / 1000.0
            gap_ms = next_start_ms - end_ms
            if gap_ms > REST_GAP_MS:
                freqs.append(freq)
                durations.append(actual_ms)
                note_count += 1
                rest_ms = int(round(gap_ms))
                if rest_ms < 1:
                    rest_ms = 1
                freqs.append(0)
                durations.append(rest_ms)
            else:
                slot_ms = int(round(next_start_ms - start_ms))
                if slot_ms < 1:
                    slot_ms = 1
                freqs.append(freq)
                durations.append(slot_ms)
                note_count += 1
        else:
            freqs.append(freq)
            durations.append(actual_ms)
            note_count += 1
    if note_count == 0:
        raise ValueError("no playable notes")

    return {
        "name": _filename_only(path),
        "freqs": freqs,
        "durations": durations,
        "note_count": note_count,
        "rest_count": len(freqs) - note_count,
    }


def load_midi_file(path):
    """Parse one .mid file once and return compact note arrays.

    The parser and its list of event dicts are deleted before this returns,
    so the large parse data is not kept in RAM while the song plays.
    """
    track_names = _read_track_names(path)
    parser = None
    try:
        parser = MIDIParser()
        parser.parse(path)
        if not parser.parsed:
            raise ValueError("parser found no MIDI events")
        return _extract_midi_song(
            parser.events, parser.ticks_per_beat, track_names, path)
    finally:
        if parser is not None:
            try:
                parser.clear()
            except Exception:
                pass
        del parser
        del track_names
        gc.collect()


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
    """Plays .mid files from /midi and inserts station breaks when asked."""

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

        self.midi_files = []
        self.current_song = None
        self._last_attempt = None
        self._last_scan_time = time.monotonic()

        self._rx = bytearray()
        self._rx_overflow = False
        self._rx_last = 0.0

        self._start_first_song()
        self._log_ready()

    def _refresh_midi_files(self):
        """List /midi again."""
        self.midi_files = list_midi_files(MIDI_DIR)

    def _scan_and_try_start(self, force=False):
        """Try to start a .mid file when idle. Return True if one started."""
        self._refresh_midi_files()
        signature = tuple(self.midi_files)
        if not force and signature == self._last_attempt:
            return False
        self._last_attempt = signature

        if not self.midi_files:
            log("[music] no .mid files in /midi; waiting for a .mid file")
            return False

        log("[music] midi folder: %d file(s): %s" %
            (len(self.midi_files), ", ".join(self.midi_files)))
        start = 0
        for index in range(len(self.midi_files)):
            if self.midi_files[index].lower() == PREFERRED_MIDI:
                start = index
                break
        if self.midi_files[start].lower() == PREFERRED_MIDI:
            log("[music] preferred.mid found; starting with it")
        if self._switch_to_midi(start, announce=False):
            return True
        log("[music] no readable .mid files in /midi; waiting for a readable .mid file")
        return False

    def _start_first_song(self):
        self._scan_and_try_start(force=True)

    def _poll_idle(self):
        """While idle, look for new .mid files without needing a reset."""
        now = time.monotonic()
        if now - self._last_scan_time < IDLE_SCAN_INTERVAL_S:
            return
        self._last_scan_time = now
        if self._scan_and_try_start():
            song = self.current_song
            log("[music] found a readable .mid file; playing song %d: %s (%d notes)" %
                (self.song_index + 1, song["name"], song["note_count"]))

    def _log_ready(self):
        log("[music] K-ISAAC music Pico ready")
        log("[music] antenna GP15 (pin 20), carrier %d Hz, UART %d baud" %
            (CARRIER_HZ, UART_BAUDRATE))
        song = self.current_song
        if song is None:
            log("[music] idle: waiting for .mid files in /midi")
        else:
            log("[music] playing song %d: %s (%d notes)" %
                (self.song_index + 1, song["name"], song["note_count"]))

    def _new_music_stream(self):
        events = SongEvents(self.current_song)
        self.music_stream = ChunkStream(tone_chunks(events, loop=True))

    def _try_midi_index(self, index, announce=True):
        name = self.midi_files[index]
        path = MIDI_DIR
        if not path.endswith("/"):
            path += "/"
        path += name
        try:
            song = load_midi_file(path)
        except MemoryError:
            log("[music] %s is too big to parse (MemoryError); skipping to next .mid" % name)
            gc.collect()
            return False
        except Exception as error:
            if _is_memory_error(error):
                log("[music] %s is too big to parse (MemoryError); skipping to next .mid" % name)
            else:
                log("[music] could not load %s: %s; skipping to next .mid" %
                    (name, error))
            gc.collect()
            return False
        self.song_index = index
        self.current_song = song
        self._new_music_stream()
        if announce:
            log("[music] song %d: %s (%d notes)" %
                (index + 1, song["name"], song["note_count"]))
        return True

    def _switch_to_midi(self, start_index, announce=True):
        count = len(self.midi_files)
        if count == 0:
            return False
        start_index = start_index % count
        for offset in range(count):
            index = (start_index + offset) % count
            if self._try_midi_index(index, announce):
                return True
        return False

    def set_song(self, number, announce=True):
        """Switch to song number (1-based) in the sorted /midi list."""
        if self.current_song is None:
            self._refresh_midi_files()
            if not self.midi_files:
                log("[music] song %d ignored: no .mid files in /midi" % number)
                return False
        if number < 1 or number > len(self.midi_files):
            log("[music] song %d does not exist (only %d .mid file(s)); ignored" %
                (number, len(self.midi_files)))
            return False
        if self._switch_to_midi(number - 1, announce):
            return True
        if self.current_song is None:
            log("[music] no readable .mid file for song %d; still waiting" % number)
        else:
            log("[music] no readable .mid file for song %d; keeping current music" % number)
        return False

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

        if self.mode == "music" and self.current_song is None:
            self._poll_idle()
            if self.current_song is None:
                return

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
                    if self.current_song is None:
                        log("[music] break done; waiting for .mid files in /midi")
                    else:
                        log("[music] break done; back to song %d: %s" %
                            (self.song_index + 1, self.current_song["name"]))

            if (not started and self.mode == "music"
                    and self.current_song is not None):
                buf = self.music_stream.take()
                if buf is None:
                    # Songs loop forever, so this is only a safety net.
                    self._new_music_stream()
                    buf = self.music_stream.take()
                self._start_dma(buf)

        # Build the next buffer while DMA plays the current one.
        if self.mode == "break":
            self.break_stream.pull()
        elif self.current_song is not None:
            self.music_stream.pull()


def main():
    uart = open_uart()
    transmitter = create_transmitter()
    station = MusicStation(uart, transmitter)
    while True:
        station.step()


if __name__ == "__main__":
    main()
