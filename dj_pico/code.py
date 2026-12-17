"""K-ISAAC 1000 AM - DJ Pico.

Copy this file (as code.py), lines.py, and nothing else to the DJ Pico.
Plug the USB cable into this Pico. It powers both Picos and gives you the
USB serial console for status messages and typed commands.

Type a command and press Enter in the serial console (for example in Thonny):
    now       - play a station break with a random DJ line
    id        - play the station ID line
    song 1    - ask the music Pico for song 1
    song 2    - ask the music Pico for song 2
    help      - show the commands

The DJ Pico sends simple text lines over UART to the music Pico:
    SONG 2
    BREAK <jingle_id> <blip_ms> <frequency_hz> <frequency_hz> ...
The music Pico never sends an answer, so the DJ Pico never waits for one.
If the DJ Pico is unplugged, the music Pico just keeps playing.
"""

import random
import sys
import time

import board
import busio
import supervisor

import lines

# Pins on the DJ Pico (physical pin numbers in the README).
UART_TX_PIN = board.GP0         # physical pin 1  (goes to music Pico GP1/pin 2)
UART_RX_PIN = board.GP1         # physical pin 2  (comes from music Pico GP0/pin 1)
UART_BAUDRATE = 115200

SONG_COUNT = 2                  # keep in step with songs.py on the music Pico

# Jingle numbers understood by the music Pico.
JINGLE_ID = 1
JINGLE_NOW = 2

# One blip per syllable. blip_ms is the time slot for each blip, including
# the small gap after it.
BLIP_MS = 90
MAX_BLIPS = 48

# Automatic breaks. Set AUTO_BREAKS = False if you want breaks only when typed.
AUTO_BREAKS = True
FIRST_BREAK_DELAY_S = 8.0      # wait for the music Pico to boot and start
BREAK_EVERY_S = 45.0

# Robot voice pitches in Hz. Low notes sound like a bigger robot; high notes
# sound like a smaller one. Keep them in the range the music Pico accepts.
VOICE_NOTES_HZ = (330, 392, 440, 494, 523, 587, 659, 698, 784)

CONSOLE_LINE_MAX = 120


def open_uart():
    """Open the one-way command link to the music Pico."""
    return busio.UART(
        UART_TX_PIN,
        UART_RX_PIN,
        baudrate=UART_BAUDRATE,
        timeout=0,
        receiver_buffer_size=256,
    )


def letter_syllables(word):
    """Rough syllable count for a letters-only word (vowel groups)."""
    count = 0
    was_vowel = False
    for char in word:
        is_vowel = char in "aeiouy"
        if is_vowel and not was_vowel:
            count += 1
        was_vowel = is_vowel
    # A silent final "e" does not add a syllable: "are" is 1, "tune" is 1.
    # Words like "table" keep the syllable from "le".
    if len(word) > 2 and word.endswith("e") and not word.endswith("le") \
            and not word.endswith("ee") and count > 1:
        count -= 1
    if count < 1:
        count = 1
    return count


def text_to_blips(text):
    """Turn a line of text into one robot-voice pitch per syllable.

    * Letters are grouped by vowel sounds (a, e, i, o, u, y). Each group is
      one syllable and gets one blip.
    * A run of digits gets one blip per digit.
    * A word with no vowel, such as "K", gets one blip.
    * Pitch choices are deterministic: the same line always gets the same
      robot tune, and different lines get different tunes. Neighbouring blips
      never repeat the same pitch.
    """
    freqs = []
    seed = 7
    for char in text:
        seed = (seed * 131 + ord(char)) & 0x7FFFFFFF

    token = ""
    last_note = -1
    note_count = len(VOICE_NOTES_HZ)

    for char in text + " ":
        low = char.lower()
        if ("a" <= low <= "z") or ("0" <= low <= "9"):
            token += low
            continue
        if not token:
            continue

        if "0" <= token[0] <= "9":
            count = len(token)
        else:
            count = letter_syllables(token)

        for _ in range(count):
            if len(freqs) >= MAX_BLIPS:
                break
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            note_index = (seed >> 16) % note_count
            if note_index == last_note:
                note_index = (note_index + 1) % note_count
            freqs.append(VOICE_NOTES_HZ[note_index])
            last_note = note_index
        token = ""
        if len(freqs) >= MAX_BLIPS:
            break

    return freqs


class DjStation:
    """The DJ: reads the USB console, sends breaks and song commands."""

    def __init__(self, uart):
        self.uart = uart
        self.console_buf = ""
        self.last_line_index = -1
        self.commands_seen = 0
        self.lines_sent = 0
        self.next_auto = time.monotonic() + FIRST_BREAK_DELAY_S

        print("K-ISAAC DJ Pico ready.")
        print("UART GP0 (pin 1) -> music Pico GP1 (pin 2), %d baud." % UART_BAUDRATE)
        if AUTO_BREAKS:
            print("Automatic breaks: first in %.0f s, then every %.0f s." %
                  (FIRST_BREAK_DELAY_S, BREAK_EVERY_S))
        else:
            print("Automatic breaks are off.")
        print("Type help and press Enter for commands.")

    def send_line(self, text):
        """Send one command line to the music Pico. Never waits for a reply."""
        try:
            self.uart.write((text + "\n").encode("ascii"))
        except Exception as error:
            print("[UART] write failed: %r" % (error,))
            return False
        self.lines_sent += 1
        print("[UART TX] " + text)
        return True

    def broadcast_line(self, line_text, jingle_id, now, source):
        """Turn one line into a BREAK command and send it."""
        line_text = " ".join(line_text.split())     # tidy spaces
        if not line_text:
            line_text = lines.STATION_ID
        freqs = text_to_blips(line_text)
        parts = ["BREAK", str(jingle_id), str(BLIP_MS)]
        for freq in freqs:
            parts.append(str(freq))
        self.next_auto = now + BREAK_EVERY_S
        print("[%s] DJ line: %s" % (source, line_text))
        return self.send_line(" ".join(parts))

    def broadcast_now(self, now, source):
        """Pick a line from lines.LINES and send a 'now' break."""
        count = len(lines.LINES)
        if count == 0:
            return self.broadcast_line(lines.STATION_ID, JINGLE_NOW, now, source)
        index = random.randrange(count)
        if count > 1 and index == self.last_line_index:
            index = (index + 1) % count
        self.last_line_index = index
        return self.broadcast_line(lines.LINES[index], JINGLE_NOW, now, source)

    def broadcast_id(self, now, source):
        """Send the station ID line."""
        return self.broadcast_line(lines.STATION_ID, JINGLE_ID, now, source)

    def show_help(self):
        print("Commands (press Enter after typing):")
        print("  now      play a station break with a line from lines.py")
        print("  id       play the station ID line")
        print("  song 1   switch the music Pico to song 1")
        print("  song 2   switch the music Pico to song 2")
        print("  help     show this list")

    def run_command(self, text, now):
        """Run one command typed in the USB serial console."""
        self.commands_seen += 1
        command = text.strip().lower()
        if not command:
            return

        if command == "now":
            self.broadcast_now(now, "cmd")
            return
        if command == "id":
            self.broadcast_id(now, "cmd")
            return
        if command == "help":
            self.show_help()
            return

        parts = command.split()
        if len(parts) == 2 and parts[0] == "song":
            try:
                number = int(parts[1])
            except ValueError:
                number = 0
            if 1 <= number <= SONG_COUNT:
                if self.send_line("SONG %d" % number):
                    print("[cmd] Asked the music Pico for song %d." % number)
            else:
                print("[cmd] Song must be 1 to %d." % SONG_COUNT)
            return

        print("[cmd] I do not know '%s'. Type help." % command[:40])

    def poll_console(self, now):
        """Read typed characters without blocking."""
        try:
            available = supervisor.runtime.serial_bytes_available
        except Exception:
            available = 0

        while available > 0:
            char = sys.stdin.read(1)
            if not char:
                break
            if char == "\r" or char == "\n":
                print("")
                line = self.console_buf
                self.console_buf = ""
                if line.strip():
                    self.run_command(line, now)
            elif char == "\b" or char == "\x7f":
                if self.console_buf:
                    self.console_buf = self.console_buf[:-1]
                    print("\b \b", end="")
            elif " " <= char <= "~":
                if len(self.console_buf) < CONSOLE_LINE_MAX:
                    self.console_buf += char
                    print(char, end="")
            try:
                available = supervisor.runtime.serial_bytes_available
            except Exception:
                break

    def tick(self):
        """Do one small slice of work. Called forever by main()."""
        now = time.monotonic()
        self.poll_console(now)
        if AUTO_BREAKS and now >= self.next_auto:
            self.broadcast_now(now, "auto")


def main():
    uart = open_uart()
    dj = DjStation(uart)
    while True:
        dj.tick()
        time.sleep(0.002)


if __name__ == "__main__":
    main()
