# How Beige Slicer works

Drop a model, pick what it's for, press one button. Beige checks the model,
slices it with OrcaSlicer's engine and your printer's real profiles, and sends
it to the printer over Wi-Fi.

## Start it

Double-click **Start Beige Slicer.vbs**. The app opens in its own window, with
no black command window. Close the window and everything stops.

Your settings (printers, IPs, check codes, learned print times) live in
`%LOCALAPPDATA%\BeigeSlicer`, not in the app folder, so a newer version can
simply replace it. `server.log` there has the details if something goes wrong.

Want a photo on the empty screen? Put `printer.jpg` in `app\me`.

## Connect your printers (once)

Click the printer pill at the top right.

1. **Find printers on my network.** Beige looks for Flashforge, Klipper
   (Moonraker) and Creality stock-firmware printers on your network and lists
   them. Press **Use this** to fill in a printer's details.
2. Nothing found? (Common when the PC and printer are on different networks,
   like an IoT or guest Wi-Fi.) Press **Set one up by hand**, pick the printer
   and type its IP from the printer's network screen.
3. **Flashforge only: check code.** 8 characters, shown on the printer's network
   screen. Making a new code on the printer means entering it here again.
4. **Save and connect.**

## Your printers at the top

Every printer you've set up gets a pill at the top: **AD5X · ready**,
**K1C · printing 42%**, **U1 · finished**. Green is ready, orange is busy, red
can't be reached. The solid black pill is the one you're printing on.

- Click another printer's pill to switch to it. Each printer keeps its own
  connection, nozzle and spools, so nothing needs typing again.
- Click the black pill to open **Printers**: every printer's status, with
  **Pause**, **Resume** and **Cancel print** for the ones printing. Click a
  printer's name to change its settings.
- When a print finishes or is cancelled, press **All good, bed's clear** once
  you've taken it off. (On Flashforge printers this also clears the "done"
  screen over the network; if the printer refuses, tap Done on its screen.)

Your printer isn't one of the built-in three? See
[How to add your printer](How%20to%20add%20your%20printer.md).

## What it does

- **STL or 3MF in**, with a 3D view of your printer's bed.
- **Goals instead of settings**: Fast, Everyday, Strong, Pretty. Each sets layer
  height, walls, infill and solid tops and bottoms. Layer heights scale with the
  nozzle (0.4, 0.6, 0.8).
- **Checks with one-tap fixes and Undo**: too big, made in inches, better way up,
  parts hanging in the air, small base, holes, TPU too fast, empty slot.
- **Real slicing** with OrcaSlicer's engine and the printer maker's profiles,
  plus fixes tested on real prints (corner speeds and fans on the AD5X, a bigger
  purge, thicker tops and a flow limit on the K1C).
- **Exact time and grams** after slicing.
- **Send and print over Wi-Fi**, with pause, resume and cancel. Or **Save G-code**
  for a USB stick.
- **Multicolour on the AD5X (IFS), up to 4 colours**: 3MF projects with painted
  colours (first plate), or several STLs, one per colour.
- **Layer preview** after slicing: the real toolpaths, layer by layer. It warns
  about gaps (layers that print nothing, so what's above starts in the air).
- **Batch printing**: one model, lots of copies. Tick your printers and Beige
  slices each printer's plate with its own profile, splits the copies so they all
  finish about the same time, then starts every printer after one "beds clear"
  check. Try again or print again without slicing again.
- **Spools**: printers that report what's loaded (AD5X) show their real spools.
  Others (K1C, U1) remember the spools you set, per printer. A multicolour model on
  a one-nozzle printer gets a check with a one-tap "print in one colour".
- **Watch** (top right): the printer's camera (live video from a Creality K1 or
  K1C, pictures from a Snapmaker U1, Flashforge's add-on camera), an old phone (DroidCam or IP Webcam), a USB webcam, or live layers
  following the print.
- **Total time, not just printing time**: adds heating and bed checks to the
  slicer's time. It **learns your printer**: every print sent from the app is
  timed, and later estimates use those real times.
- **Before and after printing**: bed check (Quick, Normal or Skip), heat soak,
  park the head, bed grip (corner ears or a full brim), a tune when it's done.
  Shown as one line until you press **Change**.

## Printers

| Printer | Slices with | Sends with |
|---|---|---|
| Flashforge AD5X | Beige's built-in OrcaSlicer 2.5.3, AD5X profiles (Flashforge's 0.8 mm retraction kept) | Flashforge LAN API (IP, serial, check code) |
| Creality K1C | Beige's built-in OrcaSlicer 2.5.3, K1C profiles | Creality stock firmware (IP) |
| Snapmaker U1 | Beige's built-in OrcaSlicer 2.5.3, U1 profiles | Moonraker (IP) |
| Your own | The Orca-based slicer you added it from | Moonraker, Creality, Flashforge, or save the file |

The built-in engine lives in `orca\` and its profiles in `orca-profiles\`, both
private to Beige. An OrcaSlicer you installed yourself is never used or changed
for the built-in printers.

## Not yet

- Painted colours show in the slicer result, not in the 3D preview (the
  preview colours whole parts).
- 3MF models keep the designer's orientation (no "better way up" check).
- Batch works with single-colour models (not 3MF projects).

## How it fits together

- `server.py`: the local app server (127.0.0.1 only, blocks requests from other sites)
- `app/index.html`: the whole app page
- `engine/slicer.py`: flattens the Orca profiles and runs the slicer command line
- `orca/`, `orca-profiles/`: the built-in OrcaSlicer engine and its printer profiles
- `get_orca.py`: downloads the engine when running from source
- `engine/connect.py`: Flashforge LAN API, Moonraker, Creality stock firmware
- `engine/printers.json`: one entry per built-in printer
- `engine/myprinters.py`: adding your own printer from an Orca-based slicer
- `engine/batch.py`, `engine/plateview.py`: batch splitting and plate pictures
- `engine/netscan.py`: finding printers on the network
- `engine/timing.py`: learning how long prints really take
- `engine/import3mf.py`, `engine/repair.py`: 3MF parts and colours, fixing broken models
