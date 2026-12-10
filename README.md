# evdev-key-bounce-tester

> `tnorman42` (Tim Norman) is a 50-something-year-old curmudgeon of a software engineer (founder, ex-Google, blah blah blah) who is enjoying pushing his AI agents to their limits. This repo is co-developed with Google Antigravity (Gemini) and reviewed by Tim.

Zero-dependency interactive terminal tool that reads raw Linux `evdev` events directly from `/dev/input/event*` to diagnose sticky/dead keys and measure exact hardware key-chatter/bounce timings (ms) — especially handy for 2015–2019 Apple butterfly keyboards.

## Why?

When a laptop keyboard starts double-firing keys (chatter/bounce), guessing a debounce delay blindly either leaves double-fires happening or makes fast typing feel sluggish. Reading directly from `/dev/input/event*` bypasses desktop debounce filters and measures the **actual** hardware press-to-press gap in milliseconds so you can set the minimum effective Bounce Keys delay.

## Applicability

- **Tested on:** Apple `MacBook10,1` (2017 12-inch MacBook, `Apple SPI Keyboard`), Ubuntu 26.04.1 LTS, Linux `7.0.0`.
- **Expected to apply to:** Any Linux laptop or USB/Bluetooth keyboard (Python 3.8+, pure standard library). Auto-detection inspects Linux `evdev` `KEY` capability bitmasks to ignore power/sleep buttons and trackpads, prefers physical `Apple SPI`/`Apple Internal` keyboards over virtual remappers (such as `keyd`), and works with any keyboard via `--list` or an explicit `/dev/input/eventX` path. *Only `MacBook10,1` has been directly tested so far.*

## Usage

No installation or third-party packages required (works best in a wide terminal; the live visual grid shows a US ANSI laptop layout while still measuring bounce across all `evdev` keys including ISO and extended PC keys):

```bash
git clone https://github.com/tnorman42/evdev-key-bounce-tester.git
cd evdev-key-bounce-tester
sudo python3 key_bounce_tester.py
```

*(Non-`sudo` alternative: if your user is in the `input` group, you can run `python3 key_bounce_tester.py` directly.)*

Tap every key lightly 2–3 times, then press **ESC 3 times slowly** (pausing briefly between taps so ESC doesn't register as a bounce) or press `Ctrl+C` to print the diagnostic summary and recommended Bounce Keys delay.

### Options

```bash
# List detected physical/virtual keyboard devices
python3 key_bounce_tester.py --list

# Test a specific input device with a custom bounce threshold (ms)
sudo python3 key_bounce_tester.py /dev/input/event5 --threshold 100
```

## Applying the Suggested Delay in GNOME

Enable Bounce Keys in **Settings → Accessibility → Typing → Typing Assist (AccessX) → Bounce Keys**, or set finer sub-100 ms delays directly via `gsettings`:

```bash
gsettings set org.gnome.desktop.a11y.keyboard bouncekeys-enable true
gsettings set org.gnome.desktop.a11y.keyboard bouncekeys-delay 30
```

*(Replace `30` with the millisecond delay suggested by the summary report.)*

## Tests

```bash
python3 -m unittest discover -v
```

## License

Dedicated to the public domain under **CC0 1.0 Universal** ([LICENSE](LICENSE)). No rights reserved; no attribution required.
