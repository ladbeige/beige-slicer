# How Beige Slicer works

Drop a model, pick what it's for, press Print. Beige checks the model,
slices it with OrcaSlicer's engine and your printer's real profiles, and sends
it to the printer over Wi-Fi.

## Start it

Open **Beige Slicer** from the Start menu (or, running from the source code,
double-click **Start Beige Slicer.vbs** in the main folder). The app opens in its own window, with
no black command window. Close the window and everything stops.

Your settings (printers, IPs, check codes, learned print times) live in
`%LOCALAPPDATA%\BeigeSlicer`, not in the app folder, so a newer version can
simply replace it. `server.log` there has the details if something goes wrong.

Want a photo on the empty screen? Put `printer.jpg` in `app\me`.

The installer isn't code-signed, so Windows SmartScreen will warn you when you
run it: click **More info**, then **Run anyway**.

## Connect your printers (once)

Click the printer pill at the top right.

1. **Find printers on my network.** Beige looks for Flashforge, Klipper
   (Moonraker) and Creality stock-firmware printers, plus the experimental kinds
   (OctoPrint, PrusaLink, Bambu Lab, Elegoo, Duet), and lists what answers.
   Press **Use this** to fill in a printer's details.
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

If your router gives a printer a new address, Beige looks for it (Flashforge by
serial number, others by the network name saved from **Use this**).

- Click another printer's pill to switch to it. Each printer keeps its own
  connection, nozzle and spools, so nothing needs typing again.
- Click the black pill to open **Printers**: every printer's status, with
  **Pause**, **Resume** and **Cancel print** for the ones printing. Click a
  printer's name to change its settings.
- When a print finishes or is cancelled, press **All good, bed's clear** once
  you've taken it off. (On Flashforge printers this also clears the "done"
  screen over the network; if the printer refuses, tap Done on its screen.)

### Experimental connections

OctoPrint, PrusaLink, Bambu Lab (LAN mode), Elegoo SDCP and Duet /
RepRapFirmware are marked **experimental** in the app. They've only been run
against stand-in (fake) printers, never a real one. Stay by the printer for the
first send.

Your printer isn't one of the built-in three? See
[How to add your printer](add-your-printer.md).

## What it does

- **STL or 3MF in**, with a 3D view of your printer's bed.
- **Guided or Open**: Guided (the default) goes one step at a time: File, How
  many and Plates (for sets), Settings, Filament, Checks, then Slice with a
  summary of everything. Open shows it all on one page.
- **Sets of parts**: a 3MF without painted colours is treated as a box of parts.
  Say how many of each, and Beige lays them out over as many plates as it takes
  (shared evenly, or filling each plate). **Slice all plates** makes one G-code
  file per plate. The Project box tracks what's been sent, is printing or is done.
- **Split between printers**: tick the printers to share a set between. **Even it
  out** slices a small test plate for each and splits the parts so they should
  finish at about the same time. Pick each printer at the top to slice and send
  its share.
- **Goals instead of settings**: Fast, Everyday, Strong, Pretty. Each sets layer
  height, walls, infill and solid tops and bottoms. Layer heights scale with the
  nozzle (0.4, 0.6, 0.8). **Orca extras** lets you change those numbers.
- **Checks with one-tap fixes and Undo**: too big, made in inches, better way up,
  parts hanging in the air, small base, holes, TPU too fast, empty slot.
- **Real slicing** with OrcaSlicer's engine and the printer maker's profiles,
  plus fixes added after real prints (corner speeds and fans on the AD5X, a
  bigger purge, thicker tops and a flow limit on the K1C).
- **Time and grams from the slicer** after slicing.
- **Send and print over Wi-Fi**, with pause, resume and cancel. Or **Save G-code**
  for a USB stick.
- **Multicolour** on printers with several slots or toolheads (AD5X IFS,
  Snapmaker U1), 4 slots: multi-colour 3MFs, painted 3MFs (first plate only,
  printed from the slots you pick), or several STLs, one per colour.
- **Layer preview** after slicing: the real toolpaths, layer by layer. It warns
  about gaps (layers that print nothing, so what's above starts in the air).
- **Batch printing**: one model, lots of copies. Tick your printers and Beige
  slices each printer's plate with its own profile, splits the copies so they
  should finish at about the same time, then starts the printers after one
  "beds clear" check. Try again or print again without slicing again.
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
| Your own | Beige's built-in profiles, or the Orca-based slicer you added it from | Moonraker, Creality, Flashforge, an experimental connection, or save the file |

The built-in engine lives in `orca\` and its profiles in `orca-profiles\`, both
private to Beige. An OrcaSlicer you installed yourself is never used or changed
for the built-in printers.

## Not yet

- Painted colours show in the slicer result, not in the 3D preview (the
  preview colours whole parts).
- 3MF models keep the designer's orientation (no "better way up" check).
- Batch works with single-colour models (not sets or painted 3MFs).

## How it fits together

- `server.py`: the local app server (127.0.0.1 only, blocks requests from other sites)
- `app/index.html`: the whole app page
- `engine/slicer.py`: flattens the Orca profiles and runs the slicer command line
- `orca/`, `orca-profiles/`: the built-in OrcaSlicer engine and its printer profiles
- `tools/get_orca.py`, `tools/get_go2rtc.py`: download the engine and the camera helper when running from source
- `engine/discordlink.py`, `engine/watcher.py`, `engine/k1cam.py`, `engine/tray.py`, `engine/startup.py`: Print Lads (Discord posts), the tray icon and Start with Windows
- `engine/connect.py`: Flashforge LAN API, Moonraker, Creality stock firmware,
  and the list of connection types
- `engine/drv_*.py`: the experimental connections (OctoPrint, PrusaLink, Bambu,
  Elegoo, Duet)
- `engine/printers.json`: one entry per built-in printer
- `engine/myprinters.py`: adding your own printer from an Orca-based slicer
- `engine/batch.py`, `engine/plateview.py`: batch splitting and plate pictures
- `engine/netscan.py`: finding printers on the network
- `engine/timing.py`: learning how long prints really take
- `engine/import3mf.py`, `engine/repair.py`: 3MF parts and colours, fixing broken models
