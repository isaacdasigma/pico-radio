#!/usr/bin/env python3
"""Convert a Standard MIDI File into small (frequency_hz, duration_ms) notes.

This is the offline fallback tool. Normally the music Pico reads .mid files
straight from /midi with adafruit_midi_parser. Use this tool to regenerate
music_pico/songs.py, the fallback used when /midi has no readable .mid file.

No third-party modules are needed.  Run with --list first to see the tracks.

    python3 tools/midi_to_notes.py song.mid
    python3 tools/midi_to_notes.py song.mid --track 2
    python3 tools/midi_to_notes.py song.mid --name "My Song" --out notes.txt

How notes are chosen:
  * By default the tool picks the busiest track with "lead" or "melody" in its
    name.  If there is no such track, it picks the busiest non-drum track.
  * The Pico plays one tone at a time.  If several notes start at the same
    time, the tool keeps the highest one (use --pick lowest for the lowest).
  * A short gap after a note is closed up, so the next note keeps its place in
    the rhythm.  A long gap (250 ms or more by default) becomes a rest:
    (0, duration_ms), where frequency 0 means silence.
"""

import argparse
import struct
import sys
from pathlib import Path

DEFAULT_TEMPO_US = 500000  # 120 bpm
DRUM_CHANNEL = 9          # MIDI channel 10 is percussion
DEFAULT_REST_GAP_MS = 250.0


def _read_vlq(data, pos):
    """Read a MIDI variable-length quantity. Return (value, new_pos)."""
    value = 0
    for _ in range(4):
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, pos
    raise ValueError("bad variable-length quantity")


def _read_track(data, pos, end):
    """Read one MTrk chunk into a list of (tick, kind, ...) events."""
    events = []
    tick = 0
    status = None
    while pos < end:
        delta, pos = _read_vlq(data, pos)
        tick += delta
        if pos >= end:
            break
        byte = data[pos]
        if byte & 0x80:
            status = byte
            pos += 1
        elif status is None:
            raise ValueError("data byte before status byte")
        # else: running status, status stays the same

        if status == 0xFF:  # meta event
            if pos + 1 > end:
                break
            meta_type = data[pos]
            pos += 1
            length, pos = _read_vlq(data, pos)
            payload = data[pos:pos + length]
            pos += length
            events.append((tick, "meta", meta_type, payload))
            if meta_type == 0x2F:  # end of track
                break
        elif status in (0xF0, 0xF7):  # sysex
            length, pos = _read_vlq(data, pos)
            pos += length
        elif status >= 0xF0:  # other system messages do not belong in SMF
            raise ValueError("unsupported MIDI status 0x%02X" % status)
        else:
            kind = status & 0xF0
            channel = status & 0x0F
            if kind in (0xC0, 0xD0):  # one data byte
                d1 = data[pos]
                pos += 1
                d2 = 0
            else:
                d1 = data[pos]
                d2 = data[pos + 1]
                pos += 2
            events.append((tick, "ch", kind, channel, d1, d2))
    return events, pos


def read_midi(path):
    """Return (ppq, tracks). Each track is a list of events."""
    data = Path(path).read_bytes()
    if data[:4] != b"MThd":
        raise ValueError("not a Standard MIDI File (missing MThd)")
    header_len = struct.unpack(">I", data[4:8])[0]
    if header_len < 6:
        raise ValueError("bad MIDI header")
    _fmt, ntrks, division = struct.unpack(">HHH", data[8:14])
    if division & 0x8000:
        raise ValueError("SMPTE time divisions are not supported")
    ppq = division

    tracks = []
    pos = 8 + header_len
    for _ in range(ntrks):
        if data[pos:pos + 4] != b"MTrk":
            raise ValueError("missing MTrk chunk at byte %d" % pos)
        length = struct.unpack(">I", data[pos + 4:pos + 8])[0]
        start = pos + 8
        end = start + length
        events, pos = _read_track(data, start, end)
        tracks.append(events)
        pos = end
    return ppq, tracks


def collect_tracks(tracks):
    """Pull names, tempo changes and channel notes out of the raw tracks."""
    tempo_events = []
    result = []
    for events in tracks:
        name = ""
        notes = []
        open_notes = {}
        for ev in events:
            tick = ev[0]
            if ev[1] == "meta":
                if ev[2] == 0x03:  # track name
                    name = ev[3].decode("utf-8", "replace").strip("\x00 ")
                elif ev[2] == 0x51 and len(ev[3]) == 3:  # set tempo
                    tempo_events.append((tick, int.from_bytes(ev[3], "big")))
            else:
                kind, channel, d1, d2 = ev[2], ev[3], ev[4], ev[5]
                if kind == 0x90 and d2 > 0:  # note on
                    open_notes.setdefault((channel, d1), []).append((tick, d2))
                elif kind == 0x80 or (kind == 0x90 and d2 == 0):  # note off
                    stack = open_notes.get((channel, d1))
                    if stack:
                        start, velocity = stack.pop(0)
                        notes.append({
                            "start": start,
                            "end": tick,
                            "pitch": d1,
                            "velocity": velocity,
                            "channel": channel,
                            "order": len(notes),
                        })
        notes.sort(key=lambda n: (n["start"], n["order"]))
        result.append({"name": name, "notes": notes})

    # Stable sort keeps the original order for tempo changes at the same tick.
    tempo_events.sort(key=lambda item: item[0])
    if not tempo_events:
        tempo_events = [(0, DEFAULT_TEMPO_US)]
    return result, tempo_events


def make_tick_to_us(ppq, tempo_events):
    """Make a function that turns an absolute tick into microseconds."""
    segments = []
    last_tick = None
    for tick, tempo in tempo_events:
        if last_tick is None:
            if tick > 0:
                segments.append((0, tick, DEFAULT_TEMPO_US))
            segments.append((tick, None, tempo))
        else:
            segments[-1] = (segments[-1][0], tick, segments[-1][2])
            if segments[-1][1] == segments[-1][0]:
                segments.pop()
            segments.append((tick, None, tempo))
        last_tick = tick

    def tick_to_us(tick):
        total = 0.0
        for start_tick, end_tick, tempo in segments:
            if tick <= start_tick:
                break
            stop = tick if end_tick is None else min(tick, end_tick)
            total += (stop - start_tick) * tempo / ppq
            if end_tick is not None and tick >= end_tick:
                continue
            break
        return total

    return tick_to_us


def _track_playable(track):
    return [n for n in track["notes"] if n["channel"] != DRUM_CHANNEL]


def choose_track(tracks, track_index=None):
    """Pick a lead track, or use the requested zero-based track number."""
    if track_index is not None:
        if not 0 <= track_index < len(tracks):
            raise ValueError("track %d does not exist (tracks are 0 to %d)" %
                             (track_index, len(tracks) - 1))
        track = tracks[track_index]
        notes = _track_playable(track)
        if not notes:
            raise ValueError("track %d has no non-drum notes" % track_index)
        return track_index, track, notes

    lead_candidates = []
    other_candidates = []
    for index, track in enumerate(tracks):
        notes = _track_playable(track)
        if not notes:
            continue
        low_name = track["name"].lower()
        if "lead" in low_name or "melody" in low_name:
            lead_candidates.append((len(notes), -index, index, track, notes))
        else:
            other_candidates.append((len(notes), -index, index, track, notes))
    pool = lead_candidates or other_candidates
    if not pool:
        raise ValueError("no non-drum notes found in the MIDI file")
    _count, _neg_index, index, track, notes = max(pool, key=lambda item: (item[0], item[1]))
    return index, track, notes


def notes_to_table(notes, pick="highest", rest_gap_ms=DEFAULT_REST_GAP_MS):
    """Turn MIDI notes into (frequency_hz, duration_ms), including rests at 0 Hz."""
    if pick not in ("highest", "lowest"):
        raise ValueError("pick must be 'highest' or 'lowest'")

    # Keep one note per start tick so the result is monophonic.
    by_start = {}
    for note in notes:
        old = by_start.get(note["start"])
        if old is None:
            by_start[note["start"]] = note
        elif (pick == "highest" and note["pitch"] > old["pitch"]) or \
             (pick == "lowest" and note["pitch"] < old["pitch"]):
            by_start[note["start"]] = note

    selected = [by_start[tick] for tick in sorted(by_start)]
    if not selected:
        return []

    first_start = selected[0]["start"]
    table = []
    for i, note in enumerate(selected):
        start_ms = note["_start_ms"]
        end_ms = note["_end_ms"]
        next_start_ms = selected[i + 1]["_start_ms"] if i + 1 < len(selected) else None

        actual_ms = max(1, int(round(end_ms - start_ms)))
        freq = int(round(440.0 * (2.0 ** ((note["pitch"] - 69) / 12.0))))

        if next_start_ms is None:
            # Last note: play it, then let the player loop gap do the rest.
            table.append((freq, actual_ms))
            break

        gap_ms = next_start_ms - end_ms
        if gap_ms > rest_gap_ms:
            # A long silence: play the real note length, then a rest.
            table.append((freq, actual_ms))
            table.append((0, max(1, int(round(gap_ms)))))
        else:
            # A short gap: hold the note until the next note starts. This keeps
            # the rhythm exact, and the Pico adds a small gap inside each slot.
            slot_ms = max(1, int(round(next_start_ms - start_ms)))
            table.append((freq, slot_ms))
    return table


def convert_midi(path, track=None, pick="highest", rest_gap_ms=DEFAULT_REST_GAP_MS):
    """Convert a MIDI file. Return a dict with notes and source information."""
    ppq, raw_tracks = read_midi(path)
    tracks, tempo_events = collect_tracks(raw_tracks)
    index, track, notes = choose_track(tracks, track)

    tick_to_us = make_tick_to_us(ppq, tempo_events)
    for note in notes:
        note["_start_ms"] = tick_to_us(note["start"]) / 1000.0
        note["_end_ms"] = tick_to_us(note["end"]) / 1000.0

    # Use only the selected track for timing.
    table = notes_to_table(notes, pick, rest_gap_ms)
    if not table:
        return None

    first_ms = min(n["_start_ms"] for n in notes)
    last_ms = max(n["_end_ms"] for n in notes)
    playable = _track_playable(track)
    duration_s = sum(duration for _freq, duration in table) / 1000.0
    note_count = sum(1 for freq, _duration in table if freq > 0)
    rest_count = len(table) - note_count
    return {
        "track_index": index,
        "track_name": track["name"],
        "midi_note_count": len(playable),
        "note_count": note_count,
        "rest_count": rest_count,
        "table": table,
        "duration_s": duration_s,
        "length_s": (last_ms - first_ms) / 1000.0,
        "ppq": ppq,
    }


def format_notes(table, name):
    """Return friendly Python source for a notes list."""
    lines = ["SONG_NAME = %r" % name, "SONG_NOTES = ("]
    for start in range(0, len(table), 6):
        row = table[start:start + 6]
        lines.append("    " + ", ".join("(%d, %d)" % pair for pair in row) + ",")
    lines.append(")")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Convert a MIDI file into a compact list of "
                    "(frequency_hz, duration_ms) notes.")
    parser.add_argument("midi", help="path to a Standard MIDI File (.mid)")
    parser.add_argument("--list", action="store_true",
                        help="list the tracks and notes, then exit")
    parser.add_argument("--track", type=int, default=None,
                        help="track number to use (0 = first track; default: lead track)")
    parser.add_argument("--pick", choices=("highest", "lowest"), default="highest",
                        help="note to keep when several notes start together")
    parser.add_argument("--rest-gap-ms", type=float, default=DEFAULT_REST_GAP_MS,
                        help="gaps longer than this become a (0, ms) rest")
    parser.add_argument("--name", default=None, help="song name written to the output")
    parser.add_argument("--out", default=None, help="write the Python list to this file")
    args = parser.parse_args(argv)

    path = Path(args.midi)
    if not path.is_file():
        parser.error("MIDI file not found: %s" % path)

    if args.list:
        _ppq, raw_tracks = read_midi(path)
        tracks, _tempos = collect_tracks(raw_tracks)
        print("Tracks in %s:" % path.name)
        for index, track in enumerate(tracks):
            notes = _track_playable(track)
            pitches = [n["pitch"] for n in notes]
            pitch_text = ("%d..%d" % (min(pitches), max(pitches))) if pitches else "-"
            print("  %2d  %-30s %4d notes  pitch %-7s" %
                  (index, (track["name"] or "(no name)")[:30], len(notes), pitch_text))
        return 0

    result = convert_midi(path, args.track, args.pick, args.rest_gap_ms)
    if result is None:
        print("No notes could be converted.", file=sys.stderr)
        return 1
    name = args.name or path.stem
    text = format_notes(result["table"], name)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    print("Source: %s" % path.name, file=sys.stderr)
    print("Track: %d %r" % (result["track_index"], result["track_name"]), file=sys.stderr)
    print("Notes: %d (+ %d rests), length: %.1f s" %
          (result["note_count"], result["rest_count"], result["duration_s"]),
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
