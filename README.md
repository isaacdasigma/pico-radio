# K-ISAAC 1000 AM - a two-Pico tiny AM radio station

A tiny, low-power AM radio station for Isaac, written in CircuitPython for two
Raspberry Pi Pico 2 W boards.

- **Music Pico** plays chiptune music from `.mid` files in a `midi` folder on
  its CIRCUITPY drive. It makes a **1,000,000 Hz (1000 kHz) AM carrier** on
  **GP15, physical pin 20**. A short jumper wire on that pin is the antenna.
- **DJ Pico** sends station breaks to the Music Pico over UART at **115200
  baud**. A break makes the Music Pico pause the music, play a short jingle,
  "talk" like a robot DJ (one blip per syllable), and then go back to the
  current `.mid`.
- The old AM radio on the desk hears the music and the DJ.

The Music Pico uses the Adafruit library `adafruit_midi_parser` to read `.mid`
files directly from flash. No computer conversion is needed. The DJ Pico needs
no extra library.

## The quick path: copy files, drop in `.mid` files

1. Drag the folder `music_pico/lib` to the Music Pico's `CIRCUITPY` drive, so
   the file lands at `/lib/adafruit_midi_parser.py`.
2. Copy `music_pico/code.py` to `CIRCUITPY/code.py` on the Music Pico.
3. Make a folder `midi` at the top of the Music Pico's drive: `CIRCUITPY/midi`.
4. Put your `.mid` files inside `CIRCUITPY/midi`.
5. Optional: to start with one particular tune, also copy that tune to
   `CIRCUITPY/midi/preferred.mid`. At boot the Music Pico picks
   `preferred.mid` if it exists; otherwise it picks the first `.mid` in
   sorted name order. `song 1` and `song 2` still mean the 1st and 2nd `.mid`
   in sorted name order.
6. On the DJ Pico, copy `dj_pico/code.py` to `CIRCUITPY/code.py` and
   `dj_pico/lines.py` to `CIRCUITPY/lines.py`. Do not copy anything to `/lib`
   on the DJ Pico.

## What goes on which Pico

| Pico | Source in this repo | Destination on `CIRCUITPY` |
| --- | --- | --- |
| **Music Pico** | `music_pico/lib` (folder) | `lib/` (creates `/lib/adafruit_midi_parser.py`) |
| **Music Pico** | `music_pico/code.py` | `code.py` |
| **Music Pico** | your own `.mid` files | `midi/` (create this folder) |
| **Music Pico** | optional `preferred.mid` | `midi/preferred.mid` |
| **DJ Pico** | `dj_pico/code.py` | `code.py` |
| **DJ Pico** | `dj_pico/lines.py` | `lines.py` |

- **The library is needed on the Music Pico only.** The DJ Pico needs no
  library and no `/lib` folder.
- The Music Pico starts playing the first `.mid` (or `preferred.mid`) as soon
  as it gets power. It does not wait for the DJ Pico.
- The Music Pico prints boot messages, the sorted `.mid` list, and error
  messages over USB serial only when its USB port is connected to a computer.
  In normal use it runs without USB and skips printing.
- **The Music Pico needs only three things:** `/code.py`,
  `/lib/adafruit_midi_parser.py`, and `/midi/*.mid`. It does not need
  `songs.py` or any other file.
- If `/midi` is missing or empty, or no `.mid` file can be read, or the
  parser library is missing, the Music Pico prints a clear message over USB
  serial and stays running idle. While idle it checks `/midi` again about
  once per second, so a `.mid` file added later starts playing without a
  reset.

> **Plug the USB cable into the DJ Pico during normal use.** The DJ Pico needs
> USB for the serial console (status messages and typed commands). Its `VBUS`
> pin 40 then powers the Music Pico through `VSYS` pin 39. Do not plug USB
> into both Picos at the same time.

## Wiring: the 4 jumper wires

Do this with both Picos unplugged from USB. Count the pins from the USB end of
the board (pin 1 is the top-left pin when the USB port is at the top and you
look at the top side of the Pico).

| Jumper | From | To | Why |
| --- | --- | --- | --- |
| **1. Ground** | DJ Pico **GND, pin 38** | Music Pico **GND, pin 38** | Both boards must share ground. |
| **2. Power** | DJ Pico **VBUS, pin 40** | Music Pico **VSYS, pin 39** | One USB cord powers both Picos. |
| **3. DJ to Music** | DJ Pico **GP0 (TX), pin 1** | Music Pico **GP1 (RX), pin 2** | DJ sends commands and breaks to the music. |
| **4. Music to DJ** | Music Pico **GP0 (TX), pin 1** | DJ Pico **GP1 (RX), pin 2** | The other half of the UART crossover. The current code leaves it unused, but wire it as planned. |

### Antenna wire

| From | Wire | Where it goes |
| --- | --- | --- |
| Music Pico **GP15, pin 20** | One plain jumper wire, **20 to 40 cm** long | The other end stays free in the air, near the radio. Connect it to nothing else. |

### Wiring rules

- **Do not connect 3V3 (pin 36) between the boards.**
- **Do not connect the 5 V / VBUS pins together** or join two USB power
  sources. Only DJ Pico pin 40 (VBUS) goes to Music Pico pin 39 (VSYS).
- Use only the **4 jumper wires** above for the link, plus the **one antenna
  wire** on GP15.
- Check the pin numbers twice before you apply power. A wire on the wrong pin
  can damage a Pico.
- Do not touch the antenna wire to any metal part of the radio.

## Load the files with Thonny

Do one Pico at a time.

1. If a Pico does not have CircuitPython yet, install a current CircuitPython
   build for **Raspberry Pi Pico 2 W** on it (use the official installer at
   circuitpython.org). This project needs **CircuitPython 9.2.1 or newer**:
   9.2.1 is the release that added Pico 2 W support. It uses
   `background_write` (available since CircuitPython 7.3) and `pending_write`
   for smooth DMA audio.
2. **Music Pico:** connect it to the computer by USB (the jumper to the DJ Pico
   is not connected yet). In Thonny, choose the CircuitPython interpreter and
   the port for this Pico.
   - Copy `music_pico/code.py` to `CIRCUITPY/code.py` (replace the old one).
   - Copy the folder `music_pico/lib` to the top of `CIRCUITPY`, so
     `CIRCUITPY/lib/adafruit_midi_parser.py` exists. You can also make a `lib`
     folder and copy the file into it.
   - Make a folder named `midi` at the top of `CIRCUITPY`, then copy your
     `.mid` files into it. For a boot pick, copy one file there as
     `preferred.mid`.
   - Unplug the Pico.
3. **DJ Pico:** connect it to the computer by USB. In Thonny, choose the
   CircuitPython interpreter and the port for this Pico. Copy
   `dj_pico/code.py` to `CIRCUITPY/code.py` and copy `dj_pico/lines.py` to
   `CIRCUITPY/lines.py`. Do not copy a `lib` folder to this Pico. Unplug it.
4. Connect the 4 jumper wires and the antenna wire from the tables above.
5. Plug USB into the **DJ Pico only**. The Music Pico starts playing as soon
   as the DJ Pico powers it.
6. In Thonny, open the **Shell** pane for the DJ Pico's port. You should see:

   ```
   K-ISAAC DJ Pico ready.
   UART GP0 (pin 1) -> music Pico GP1 (pin 2), 115200 baud.
   Automatic breaks: first in 8 s, then every 45 s.
   Type help and press Enter for commands.
   ```

   Type a command into the Shell and press Enter. If you see `>>>` instead of
   the DJ messages, the Pico is sitting at the CircuitPython prompt: press
   **Ctrl+D** (soft reload) or reset the Pico so `code.py` runs, then type the
   command. If Thonny does not pass your typing to the running program, use
   any serial terminal at 115200 baud on the DJ Pico's port.

## The `midi` folder and `.mid` files

The Music Pico looks in `/midi` on its CIRCUITPY drive. At boot it lists the
`.mid` files in sorted name order (the `midi` folder is sorted as text, for
example `a.mid`, `b.mid`, `c.mid`).

- **Numbering:** `song 1` is the 1st `.mid` in sorted order, `song 2` is the
  2nd `.mid` in sorted order, and so on. The DJ's `song 1` and `song 2`
  commands mean the same thing.
- **Boot choice:** it picks the first file in that sorted list, or
  `preferred.mid` if a file with that exact lowercase name exists. If
  `preferred.mid` exists but cannot be read, it skips to the next `.mid` in
  sorted order and tries the rest.
- **`preferred.mid` does not change the numbers:** if the sorted list is
  `a.mid`, `preferred.mid`, `z.mid`, then `song 1` is `a.mid`, `song 2` is
  `preferred.mid`, and `song 3` is `z.mid` (the DJ only sends `song 1` or
  `song 2`). The Music Pico boots into `preferred.mid` (sorted number 2).
- **Now:** `now` plays a break and then continues the current `.mid` from
  where it paused. It does not change the current file.
- **Case and extension:** files ending in `.mid` are listed. Use lowercase
  `.mid` names to be safe.

### How a `.mid` is read

For each file the Music Pico:

1. Reads the `.mid` once with `adafruit_midi_parser`.
2. Picks one melody track. It ignores **drums (MIDI channel 10)**. It looks
   for a track whose name has `lead` or `melody` in it and uses the busiest
   such track; if no track has that name, it uses the non-drum track with the
   **most note-on events**.
3. Where two notes start at the same time, it keeps the **highest** note, so
   the single PIO tone plays one note at a time.
4. Closes short gaps between notes. Gaps longer than **250 ms** become rests.
   The timing comes from the MIDI tempo events.
5. Copies only `(frequency_hz, duration_ms)` pairs into compact arrays:
   `array('H')` for frequencies and `array('I')` for durations. Frequency `0`
   is a rest.
6. Deletes the parser, its event list, and other parse data, then calls
   `gc.collect()`. The parser and events are **not** kept while the song plays.
7. Plays the compact arrays through the same DMA/PIO AM engine as before.

The Music Pico has no built-in songs and no `songs.py`. It needs only
`/midi/*.mid`. If `/midi` is missing or empty, it stays idle and prints
`[music] no .mid files in /midi; waiting for a .mid file` over USB serial.
If `/midi` has files but none can be read, it prints each failure and then
`[music] no readable .mid files in /midi; waiting for a readable .mid file`.
If `adafruit_midi_parser` is missing from `/lib`, it prints
`[music] adafruit_midi_parser is missing from /lib; waiting for the library`
and stays idle. In all these cases it keeps checking about once per second,
so adding a `.mid` file (or the library) later works without a reset.

### If a `.mid` file is too big or bad

`adafruit_midi_parser` keeps every MIDI event in RAM as a dictionary. A big
`.mid` can run out of RAM on a Pico 2 W. The Music Pico handles that:

- If parsing or copying a file raises `MemoryError`, it prints a clear
  message with the file name, for example:

  ```
  [music] big-song.mid is too big to parse (MemoryError); skipping to next .mid
  ```

- It then **skips to the next `.mid`** in sorted order and tries that file.
  At boot, if every `.mid` fails, it prints
  `[music] no readable .mid files in /midi; waiting for a readable .mid file`
  and stays idle. It checks `/midi` again about once per second, so adding a
  working `.mid` file starts it without a reset. A typed `song 2` that fails
  skips to the next readable `.mid`; if none can be read, the current music
  keeps playing (or the Music Pico stays idle if it was idle).
- A broken or non-MIDI file is handled the same way: it prints a message with
  the file name, skips to the next `.mid`, and does not crash into the REPL.
- These messages appear over the Music Pico's USB serial when its USB port is
  connected to a computer. In normal use without USB, it still skips the bad
  file and keeps playing.

**Memory guidance:** keep `.mid` files small, from a few KB to tens of KB.
Use one lead track (or a lead track plus quiet backing tracks), few tempo
changes, and avoid long files with thousands of note events. The two test
files are about 6 KB (`deltarune-ish.mid`) and 50 KB
(`the-world-revolving-ish.mid`). Both worked in the plain-Python simulator,
but **the 50 KB file was not tested on a real Pico 2 W**. If a file gives a
`MemoryError` message, try a smaller `.mid` file.

## Commands for the DJ Pico

Type these into the DJ Pico's USB serial console and press Enter:

| Command | What happens |
| --- | --- |
| `now` | Sends a break with a random line from `LINES` in `dj_pico/lines.py`. The Music Pico pauses, plays jingle 2, plays the robot voice, then continues the current `.mid`. |
| `id` | Sends a break with `STATION_ID` from `dj_pico/lines.py`: jingle 1, then the station ID in robot blips, then back to the current `.mid`. |
| `song 1` | Tells the Music Pico to play the **1st `.mid`** in sorted order in `/midi`. |
| `song 2` | Tells the Music Pico to play the **2nd `.mid`** in sorted order in `/midi`. |
| `help` | Shows this command list. |

The DJ also sends an automatic break by itself 8 seconds after boot, and then
every 45 seconds. To turn automatic breaks off, set `AUTO_BREAKS = False` in
`dj_pico/code.py`.

The DJ's `SONG_COUNT` is 2, so the console accepts `song 1` and `song 2` only.
If the `midi` folder has only one `.mid`, `song 2` does not exist and the
Music Pico ignores it.

### Edit the DJ lines

Open `dj_pico/lines.py` on the DJ Pico in Thonny and edit `STATION_ID` or add
lines to `LINES`. Keep lines short (about 70 letters or fewer).

The robot voice is made from the text, not from a speaker:

- Each word is split into syllables by vowel groups (`a, e, i, o, u, y`).
- Each syllable becomes one short tone ("blip").
- Numbers get one blip per digit. A word with no vowel, like "K", gets one blip.
- Pitch is chosen from a small scale and varies from syllable to syllable.
- The same line always makes the same robot tune, so it sounds like the same DJ.

No microphone, speaker, or extra board is needed on the DJ Pico.

## The Adafruit MIDI parser library

`music_pico/lib/adafruit_midi_parser.py` is an **unmodified copy** of
Adafruit's library, version **1.3.0**.

- **Library version:** `1.3.0` (`__version__ = "1.3.0"` in the file).
- **Bundle version:** Adafruit CircuitPython Library Bundle release
  **20261217**, Python source bundle. Bundle metadata lists
  `adafruit_midi_parser` version `1.3.0` with no dependencies. The file is
  byte-for-byte the same as the `1.3.0` release zip file, SHA-256
  `ffb8f5d8eba863d7e6659fc77b58542f8b540d5b7d430804a49840a2fc8bd84c`.
- **CircuitPython:** Adafruit's 1.3.0 release has builds for CircuitPython
  9.x and 10.x, and bundle release 20261217 lists version 1.3.0. Pico 2 W
  needs CircuitPython 9.2.1 or newer (the first release with Pico 2 W
  support). This repo vendors the plain `.py` source file from that bundle's
  Python source zip, which CircuitPython 9.x/10.x loads directly without
  compiling. The file imports only built-in `time` (plus optional typing
  names in a `try`/`except`) and needs **no helper modules**.
- **Source:**
  - Docs: https://docs.circuitpython.org/projects/midi_parser/en/latest/
  - Repo: https://github.com/adafruit/Adafruit_CircuitPython_MIDI_Parser
  - Bundle: https://github.com/adafruit/Adafruit_CircuitPython_Bundle/releases/tag/20261217
- **Where it goes:** copy `music_pico/lib` to the **Music Pico's** `lib`
  folder (`CIRCUITPY/lib/adafruit_midi_parser.py`). The DJ Pico needs no
  library.

The library file keeps its original license header:

```
# SPDX-FileCopyrightText: Copyright (c) 2025 Liz Clark for Adafruit Industries
#
# SPDX-License-Identifier: MIT
```

MIT License text for the library:

```
MIT License

Copyright (c) 2025 Liz Clark for Adafruit Industries

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

I did not change the library file. Do not edit `/lib/adafruit_midi_parser.py`
on the board unless you mean to fork it.

## Offline converter: `tools/midi_to_notes.py`

The Music Pico does not use this tool. It reads `.mid` files directly from
`/midi`. The tool is only a Python 3 helper (no extra modules) that shows the
same `(frequency_hz, duration_ms)` note table that the Music Pico builds.

```text
python3 tools/midi_to_notes.py --list song.mid
python3 tools/midi_to_notes.py song.mid --name "My Song"
python3 tools/midi_to_notes.py song.mid --track 2 --name "My Song" --out notes.txt
```

- Without `--track`, it picks the busiest track with "lead" or "melody" in its
  name, or the busiest non-drum track if there is none.
- Short gaps are closed up so the rhythm stays exact; gaps of 250 ms or more
  become `(0, rest_ms)` rests.
- Use `--pick lowest` to keep the lowest note instead of the highest when
  notes start together.

## Change the carrier frequency

Open `music_pico/code.py` and find this near the top:

```python
# CARRIER FREQUENCY
# Change CARRIER_HZ below to move the station. Good choices are 953_000 Hz to
# 1_050_000 Hz. The station name says "1000 AM", so the default is 1_000_000 Hz
# (1000 kHz). If a real station or noise is on 1000 kHz, try 990_000 or
# 1_010_000 Hz and tune the radio there. The note timing adjusts automatically.
# ---------------------------------------------------------------------------
CARRIER_HZ = 1_000_000
```

- Current carrier: **1,000,000 Hz = 1000 kHz** (the AM radio dial number is
  1000).
- To move it, change `CARRIER_HZ`. For example, `CARRIER_HZ = 1_010_000` puts
  the station at **1010 kHz**. Tune the radio to **`CARRIER_HZ / 1000` kHz**.
- Good range: **953,000 Hz to 1,050,000 Hz** (953 kHz to 1050 kHz). Keep
  `CARRIER_HZ` in that range. The PIO clock and note timing follow the number
  you set.
- If you change the frequency, also update the station name in
  `dj_pico/lines.py` (`STATION_ID` says "1000 AM").
- The antenna pin is `ANTENNA_PIN = board.GP15` in `music_pico/code.py`.
  GP15 is physical pin 20. You do not need to change it.

If a real AM station is close by or the radio hears interference, move
`CARRIER_HZ` to an empty spot and tune the radio there. Do not raise the power.

## How the radio signal is made

The Music Pico uses one PIO state machine (`rp2pio`) and one GPIO pin:

- The PIO runs at **4,000,000 Hz** (`4 * CARRIER_HZ`). Each loop pass is 4 PIO
  clocks and makes one carrier cycle: **2 clocks high, 2 clocks low** (50%
  duty), so the carrier is **1,000,000 Hz** at the default setting.
- Each 32-bit word sent to the PIO is
  `(carrier_cycles << 1) | carrier_on`. With the carrier bit set, the PIO
  makes that many 1 MHz cycles. With the bit clear, it holds the pin low for
  the same time.
- To make a note, the code switches the carrier on and off at the note
  frequency (for example 587 Hz for D5). That is amplitude modulation by
  on/off keying: the radio's envelope detector turns it back into a tone.
- Each note has a short quiet gap and a soft envelope. The envelope is made by
  switching the carrier on for a smaller or larger part of each audio
  half-cycle during the attack and release.
- PIO words go to the PIO through DMA (`background_write`). Python builds the
  next small buffer while DMA plays the current buffer. This keeps the carrier
  smooth and lets the Music Pico check the UART many times per second.
- The antenna pin is a normal **3.3 V GPIO**. No amplifier is used and the
  pin is never driven above 3.3 V or beyond its normal current. That keeps
  the signal weak and clean. The 20 to 40 cm wire is the whole antenna.

### The UART link

The DJ Pico sends plain ASCII lines ending in a newline at **115200 baud**:

```text
SONG 2
BREAK 2 90 440 587 659 698 ...
```

- `SONG n` switches the Music Pico to `.mid` number `n` in sorted order in
  `/midi`. If the Music Pico is idle, it checks `/midi` again first.
- `BREAK <jingle> <blip_ms> <freq1> <freq2> ...` makes the Music Pico pause the
  music, play the jingle for that break, play one blip per pitch, and resume
  the current `.mid`.
- Jingle `1` is the station ID; jingle `2` is the short "now" riff.
- The whole break is one line, so there is no half-finished command to get
  stuck on. If a line is bad, too long, or the DJ is unplugged in the middle
  of a line, the Music Pico ignores or drops it and keeps going.
- The Music Pico never sends a reply and never waits for the DJ Pico. The DJ
  Pico never waits for a reply either.

## House rules (short antenna, low power, one room)

This is a **tiny, unlicensed, low-power AM broadcaster for one room**. In the
United States, FCC Part 15 low-power radio rules allow very low-power
unlicensed AM/FM transmissions over short distances. This project is meant
for that kind of tiny broadcast. Follow these rules:

1. **Keep the antenna short: 20 to 40 cm of plain jumper wire on GP15.** Do
   not add a longer wire, a coil, or an external antenna.
2. **Keep the power low.** Use only the 3.3 V GPIO pin. Do not add an
   amplifier, boost the signal, or connect the antenna to any other power
   source or transmitter.
3. **Keep it to one room.** The signal should not reach far. If a neighbor or
   another room can hear it, lower the power or shorten the antenna; this is
   not a neighborhood station.
4. **Do not interfere with real stations.** Before you start, listen on the
   radio around the frequency you plan to use. If a real station is there, or
   if anyone reports interference, change `CARRIER_HZ` to another empty
   frequency in the 953 to 1050 kHz range and tune the radio to it.
5. **Move the frequency if the radio hears interference.** The default is
   1000 kHz. If 1000 kHz is noisy or occupied where you are, try 990 kHz or
   1010 kHz (or another value in the range).
6. **Stop transmitting if someone asks you to.** Unplug the DJ Pico's USB
   cable; both Picos go silent.
7. This is a hobby project for Isaac's room, not a commercial broadcast, and
   it is not legal advice. Radio rules can change and can differ outside the
   United States. Check the rules where you live.

## What Isaac should check on the radio

1. Copy the files as shown above: `music_pico/lib` to `/lib`,
   `music_pico/code.py` to the Music Pico top folder, and `.mid` files to
   `/midi`. Copy the DJ files to the DJ Pico.
2. Plug USB into the **DJ Pico** only. The Music Pico is powered through
   `VSYS` and starts playing, and the DJ Pico's console should show the ready
   message.
3. Put the **free end of the 20 to 40 cm antenna wire** (on Music Pico **GP15,
   pin 20**) close to the radio's antenna. On a portable AM radio, the antenna
   is usually a bar inside the case. Lay the wire near the radio, not inside
   it, and make sure the bare end touches nothing.
4. Switch the radio to **AM** and tune to about **1000 kHz**. Slowly tune a
   little above and below 1000 kHz (for example 980 to 1020 kHz) until the
   music is loudest and cleanest.
5. Turn the radio volume down at first, then raise it to a comfortable level.
6. You should hear the first `.mid` in `/midi` (or `preferred.mid` if you made
   one). Put the Music Pico's USB into a computer if you want to see the boot
   list of `.mid` files and any error messages.
7. After 8 seconds the DJ Pico sends its first automatic break: the music
   pauses, a short jingle plays, the robot DJ "talks" in blips, and the
   current `.mid` comes back.
8. Type `now` in the DJ Pico's serial console and press Enter. A random DJ
   line plays, then the current `.mid` continues. Type `id` to hear the
   station ID. Type `song 2` to switch to the **2nd `.mid` in sorted order**.
   Type `song 1` to go back to the **1st `.mid`**.
9. Unplug the DJ Pico's USB cable while music is playing. The station goes
   quiet because the power goes away. With only the UART wire unplugged
   instead, the Music Pico keeps playing by itself.

### If the radio hears nothing

- Check that the radio is on **AM**, not FM.
- Tune slowly around 1000 kHz. A direct GPIO transmitter is very weak; the
  signal may be a narrow spot on the dial.
- Move the antenna wire closer to the radio's ferrite bar, or try a different
  20 to 40 cm wire. Keep the wire straight and away from metal.
- Check the 4 jumper wires, especially **GND pin 38 to GND pin 38** and
  **DJ VBUS pin 40 to Music VSYS pin 39**.
- Check that the Music Pico has `code.py` and `lib/adafruit_midi_parser.py`
  in the right places, and that `/midi` has at least one readable `.mid`
  file. If `/midi` is empty or has no readable file (or the library is
  missing), the Music Pico stays idle and prints a message over USB serial.
- Press the **RESET** button on the Music Pico once after power is applied.
- Check that the Music Pico's GP15 (pin 20) wire is on the correct pin, not
  one pin off.
- If you hear a whistle, buzz, or another station, change `CARRIER_HZ` (for
  example to `990_000` or `1_010_000`) and retune the radio.

### If a `.mid` file does not play

- Check that the file ends in `.mid` and is inside `/midi` at the top of the
  Music Pico's CIRCUITPY drive.
- Connect the Music Pico's USB to Thonny and look for a message. A file that
  is too big prints `[music] <name>.mid is too big to parse (MemoryError);
  skipping to next .mid` and is skipped. Try a smaller `.mid`.
- If every `.mid` fails, the Music Pico prints
  `[music] no readable .mid files in /midi; waiting for a readable .mid file`
  and stays idle. It checks `/midi` again about once per second, so adding a
  working `.mid` file starts it without a reset.
- Check that `/lib/adafruit_midi_parser.py` exists on the **Music Pico**
  only. The DJ Pico does not need it.
- While idle, a new `.mid` file in `/midi` is found without a reset. If the
  Music Pico is already playing and you want to read the sorted list again,
  press RESET on the Music Pico.

### If the DJ commands do not work

- Make sure USB is plugged into the **DJ Pico**, not the Music Pico.
- In Thonny, open the Shell pane for the DJ Pico's port. If you see `>>>`,
  press **Ctrl+D** to run `code.py`.
- Check jumpers 3 and 4: **DJ GP0 pin 1 to Music GP1 pin 2**, and
  **Music GP0 pin 1 to DJ GP1 pin 2**.
- Type `help` and press Enter. The console should print the command list.
- The Music Pico ignores a `BREAK` that arrives while another break is still
  playing. Wait for the break to finish, then send it again.
- If `/midi` has only one `.mid`, `song 2` is ignored. Add a second `.mid`
  file and reset the Music Pico.

## Files in this repository

| File | Purpose |
| --- | --- |
| `music_pico/code.py` | Music Pico: PIO AM carrier, DMA note player, `/midi` loading with `adafruit_midi_parser`, compact note arrays, UART command handler. Copy as `code.py`. |
| `music_pico/lib/adafruit_midi_parser.py` | Adafruit MIDI parser library **1.3.0**, unmodified, MIT license. Copy the `lib` folder to the Music Pico's `/lib` only. |
| `dj_pico/code.py` | DJ Pico: console commands, robot voice, UART sender, automatic breaks. Copy as `code.py`. No library needed. |
| `dj_pico/lines.py` | Editable station ID and DJ lines. Copy to the DJ Pico top folder. |
| `tools/midi_to_notes.py` | Offline MIDI to `(frequency_hz, duration_ms)` converter for inspecting the note table (Python 3, no extra modules). Not needed on either Pico. |
| `tools/uart_sim.py` | Plain-Python test of `/midi` parsing, idle waiting, MemoryError skip, UART protocol, PIO FIFO and DMA playback. |
| `README.md` | This guide. |
| `.gitignore` | Ignores Python caches and local `downloads/`. |

There is no GitHub Pages site for this repo.

## What was tested without hardware

These checks were run in the development sandbox (plain Python 3.12, no Pico
boards):

- **Syntax:** `python3 -m py_compile` passed for every Python file in the
  repo, including the vendored `music_pico/lib/adafruit_midi_parser.py`.
- **Library:** `adafruit_midi_parser.py` is the official version **1.3.0** from
  the Adafruit CircuitPython Library Bundle release **20261217** (Python
  source bundle; SHA-256
  `ffb8f5d8eba863d7e6659fc77b58542f8b540d5b7d430804a49840a2fc8bd84c`). It
  imports in plain Python (`__version__ == "1.3.0"`) and uses only built-in
  `time` plus optional typing names. It was **not** run on a real CircuitPython
  board here.
- **MIDI parsing and playback:** `python3 tools/uart_sim.py` copies the two
  real MIDI files into a temporary `/midi` folder and runs the real
  `music_pico/code.py` with the vendored parser. Results:
  - `deltarune-ish.mid`: **128 notes** (+ 0 rests, 128 entries); first notes
    `(587, 188), (698, 188), (880, 188), (1047, 188), ...`. Full table matches
    `tools/midi_to_notes.py`.
  - `the-world-revolving-ish.mid`: **667 notes + 2 rests** (669 entries);
    first notes `(587, 214), (659, 161), (698, 214), (784, 161), ...`. Full
    table matches `tools/midi_to_notes.py`.
- **Simulated behavior:**
  - Boot lists the sorted files and starts with the first `.mid` with the DJ
    link cut.
  - `now` pauses, plays jingle 2, plays the robot voice, and resumes the same
    `.mid`; `id` plays jingle 1 and the station ID.
  - `song 2` picks the second file alphabetically
    (`the-world-revolving-ish.mid`).
  - Cutting the UART wire does not stop the music; bad UART lines are
    ignored; an automatic DJ break works.
  - A fake `MemoryError` for `00-big.mid` prints a message with that file
    name and skips to `01-good.mid`.
  - An empty `/midi` folder prints `[music] no .mid files in /midi` and stays
    idle. A folder with only a broken `.mid` prints the file name and stays
    idle. In both cases, adding a good `.mid` file later is found by the idle
    check and plays without a reset.
  - With `adafruit_midi_parser` missing from `/lib`, it prints the missing
    library message and stays idle. When the library becomes importable
    again, the idle check starts the music without a reset.
  - A break sent while idle plays and returns to idle.
  - `preferred.mid` is picked at boot, while `song 1` and `song 2` still use
    sorted order.
  - A weakref check shows the parser instance is released after loading
    (the loader deletes it and calls `gc.collect()`).
  - The simulated 8-word PIO FIFO has **0 underruns** over about 10.7 seconds
    of simulated audio.

### Not tested

There was no Pico 2 W and no AM radio in the sandbox. These were **not**
tested on real hardware:

- real radio transmission, range, or sound quality on an AM radio;
- real CircuitPython timing and DMA playback on a Pico 2 W;
- real RAM use of `adafruit_midi_parser` on a Pico 2 W, or the real
  `MemoryError` limit for `.mid` file size;
- importing `adafruit_midi_parser.py` on a real CircuitPython board;
- real USB serial typing in Thonny;
- the actual pins, power link, or UART crossover on real boards.

Isaac should check those on the real boards, starting with the radio steps
above. If a `.mid` does not play, connect the Music Pico's USB and read the
error message; try a smaller `.mid` if it says `MemoryError`.
