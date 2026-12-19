# Beige Slicer

A simple slicer for people who just want to print. Drop in a model, pick what
it's for (Everyday, Fast, Strong, Pretty) and press Print. Beige has
OrcaSlicer's engine built in, with the printer makers' profiles and a few fixes
found by printing on real printers, and sends the print over Wi-Fi.

**[Download for Windows](https://github.com/ladbeige/beige-slicer/releases/latest)** (run the `BeigeSlicer-…-setup.exe`, nothing else to install)

Made by [ladbeige on YouTube](https://www.youtube.com/@ladbeige). Free and open source (GPL-3.0).

## What it does

- **Guided mode**: one step at a time, ending on a summary of what it's about to
  slice. Switch to **Open** to see everything on one page.
- **Sets of parts**: open a 3MF, say how many of each part you want, and Beige
  lays them out over as many plates as it takes. It can split them between
  your printers.
- **Checks your model first**: overhangs, thin bits, holes, whether it needs
  supports. One-click fixes.
- **Goals, not 300 settings**: Everyday, Fast, Strong or Pretty set layer
  height, walls and infill for you. Works with 0.4, 0.6 and 0.8 nozzles.
- **Sends over Wi-Fi** and starts the print, with a preview of the layers and a
  view of the printer's camera (live video on the K1C).
- **All your printers at a glance**: one pill each at the top with live status.
  Click one to print on it; pause, resume or cancel any of them from one list.
- **Learns your printer**: every print records how long it really took, so the
  time estimates get closer the more you print.
- **Batch printing**: want 40 of something? Tick your printers and Beige splits
  the copies between them so they should finish at about the same time. One
  "beds clear" check, then the printers start. (Single-colour, single models.)
- **Finds printers on your network** with one button.
- **Add your printer.** OrcaSlicer's printer profiles are built in, so most
  printers need nothing else. Your own settings can come from an Orca-based slicer. See
  [How to add your printer](docs/add-your-printer.md).

## Printers

| Printer | Status |
|---|---|
| Flashforge AD5X (with the IFS for multi-colour) | ✓ tested |
| Creality K1C (stock firmware) | ✓ tested |
| Snapmaker U1 | ✓ tested |
| Most other printers OrcaSlicer knows | profiles built in, nothing else to install (untested) |
| Any printer in your own OrcaSlicer, Orca-Flashforge or Snapmaker Orca | add it yourself, settings and all (untested) |

"Tested" means real prints on that model; not every newer feature has been tried
on real hardware.

Sending over Wi-Fi:

- **Klipper / Moonraker, Creality stock firmware, Flashforge**. Of these, only
  the three printers above have been tried.
- **Experimental: OctoPrint, PrusaLink, Bambu Lab (LAN mode), Elegoo SDCP,
  Duet / RepRapFirmware.** They've only been run against stand-in (fake)
  printers, never a real one. Watch your first print, and please say how it went.
- Anything else can slice and save the file.

## Install

Windows 10 or 11. **One install, nothing else needed**: Beige comes with its own
copy of OrcaSlicer's engine (2.5.3) and the profiles for its printers, kept
private to Beige. If you already have OrcaSlicer or another slicer installed, it
isn't touched.

**Install:** download `BeigeSlicer-<version>-setup.exe` from
[Releases](https://github.com/ladbeige/beige-slicer/releases) and run it. It
installs for your user only (no admin prompt), adds Beige Slicer to the Start
menu, and updates in place when you run a newer one. Uninstalling keeps your
settings.

The installer isn't code-signed, so Windows SmartScreen will warn you the first
time: click **More info**, then **Run anyway**.

**Run from the source code** instead:

1. Install [Python 3.12+](https://www.python.org/downloads/) (tick "Add to PATH").
2. Download this repo (green **Code** button, **Download ZIP**) and unzip it.
3. In that folder, run `pip install -r requirements.txt`, then
   `python tools/get_orca.py` (downloads the engine, about 200 MB). For K1/K1C photos in Discord posts also run `python tools/get_go2rtc.py`.
4. Double-click **Start Beige Slicer.vbs**.

**Build the installer yourself:** `python installer/build.py` (needs
[Inno Setup 6](https://jrsoftware.org/isinfo.php)). It packs the app, the
engine and Python's official embeddable build, all private to Beige.

## Print Lads: your printers talk in Discord
Press **Discord** (top right), then **Connect Discord**, pick a server and channel on Discord's page and press Authorize. Your printers then post when a print starts, at halfway and when it's done, with a picture. Failed or cancelled prints stay quiet. It only reads status and never controls a printer.

- Posts go straight from your PC to your channel. Nothing goes through the developer. See [PRIVACY.md](PRIVACY.md) and [TERMS.md](TERMS.md).
- Beige has to be running to post. It can keep watching from the tray (bottom right) after you close its window, and start with Windows if you tick that.
- Photos: the Snapmaker U1 and other Klipper printers with a camera give a real photo. The K1C needs ffmpeg on the PC for a photo (Beige bundles go2rtc); without it, and for the AD5X, the post shows the model's preview.
- Beige now uses port 8075 (or the next free one up to 8079).

## Your settings stay on your PC

Printer IPs, check codes and learned print times are saved in
`%LOCALAPPDATA%\BeigeSlicer`, never in this folder, and nothing is sent
anywhere except to your own printers. The app only listens on your own PC
(127.0.0.1).

## How it works

See [How it works](docs/how-it-works.md). Sample models to try are in [examples](examples/). Licences of bundled parts are in [THIRD-PARTY.md](THIRD-PARTY.md).

## Licence

Copyright (C) 2026 ladbeige. Free and open source under the
[GNU General Public License v3.0](LICENSE).

You can use it, share it, and change it. If you share or sell a changed
version, you must share its source code under the same licence, so Beige
Slicer and anything made from it stay free and open.

Bundled libraries and fonts keep their own licences: see
[THIRD-PARTY.md](THIRD-PARTY.md).
