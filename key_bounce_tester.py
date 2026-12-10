#!/usr/bin/env python3
"""
Interactive raw evdev keyboard health & bounce/chatter tester for Linux.

Reads directly from /dev/input/event* (bypassing desktop debounce filters) to:
  - Detect unresponsive or hard-to-press keys (including modifiers)
  - Measure exact hardware double-fire / key-chatter intervals (ms)
  - Suggest a starting Bounce Keys delay (e.g., for GNOME Accessibility)

Zero external dependencies (Python 3.8+ standard library only).
Press ESC 3 times slowly (or Ctrl+C) to finish and print the report.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import select
import struct
import sys
import termios
import tty
from dataclasses import dataclass

EV_KEY = 0x01
EVENT_FMT = "LLHHi"
EVENT_SIZE = struct.calcsize(EVENT_FMT)

# Required EV_KEY bits for a real alphanumeric keyboard:
# KEY_1..KEY_0 (bits 2..11 = 0x0ffc) + KEY_Q..KEY_P (bits 16..25 = 0x03ff0000).
ALPHANUMERIC_KEY_MASK = 0x03FF0FFC

# Linux evdev keycodes -> short labels for standard US ANSI laptop layout
ROWS = [
    [(1, "ESC"), (59, "F1"), (60, "F2"), (61, "F3"), (62, "F4"), (63, "F5"),
     (64, "F6"), (65, "F7"), (66, "F8"), (67, "F9"), (68, "F10"), (87, "F11"), (88, "F12")],
    [(41, "`"), (2, "1"), (3, "2"), (4, "3"), (5, "4"), (6, "5"), (7, "6"),
     (8, "7"), (9, "8"), (10, "9"), (11, "0"), (12, "-"), (13, "="), (14, "BKSP")],
    [(15, "TAB"), (16, "Q"), (17, "W"), (18, "E"), (19, "R"), (20, "T"), (21, "Y"),
     (22, "U"), (23, "I"), (24, "O"), (25, "P"), (26, "["), (27, "]"), (43, "\\")],
    [(58, "CAPS"), (30, "A"), (31, "S"), (32, "D"), (33, "F"), (34, "G"), (35, "H"),
     (36, "J"), (37, "K"), (38, "L"), (39, ";"), (40, "'"), (28, "ENTER")],
    [(42, "LSHIFT"), (44, "Z"), (45, "X"), (46, "C"), (47, "V"), (48, "B"),
     (49, "N"), (50, "M"), (51, ","), (52, "."), (53, "/"), (54, "RSHIFT")],
    [(29, "LCTRL"), (56, "LALT"), (125, "LSUPER"), (57, "SPACE"),
     (126, "RSUPER"), (100, "RALT"), (105, "LEFT"), (103, "UP"), (108, "DOWN"), (106, "RIGHT")],
]

CODE_TO_LABEL = {code: label for row in ROWS for code, label in row}

# Common non-ANSI / PC / laptop / Apple keys outside ROWS
EXTRA_LABELS = {
    86: "ISO/<>",
    97: "RCTRL",
    99: "PRTSC",
    102: "HOME",
    104: "PGUP",
    107: "END",
    109: "PGDN",
    110: "INS",
    111: "DEL",
    127: "COMPOSE",
    139: "MENU",
    224: "BR-",
    225: "BR+",
    120: "EXPOSE",
    204: "DASH",
    229: "KB-",
    230: "KB+",
    165: "PREV",
    164: "PLAY",
    163: "NEXT",
    113: "MUTE",
    114: "VOL-",
    115: "VOL+",
    464: "FN",
}

# Media/special keycodes that Apple SPI/HID keyboards emit on F1..F12 when fnmode=1
APPLE_MEDIA_TO_FKEY = {
    224: 59, 225: 60, 120: 61, 204: 62, 229: 63, 230: 64,
    165: 65, 164: 66, 163: 67, 113: 68, 114: 87, 115: 88,
}

MAX_RECOMMENDED_DELAY_MS = 150

# ANSI colors
RESET = "\033[0m"
DIM = "\033[2m"
GREEN = "\033[32;1m"
YELLOW = "\033[33;1m"
RED = "\033[31;1m"
CYAN = "\033[36;1m"


@dataclass(frozen=True)
class KeyboardDevice:
    path: str
    name: str
    is_virtual: bool = False


def key_label(code: int) -> str:
    return CODE_TO_LABEL.get(code, EXTRA_LABELS.get(code, f"KEY_{code}"))


def parse_input_keyboards(proc_devices_text: str) -> list[KeyboardDevice]:
    """Return alphanumeric keyboard devices from /proc/bus/input/devices."""
    results: list[KeyboardDevice] = []
    for block in proc_devices_text.split("\n\n"):
        name_m = re.search(r'^N: Name="([^"]*)"', block, re.MULTILINE)
        handlers_m = re.search(r"^H: Handlers=(.+)$", block, re.MULTILINE)
        key_m = re.search(r"^B: KEY=(.+)$", block, re.MULTILINE)
        sysfs_m = re.search(r"^S: Sysfs=(.+)$", block, re.MULTILINE)
        if not name_m or not handlers_m or not key_m:
            continue

        handlers = handlers_m.group(1).split()
        ev_m = next((h for h in handlers if re.fullmatch(r"event\d+", h)), None)
        if not ev_m:
            continue

        key_words = key_m.group(1).split()
        if not key_words:
            continue
        try:
            low_bits = int(key_words[-1], 16)
        except ValueError:
            continue
        if (low_bits & ALPHANUMERIC_KEY_MASK) != ALPHANUMERIC_KEY_MASK:
            continue

        name = name_m.group(1)
        sysfs = sysfs_m.group(1).strip() if sysfs_m else ""
        is_virtual = sysfs.startswith("/devices/virtual/") or "virtual" in name.lower()
        results.append(KeyboardDevice(path=f"/dev/input/{ev_m}", name=name, is_virtual=is_virtual))
    return results


def find_keyboards(proc_path: str = "/proc/bus/input/devices") -> list[KeyboardDevice]:
    with open(proc_path, "r", encoding="utf-8", errors="ignore") as f:
        return parse_input_keyboards(f.read())


def choose_default_keyboard(keyboards: list[KeyboardDevice]) -> KeyboardDevice | None:
    """Prefer physical Apple/internal keyboards, then any physical keyboard, then virtual."""
    if not keyboards:
        return None
    physical = [k for k in keyboards if not k.is_virtual]
    pool = physical if physical else keyboards

    for preferred in ("apple spi keyboard", "apple internal keyboard", "at translated set 2 keyboard"):
        for kbd in pool:
            if preferred in kbd.name.lower():
                return kbd
    for kbd in pool:
        if "keyboard" in kbd.name.lower():
            return kbd
    return pool[0]


def recommend_bounce_delay_ms(max_bounce_ms: float) -> tuple[int, bool]:
    """
    Return (recommended_delay_ms, capped) rounded up to the nearest 5 ms with
    at least a 15 ms safety margin, capped at MAX_RECOMMENDED_DELAY_MS for usability.
    """
    raw = math.ceil((max_bounce_ms + 15.0) / 5.0) * 5
    clamped = max(25, raw)
    if clamped > MAX_RECOMMENDED_DELAY_MS:
        return (MAX_RECOMMENDED_DELAY_MS, True)
    return (clamped, False)


class BounceTracker:
    """Decode raw evdev bytes and track key press counts and bounce intervals."""

    def __init__(self, threshold_ms: float, map_apple_media: bool = False) -> None:
        self.threshold_ms = threshold_ms
        self.map_apple_media = map_apple_media
        self.counts: dict[int, int] = {}
        self.last_press_ts: dict[int, float] = {}
        self.bounces: dict[int, list[float]] = {}
        self.esc_streak = 0
        self.last_event_msg = ""

    def feed_bytes(self, data: bytes) -> tuple[bool, bool]:
        """Process raw evdev bytes. Returns (changed, should_exit)."""
        changed = False
        for offset in range(0, len(data), EVENT_SIZE):
            chunk = data[offset : offset + EVENT_SIZE]
            if len(chunk) < EVENT_SIZE:
                break
            sec, usec, ev_type, code, value = struct.unpack(EVENT_FMT, chunk)
            if ev_type != EV_KEY or value != 1:  # Only fresh key-down (ignore 0=up, 2=repeat)
                continue

            changed = True
            ts_ms = sec * 1000.0 + usec / 1000.0
            mapped_code = APPLE_MEDIA_TO_FKEY.get(code, code) if self.map_apple_media else code
            display_label = EXTRA_LABELS.get(code, key_label(mapped_code)) if code != mapped_code else key_label(mapped_code)

            self.counts[mapped_code] = self.counts.get(mapped_code, 0) + 1
            msg = f"{display_label} (code {code})"

            if mapped_code in self.last_press_ts:
                delta_ms = ts_ms - self.last_press_ts[mapped_code]
                if 0.0 <= delta_ms < self.threshold_ms:
                    self.bounces.setdefault(mapped_code, []).append(delta_ms)
                    msg += f"  {RED}BOUNCE {delta_ms:.1f} ms!{RESET}"
            self.last_press_ts[mapped_code] = ts_ms
            self.last_event_msg = msg

            if mapped_code == 1:  # ESC
                self.esc_streak += 1
                if self.esc_streak >= 3:
                    return (changed, True)
            else:
                self.esc_streak = 0
        return (changed, False)


def positive_finite_float(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid number: {raw!r}") from exc
    if not math.isfinite(val) or val <= 0:
        raise argparse.ArgumentTypeError("threshold must be a finite positive number (ms)")
    return val


def render(tracker: BounceTracker, device_label: str) -> None:
    sys.stdout.write("\033[H\033[J")
    print(f"{CYAN}Raw evdev Keyboard Bounce Tester{RESET}  ({device_label})")
    print(f"Press {YELLOW}ESC 3 times slowly{RESET} (or Ctrl+C) to finish. Tap every key lightly 2-3 times.")
    print(
        "Colors: "
        f"{DIM}untested{RESET} | {GREEN}clean{RESET} | {RED}bounced (<{tracker.threshold_ms:g} ms){RESET}\n"
    )

    for row in ROWS:
        parts = []
        for code, label in row:
            c = tracker.counts.get(code, 0)
            b = tracker.bounces.get(code)
            if b:
                color = RED
                tag = f"{label}:{c}!"
            elif c > 0:
                color = GREEN
                tag = f"{label}:{c}"
            else:
                color = DIM
                tag = label
            parts.append(f"{color}[{tag:^9}]{RESET}")
        print(" ".join(parts))

    print(f"\nLast event: {tracker.last_event_msg}")
    tested = sum(1 for c in CODE_TO_LABEL if tracker.counts.get(c, 0) > 0)
    bounced_keys = [key_label(c) for c, deltas in tracker.bounces.items() if deltas]
    print(
        f"Progress: {tested}/{len(CODE_TO_LABEL)} ANSI grid keys triggered | "
        f"Bouncing keys so far: {', '.join(bounced_keys) if bounced_keys else 'none'}"
    )
    sys.stdout.flush()


def print_summary(tracker: BounceTracker, device_label: str) -> None:
    print("\n" + "=" * 60)
    print("KEYBOARD DIAGNOSTIC SUMMARY")
    print("=" * 60)
    untested = [label for row in ROWS for code, label in row if tracker.counts.get(code, 0) == 0]
    print(f"Device         : {device_label}")
    print(f"Triggered keys : {len(CODE_TO_LABEL) - len(untested)}/{len(CODE_TO_LABEL)} (US ANSI grid)")
    print(f"Untriggered    : {', '.join(untested) if untested else 'None (all grid keys worked!)'}")
    active_bounces = {c: d for c, d in tracker.bounces.items() if d}
    if active_bounces:
        print(f"\nDetected hardware bounce/chatter (<{tracker.threshold_ms:g} ms press-to-press):")
        max_bounce = 0.0
        for code, deltas in sorted(active_bounces.items(), key=lambda kv: -len(kv[1])):
            max_bounce = max(max_bounce, max(deltas))
            d_str = ", ".join(f"{d:.1f}ms" for d in deltas)
            print(f"  - {key_label(code):8s}: {len(deltas)}x ({d_str})")
        rec, capped = recommend_bounce_delay_ms(max_bounce)
        print(f"\nMax bounce seen: {max_bounce:.1f} ms -> Suggested Bounce Keys delay: ~{rec} ms")
        if capped:
            print(
                f"Note: capped at {MAX_RECOMMENDED_DELAY_MS} ms for typing usability "
                "(longer gaps are often intentional double-taps)."
            )
    else:
        print(f"\nNo hardware bounce (<{tracker.threshold_ms:g} ms) detected during test.")
    print("=" * 60)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Interactive raw evdev keyboard health & bounce/chatter tester."
    )
    parser.add_argument(
        "device",
        nargs="?",
        help="Optional /dev/input/eventX path (auto-detected if omitted)",
    )
    parser.add_argument(
        "-l", "--list",
        action="store_true",
        help="List detected alphanumeric keyboard devices from /proc/bus/input/devices and exit",
    )
    parser.add_argument(
        "-t", "--threshold",
        type=positive_finite_float,
        default=140.0,
        help="Press-to-press gap (ms) below which repeats count as hardware bounce (default: 140)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    map_apple_media = False

    if args.list or not args.device:
        try:
            keyboards = find_keyboards()
        except OSError as exc:
            print(f"Error reading /proc/bus/input/devices: {exc}", file=sys.stderr)
            return 1

        if args.list:
            if not keyboards:
                print("No keyboard devices found in /proc/bus/input/devices.")
                return 1
            for kbd in keyboards:
                tag = " [virtual]" if kbd.is_virtual else ""
                print(f"{kbd.path}\t{kbd.name}{tag}")
            return 0

        chosen = choose_default_keyboard(keyboards)
        if not chosen:
            print("Error: Could not auto-detect a keyboard in /proc/bus/input/devices.", file=sys.stderr)
            print("Run with --list or pass /dev/input/eventX explicitly.", file=sys.stderr)
            return 1
        dev_path = chosen.path
        dev_label = f"{chosen.name} @ {chosen.path}"
        map_apple_media = "apple" in chosen.name.lower()
    else:
        dev_path = args.device
        dev_label = dev_path

    try:
        fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
    except PermissionError:
        print(f"Permission denied opening {dev_path}. Run with: sudo python3 {sys.argv[0]}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Failed to open {dev_path}: {exc}", file=sys.stderr)
        return 1

    tracker = BounceTracker(threshold_ms=args.threshold, map_apple_media=map_apple_media)
    tracker.last_event_msg = f"Listening on {dev_path}..."

    is_tty = sys.stdin.isatty()
    stdin_fd: int | None = None
    old_term = None

    try:
        if is_tty:
            stdin_fd = sys.stdin.fileno()
            old_term = termios.tcgetattr(stdin_fd)
            tty.setcbreak(stdin_fd)
            new_term = termios.tcgetattr(stdin_fd)
            new_term[3] = new_term[3] & ~termios.ECHO
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, new_term)

        render(tracker, dev_label)

        watch_fds = [fd, stdin_fd] if stdin_fd is not None else [fd]
        while True:
            readable, _, _ = select.select(watch_fds, [], [], 0.2)
            if not readable:
                continue
            if stdin_fd is not None and stdin_fd in readable:
                try:
                    os.read(stdin_fd, 4096)
                except OSError:
                    pass
            if fd not in readable:
                continue

            try:
                data = os.read(fd, EVENT_SIZE * 16)
            except BlockingIOError:
                continue
            except OSError as exc:
                print(f"\nInput device error ({dev_path}): {exc}", file=sys.stderr)
                break
            if not data:
                break

            changed, should_exit = tracker.feed_bytes(data)
            if changed:
                render(tracker, dev_label)
            if should_exit:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if stdin_fd is not None and old_term is not None:
            termios.tcflush(stdin_fd, termios.TCIFLUSH)
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_term)
        os.close(fd)

    print_summary(tracker, dev_label)
    return 0


if __name__ == "__main__":
    sys.exit(main())
