# Beige Slicer

A simple slicer for people who just want to print. Drop in a model, pick what
it's for (Everyday, Fast, Strong, Pretty) and press Print. Beige has
OrcaSlicer's engine built in, with settings that are already tested on real
printers, and sends the print over Wi-Fi.

Made by [ladbeige on YouTube](https://www.youtube.com/@ladbeige). Free and open source (GPL-3.0).

## What it does

- **Checks your model first**: overhangs, thin bits, holes, whether it needs
  supports. One-click fixes.
- **Goals, not 300 settings**: Everyday, Fast, Strong or Pretty set layer
  height, walls and infill for you. Works with 0.4, 0.6 and 0.8 nozzles.
- **Sends over Wi-Fi** and starts the print, with a live view of the layers,
  or the printer's camera (live video on the K1C).
- **All your printers at a glance**: one pill each at the top with live status.
  Click one to print on it; pause, resume or cancel any of them from one list.
- **Learns your printer**: every print records how long it really took, so the
  time estimates get closer the more you print.
- **Batch printing**: want 40 of something? Tick your printers and Beige splits
  the copies between them so they all finish about the same time. One
  "beds clear" check, then every printer starts.
- **Finds printers on your network** with one button.
- **Bring your own printer** from any Orca-based slicer, settings and all. See
  [How to add your printer](How%20to%20add%20your%20printer.md).

## Printers

| Printer | Status |
|---|---|
| Flashforge AD5X (with the IFS for multi-colour) | ✓ tested |
| Creality K1C (stock firmware) | ✓ tested |
| Snapmaker U1 | ✓ tested |
| Any printer in your own OrcaSlicer, Orca-Flashforge or Snapmaker Orca | add it yourself, settings and all (untested) |

Klipper/Moonraker printers, Creality stock firmware and Flashforge's network
protocol are all supported for sending. Others can slice and save the file.

## Install

Windows 10 or 11. **One install, nothing else needed**: Beige comes with its own
copy of OrcaSlicer's engine (2.5.3) and the profiles for its printers, kept
private to Beige. If you already have OrcaSlicer or another slicer installed, it
isn't touched.

**Install:** download `BeigeSlicer-<version>-setup.exe` from
[Releases](https://github.com/ladbeige/beige-slicer/releases) and run it. It
installs for your user only (no admin prompt), adds Beige Slicer to the Start
menu, and updates in place when you run a newer one. Uninstalling keeps your
settings. (`winget install beigeslicer` is on the way.)

**Run from the source code** instead:

1. Install [Python 3.12+](https://www.python.org/downloads/) (tick "Add to PATH").
2. Download this repo (green **Code** button, **Download ZIP**) and unzip it.
3. In that folder, run `pip install -r requirements.txt`, then
   `python get_orca.py` (downloads the engine, about 200 MB).
4. Double-click **Start Beige Slicer.vbs**.

**Build the installer yourself:** `python installer/build.py` (needs
[Inno Setup 6](https://jrsoftware.org/isinfo.php)). It packs the app, the
engine and Python's official embeddable build, all private to Beige.

## Your settings stay on your PC

Printer IPs, check codes and learned print times are saved in
`%LOCALAPPDATA%\BeigeSlicer`, never in this folder, and nothing is sent
anywhere except to your own printers. The app only listens on your own PC
(127.0.0.1).

## How it works

See [HOW IT WORKS](HOW%20IT%20WORKS.md).

## Licence

Copyright (C) 2026 ladbeige. Free and open source under the
[GNU General Public License v3.0](LICENSE).

You can use it, share it, and change it. If you share or sell a changed
version, you must share its source code under the same licence, so Beige
Slicer and anything made from it stay free and open.

Bundled libraries and fonts keep their own licences: see
[THIRD-PARTY.md](THIRD-PARTY.md).
