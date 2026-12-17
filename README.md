# K-ISAAC 1000 AM - a two-Pico tiny AM radio station

A tiny, low-power AM radio station for Isaac, written in CircuitPython for two
Raspberry Pi Pico 2 W boards.

- **Music Pico** plays chiptune music from built-in note tables. It makes a
  **1,000,000 Hz (1000 kHz) AM carrier** on **GP15, physical pin 20**. A short
  jumper wire on that pin is the antenna.
- **DJ Pico** sends station breaks to the Music Pico over UART at **115200
  baud**. A break makes the Music Pico pause the song, play a short jingle,
  "talk" like a robot DJ (one blip per syllable), and then go back to the song.
- The old AM radio on the desk hears the music and the DJ.

No extra libraries are needed. Everything uses CircuitPython's built-in
modules (`rp2pio`, `busio`, `board`, `supervisor`). Copy nothing into `/lib`.

## What goes on which Pico

Copy these files to the **root** of each `CIRCUITPY` drive (the same folder as
`code.py`). Nothing else is needed.

| Pico | Files to copy | USB cable after setup |
| --- | --- | --- |
| **Music Pico** | `music_pico/code.py` (as `code.py`), `music_pico/songs.py` | Not connected. It gets power from the DJ Pico. |
| **DJ Pico** | `dj_pico/code.py` (as `code.py`), `dj_pico/lines.py` | Connected. This Pico powers both boards and gives you the console. |

The Music Pico starts playing **song 1** as soon as it gets power. It does not
wait for the DJ Pico.

> **Plug the USB cable into the DJ Pico.** The DJ Pico needs USB for the
> serial console (status messages and typed commands). Its `VBUS` pin 40 then
> powers the Music Pico through `VSYS` pin 39. Do not plug USB into both
> Picos at the same time.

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
   the port for this Pico. Copy `music_pico/code.py` to `CIRCUITPY/code.py`
   (replace the old one) and copy `music_pico/songs.py` to
   `CIRCUITPY/songs.py`. There is no `lib` folder to fill. Unplug the Pico.
3. **DJ Pico:** connect it to the computer by USB. In Thonny, choose the
   CircuitPython interpreter and the port for this Pico. Copy
   `dj_pico/code.py` to `CIRCUITPY/code.py` and copy `dj_pico/lines.py` to
   `CIRCUITPY/lines.py`. Unplug the Pico.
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

## Commands for the DJ Pico

Type these into the DJ Pico's USB serial console and press Enter:

| Command | What happens |
| --- | --- |
| `now` | Sends a break with a random line from `LINES` in `dj_pico/lines.py`. The Music Pico pauses, plays jingle 2, plays the robot voice, then goes back to the same song. |
| `id` | Sends a break with `STATION_ID` from `dj_pico/lines.py`: jingle 1, then the station ID in robot blips, then back to music. |
| `song 1` | Tells the Music Pico to play song 1 from the beginning. |
| `song 2` | Tells the Music Pico to play song 2 from the beginning. |
| `help` | Shows this command list. |

The DJ also sends an automatic break by itself 8 seconds after boot, and then
every 45 seconds. To turn automatic breaks off, set `AUTO_BREAKS = False` in
`dj_pico/code.py`.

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

## Tunes in `music_pico/songs.py`

`songs.py` contains two pre-converted note tables. The Music Pico needs no
MIDI library at runtime.

| Song | Name | Notes | Length | Default? |
| --- | --- | --- | --- | --- |
| **1** | **Deltarune-ish** | **128 notes** | about **24.0 s** per loop | **Yes. The Music Pico boots straight into song 1.** |
| **2** | The World Revolving-ish | 667 notes + 2 rests | about 146.3 s per loop | No (`song 2` on the DJ console) |

Both tunes came from Isaac's MIDI files, downloaded on 2026-12-17:

- `https://isaacdasigma.github.io/looplab/songs/deltarune-ish.mid`
  (track 1, "Lead")
- `https://isaacdasigma.github.io/songs/midi/the-world-revolving-ish.mid`
  (track 1, "lead")

The long Deltarune-ish file (`deltarune-ish-full.mid`, track 2 "Lead", 488
notes) also downloaded, but the short MIDI was used for song 1 because it
loops in 24 seconds with no long silent gaps.

Each entry in a song is `(frequency_hz, duration_ms)`. Frequency `0` is a rest.
The player makes one square-wave tone at a time, with a short quiet gap inside
each note slot, a soft attack and release, and a small pause after each loop.
The tunes preserve the MIDI note spacing: Deltarune-ish uses 188 ms slots
(about 160 bpm eighth notes), and The World Revolving-ish keeps its long-short
swing (214 ms and 161 ms slots).

Notes in The World Revolving-ish were thinned from two simultaneous voices to
one tone: when several notes start at the same time, the highest note is kept.

### Convert another MIDI file

`tools/midi_to_notes.py` is a small Python 3 tool with no third-party modules.
It reads a Standard MIDI File and prints a compact Python note list.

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
- To add the notes to `music_pico/songs.py`, copy the printed tuple into
  `SONGS`, then update `SONG_COUNT` in `dj_pico/code.py`.

Keep note tables small (hundreds to a few thousand notes), because
CircuitPython stores every tuple in RAM. The two current songs are small
enough to load quickly on a Pico 2 W.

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

- `SONG n` switches the Music Pico to song `n`.
- `BREAK <jingle> <blip_ms> <freq1> <freq2> ...` makes the Music Pico pause the
  music, play the jingle for that break, play one blip per pitch, and resume.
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

1. Plug USB into the **DJ Pico** only. The Music Pico is powered through
   `VSYS` and starts playing, and the DJ Pico's console should show the ready
   message.
2. Put the **free end of the 20 to 40 cm antenna wire** (on Music Pico **GP15,
   pin 20**) close to the radio's antenna. On a portable AM radio, the antenna
   is usually a bar inside the case. Lay the wire near the radio, not inside
   it, and make sure the bare end touches nothing.
3. Switch the radio to **AM** and tune to about **1000 kHz**. Slowly tune a
   little above and below 1000 kHz (for example 980 to 1020 kHz) until the
   music is loudest and cleanest.
4. Turn the radio volume down at first, then raise it to a comfortable level.
5. You should hear a chiptune version of **Deltarune-ish** (song 1) playing
   by itself. It loops about every 24 seconds.
6. After 8 seconds the DJ Pico sends its first automatic break: the music
   pauses, a short jingle plays, the robot DJ "talks" in blips, and the song
   comes back.
7. Type `now` in the DJ Pico's serial console and press Enter. A random DJ
   line should play the same way. Type `id` to hear the station ID. Type
   `song 2` to switch to **The World Revolving-ish**. Type `song 1` to go
   back.
8. Unplug the DJ Pico's USB cable while music is playing. The station goes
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
- Check that the Music Pico has `code.py` and `songs.py` in its root, and the
  DJ Pico has `code.py` and `lines.py` in its root. Copy the files again if
  needed.
- Press the **RESET** button on the Music Pico once after power is applied.
- Check that the Music Pico's GP15 (pin 20) wire is on the correct pin, not
  one pin off.
- If you hear a whistle, buzz, or another station, change `CARRIER_HZ` (for
  example to `990_000` or `1_010_000`) and retune the radio.

### If the DJ commands do not work

- Make sure USB is plugged into the **DJ Pico**, not the Music Pico.
- In Thonny, open the Shell pane for the DJ Pico's port. If you see `>>>`,
  press **Ctrl+D** to run `code.py`.
- Check jumpers 3 and 4: **DJ GP0 pin 1 to Music GP1 pin 2**, and
  **Music GP0 pin 1 to DJ GP1 pin 2**.
- Type `help` and press Enter. The console should print the command list.
- The Music Pico ignores a `BREAK` that arrives while another break is still
  playing. Wait for the break to finish, then send it again.

## Files in this repository

| File | Purpose |
| --- | --- |
| `music_pico/code.py` | Music Pico transmitter: PIO carrier, note player, UART command handler. Copy as `code.py`. |
| `music_pico/songs.py` | Two pre-converted note tables. Copy to the Music Pico root. |
| `dj_pico/code.py` | DJ Pico: console commands, robot voice, UART sender, automatic breaks. Copy as `code.py`. |
| `dj_pico/lines.py` | Editable station ID and DJ lines. Copy to the DJ Pico root. |
| `tools/midi_to_notes.py` | MIDI to `(frequency_hz, duration_ms)` converter (Python 3, no extra modules). |
| `tools/uart_sim.py` | Plain-Python test of the UART protocol, PIO FIFO and DMA playback. |
| `README.md` | This guide. |
| `.gitignore` | Ignores Python caches and local `downloads/`. |

There is no GitHub Pages site for this repo.

## What was tested without hardware

These checks were run in the development sandbox (plain Python 3.12, no Pico
boards):

- **Syntax:** `python3 -m py_compile` passed for every Python file in the
  repo.
- **MIDI download and conversion:** all three MIDI URLs downloaded. The
  converter ran on `deltarune-ish.mid` and
  `the-world-revolving-ish.mid`, producing the tables in `songs.py`:
  **128 notes (24.05 s)** for song 1 and **667 notes + 2 rests (146.25 s)**
  for song 2. Song 1 starts with D5, F5, A5, C6 (587, 698, 880, 1047 Hz).
- **PIO words:** the 13 PIO instruction words in `music_pico/code.py` were
  checked against the `adafruit_pioasm` assembler; they match. The design is
  4 PIO clocks per carrier cycle at a 4 MHz PIO clock, which is a 1 MHz
  carrier with 2 high and 2 low clocks.
- **UART protocol and playback logic:** `python3 tools/uart_sim.py` loads the
  real `music_pico/code.py` and `dj_pico/code.py` with fake CircuitPython
  modules and a virtual clock, UART wire, PIO FIFO and DMA. It checks that:
  - the Music Pico starts song 1 with no DJ connected;
  - `now` produces pause, jingle 2, the robot voice, and resume of the same
    song;
  - `id` produces jingle 1 and the station ID line;
  - `song 2` switches to The World Revolving-ish;
  - cutting the UART wire does not stop the music;
  - bad UART lines are ignored;
  - an automatic DJ break works;
  - the simulated 8-word PIO FIFO has zero underruns over about 10.7 seconds
    of simulated audio.

### Not tested

There was no Pico 2 W and no AM radio in the sandbox. These were **not**
tested on real hardware:

- real radio transmission, range, or sound quality on an AM radio;
- real CircuitPython timing and DMA playback on a Pico 2 W;
- real USB serial typing in Thonny;
- the actual pins, power link, or UART crossover on real boards.

Isaac should check those on the real boards, starting with the radio steps
above. If something does not match, the house rules and the "If the radio
hears nothing" list are the first places to look.
