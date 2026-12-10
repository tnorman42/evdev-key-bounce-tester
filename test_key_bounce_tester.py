from __future__ import annotations

import argparse
import contextlib
import io
import os
import struct
import unittest
from unittest import mock

import key_bounce_tester as kbt


SAMPLE_PROC_DEVICES = """I: Bus=0019 Vendor=0000 Product=0001 Version=0000
N: Name="Power Button"
S: Sysfs=/devices/platform/PNP0C0C:00/input/input1
H: Handlers=kbd event1
B: KEY=8000 10000000000000 0

I: Bus=0019 Vendor=0000 Product=0003 Version=0000
N: Name="Sleep Button"
S: Sysfs=/devices/platform/PNP0C0E:00/input/input2
H: Handlers=kbd event2
B: KEY=4000 0 0

I: Bus=0019 Vendor=0000 Product=0006 Version=0000
N: Name="Video Bus"
S: Sysfs=/devices/pci0000:00/acpi.video_bus.0/input/input4
H: Handlers=kbd event4
B: KEY=3e000b00000000 0 0 0

I: Bus=001c Vendor=05ac Product=0277 Version=0100
N: Name="Apple SPI Keyboard"
S: Sysfs=/devices/pci0000:00/0000:00:1e.3/pxa2xx-spi.4/spi_master/spi2/spi-APP000D:00/input/input5
H: Handlers=sysrq kbd event5 leds
B: KEY=10000 0 0 0 6300001000 3800000000 710effd063c0001f ff7ffffffffffffe

I: Bus=001c Vendor=05ac Product=0277 Version=0100
N: Name="Apple SPI Touchpad"
S: Sysfs=/devices/pci0000:00/0000:00:1e.3/pxa2xx-spi.4/spi_master/spi2/spi-APP000D:00/input/input6
H: Handlers=mouse0 event6
B: KEY=e520 10000 0 0 0 0

I: Bus=0003 Vendor=0fac Product=0ade Version=0000
N: Name="keyd virtual keyboard"
S: Sysfs=/devices/virtual/input/input7
H: Handlers=sysrq rfkill kbd event7 leds
B: KEY=10000000000000 0 ffffffffffffff0f ffffffffffffffff ffffffffffffffff fffffffffffffffe
"""


def pack_key_event(sec: int, usec: int, code: int, value: int, ev_type: int = kbt.EV_KEY) -> bytes:
    return struct.pack(kbt.EVENT_FMT, sec, usec, ev_type, code, value)


class KeyBounceTesterTests(unittest.TestCase):
    def test_filters_non_keyboards_and_prefers_physical_apple_spi(self):
        keyboards = kbt.parse_input_keyboards(SAMPLE_PROC_DEVICES)
        self.assertEqual(
            keyboards,
            [
                kbt.KeyboardDevice("/dev/input/event5", "Apple SPI Keyboard", is_virtual=False),
                kbt.KeyboardDevice("/dev/input/event7", "keyd virtual keyboard", is_virtual=True),
            ],
        )
        self.assertEqual(
            kbt.choose_default_keyboard(keyboards),
            kbt.KeyboardDevice("/dev/input/event5", "Apple SPI Keyboard", is_virtual=False),
        )

    def test_generic_usb_keyboard_beats_virtual_keyboard(self):
        keyboards = [
            kbt.KeyboardDevice("/dev/input/event7", "keyd virtual keyboard", is_virtual=True),
            kbt.KeyboardDevice("/dev/input/event9", "Keychron Q1", is_virtual=False),
        ]
        self.assertEqual(
            kbt.choose_default_keyboard(keyboards),
            kbt.KeyboardDevice("/dev/input/event9", "Keychron Q1", is_virtual=False),
        )

    def test_empty_keyboard_list(self):
        self.assertIsNone(kbt.choose_default_keyboard([]))

    def test_recommend_bounce_delay_ceil_and_cap(self):
        self.assertEqual(kbt.recommend_bounce_delay_ms(5.0), (25, False))
        self.assertEqual(kbt.recommend_bounce_delay_ms(12.0), (30, False))
        self.assertEqual(kbt.recommend_bounce_delay_ms(32.0), (50, False))
        self.assertEqual(kbt.recommend_bounce_delay_ms(200.0), (150, True))

    def test_bounce_tracker_ignores_releases_repeats_and_clock_stepback(self):
        tracker = kbt.BounceTracker(threshold_ms=140.0, map_apple_media=False)
        self.assertEqual(tracker.feed_bytes(pack_key_event(10, 0, 30, 0)), (False, False))
        stream = b"".join([
            pack_key_event(10, 0, 30, 1),        # A down @ 10000 ms
            pack_key_event(10, 5_000, 30, 0),    # A up (ignored)
            pack_key_event(10, 10_000, 30, 2),   # A repeat (ignored)
            pack_key_event(10, 25_000, 30, 1),   # A bounce @ +25 ms
            pack_key_event(9, 900_000, 30, 1),   # Clock step-back (-125 ms, must NOT count as bounce)
            pack_key_event(10, 500_000, 86, 1),  # ISO/<> down
            pack_key_event(10, 520_000, 86, 1),  # ISO/<> bounce @ +20 ms
        ])
        self.assertEqual(tracker.feed_bytes(stream), (True, False))
        self.assertEqual(tracker.counts[30], 3)
        self.assertEqual(tracker.bounces[30], [25.0])
        self.assertEqual(tracker.bounces[86], [20.0])
        self.assertEqual(kbt.key_label(86), "ISO/<>")
        self.assertEqual(kbt.key_label(464), "FN")

    def test_triple_esc_exit_and_apple_media_mapping(self):
        apple = kbt.BounceTracker(threshold_ms=140.0, map_apple_media=True)
        self.assertEqual(apple.feed_bytes(pack_key_event(1, 0, 113, 1)), (True, False))
        self.assertEqual(apple.counts[68], 1)

        generic = kbt.BounceTracker(threshold_ms=140.0, map_apple_media=False)
        self.assertEqual(generic.feed_bytes(pack_key_event(1, 0, 113, 1)), (True, False))
        self.assertEqual(generic.counts[113], 1)
        self.assertEqual(generic.counts.get(68, 0), 0)

        esc_stream = b"".join([
            pack_key_event(1, 0, 1, 1),
            pack_key_event(2, 0, 1, 1),
            pack_key_event(3, 0, 1, 1),
        ])
        self.assertEqual(generic.feed_bytes(esc_stream), (True, True))
        self.assertEqual(generic.bounces.get(1, []), [])

    def test_threshold_validation(self):
        self.assertEqual(kbt.positive_finite_float("75.5"), 75.5)
        for bad in ("0", "-10", "nan", "inf", "-inf", "abc"):
            with self.assertRaises(argparse.ArgumentTypeError):
                kbt.positive_finite_float(bad)

    def _run_main_with_stream(self, stream: bytes) -> tuple[int, str]:
        r_fd, w_fd = os.pipe()
        try:
            os.write(w_fd, stream)
            os.close(w_fd)
            w_fd = -1
            buf = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO("")), contextlib.redirect_stdout(buf):
                rc = kbt.main([f"/proc/self/fd/{r_fd}"])
            return rc, buf.getvalue()
        finally:
            if w_fd != -1:
                os.close(w_fd)
            os.close(r_fd)

    def test_main_end_to_end_clean_and_bouncing_streams(self):
        clean_stream = b"".join([
            pack_key_event(1, 0, 30, 1),  # A
            pack_key_event(2, 0, 1, 1),   # ESC x3
            pack_key_event(3, 0, 1, 1),
            pack_key_event(4, 0, 1, 1),
        ])
        rc, out = self._run_main_with_stream(clean_stream)
        self.assertEqual(rc, 0)
        self.assertIn("No hardware bounce (<140 ms) detected during test.", out)

        bounce_stream = b"".join([
            pack_key_event(1, 0, 30, 1),       # A
            pack_key_event(1, 32_000, 30, 1),  # A bounce (+32 ms)
            pack_key_event(2, 0, 1, 1),        # ESC x3
            pack_key_event(3, 0, 1, 1),
            pack_key_event(4, 0, 1, 1),
        ])
        rc, out = self._run_main_with_stream(bounce_stream)
        self.assertEqual(rc, 0)
        self.assertIn("Max bounce seen: 32.0 ms -> Suggested Bounce Keys delay: ~50 ms", out)


if __name__ == "__main__":
    unittest.main()
