# Beige Slicer

Drop a model, pick what it's for, press one button. It slices with the real
AD5X profiles and sends the print to the printer over Wi-Fi.

## Start it
Double-click **Beige Slicer** (the only thing in the Beige Slicer folder). It
opens in its own window, with no black command window. Close the window and
everything stops. Starting it again while it's open just opens another window.

Needs: Python 3 and Orca-Flashforge installed (it uses Orca-Flashforge's
slicing engine and AD5X profiles, so prints match what Orca-Flashforge makes).
Everything else is in this folder, so no internet is needed apart from the
printer's Wi-Fi.

Moved the folder or copied it to another PC and the shortcut doesn't work?
Double-click `files\Start Beige Slicer.vbs` once. The app opens and the
shortcut fixes itself.

Your settings (printer IP, check code, learned print times) live in
`%LOCALAPPDATA%\BeigeSlicer`, not here, so a newer version can simply replace
this folder. `server.log` there has the details if something goes wrong.

Want a photo on the empty screen? Put `printer.jpg` in `filespp\me`.

## Connect the printer (once)
Tap the status pill at the top right, then:
1. **Find my printer on this Wi-Fi.** That fills in the IP and serial number.
   If nothing is found (common when the PC and printer are on different Wi-Fi
   networks, like an IoT or guest one), type the IP from the printer's network
   screen and press **Look up**. That asks the printer directly and fills in
   the serial number.
2. **Check code:** 8 characters, shown on the printer's network screen (the
   same screen as LAN-only mode). Making a new code on the printer means
   entering it here again.
3. **Save and connect.** The pill turns green and the filament slots show what
   is really loaded in the IFS.

These are saved in `config.json` next to `server.py`, on this PC only.

## Works now
- STL or 3MF in, 3D view of the AD5X bed
- Goals: Fast / Everyday / Strong / Pretty / Speed test
- Checks with one-tap fixes and Undo: too big, made in inches, better way up,
  parts hanging in the air (red), small base, holes, TPU too fast, empty slot
- **Real slicing** with Orca-Flashforge and the AD5X 0.4 profiles. The material
  profile follows the slot (PLA, Silk, Matte, HS PETG, TPU 95A, ABS, ASA)
- **Exact time and grams** after slicing
- **Send and print over Wi-Fi**, using the slot you picked
- Live status: ready, printing %, pause / resume / cancel
- **Save G-code** for a USB stick if Wi-Fi isn't set up
- **Multicolour, up to 4 colours:**
  - **3MF projects** (MakerWorld, Bambu Studio, OrcaSlicer): sliced as they are, so
    parts, **painted colours** and modifiers all keep working. First plate only.
  - **Several STLs at once** (one per colour, exported from the same design so
    they line up). Each file becomes one colour.
  - Pick an IFS slot for each colour. The app starts with the closest spool
    colours. After slicing it knows which colours are really used (painted
    models often list extras) and gives each its own slot, re-slicing if that
    changed a material.
  - Shows grams per colour, and warns when two colours share a slot or when
    materials are mixed (PLA with PETG rarely sticks)
- **Layer preview** after slicing: the real toolpaths, layer by layer, coloured
  by what each line is (walls, infill, supports...) or by filament. Slider and
  play button, tap a colour to hide it. It warns about **gaps**: layers in the
  middle that print nothing, so whatever is above starts in the air
- **Watch** (top right): follow the print with
  - **Printer camera**: Flashforge's camera, shown by itself once the printer reports
    one (the AD5X has none built in)
  - **Phone**: an old phone on a stand with DroidCam or IP Webcam (both free).
    Type the IP the app shows. The phone must be on the same Wi-Fi as this PC
  - **USB webcam** on this PC (only useful if the PC is next to the printer)
  - **Live layers**: no camera, the layer preview follows the layer being printed
    (for prints sent from the app while it's running)
  Progress, layer, time left and temperatures show under every view.
- **Total time, not just printing time**: adds getting ready (heating, bed
  check, soak, flow calibration) to the slicer's time, and changes as you pick
  options. It **learns from your printer**: every print sent from the app is
  timed (`%LOCALAPPDATA%\BeigeSlicer\history.json`), and later estimates use those real times
- **Before and after printing** (remembered between prints):
  - Bed check: **Quick** (3 × 3 spots over just the print area, added to the
    G-code), **Normal** (the printer's own whole-bed check), or **Skip**
  - Heat soak: off, 2 min or 5 min after the bed heats (the app suggests 5 min for ABS/ASA)
  - Lift and park the head at the back when done
  - The printer's own flow calibration

## Not yet
- Painted colours show in the slicer result, not in the 3D preview
  (the preview colours whole parts)
- 3MF models keep the designer's orientation (no "better way up" check)
- Tested only against a fake printer so far. First real-printer test: see below
- Snapmaker U1: profiles are found, but Snapmaker Orca's command line crashes
  loading them (2026-11-22). Its Wi-Fi sending (Moonraker) is written but untested

## First real test on the AD5X
1. Connect as above. Does the pill say **ready**, and do the slots match the IFS?
2. Slice `test-models/beigelad-coin.stl` on Everyday with a PLA slot.
3. Send and print. Check: does it start, level, and pull from the slot you picked?
4. If the printer refuses or uses the wrong slot, note the message. The slot
   mapping fields come from community API docs and may need adjusting.
5. Quick bed check: pick **Quick** and print the coin. Does it probe only a
   few spots around the coin? If the print stops with an error, stock firmware
   doesn't accept it: use Normal (and tell me the message).
6. Multicolour: print something small in 2 colours (two STLs, or a MakerWorld
   3MF). Check each colour comes from the slot the app showed.

## How it fits together
- `server.py`: local app server (127.0.0.1 only, blocks requests from other sites)
- `engine/slicer.py`: flattens the Orca profiles and runs the slicer command line
- `engine/connect.py`: Flashforge LAN API (port 8898) and Moonraker (U1, ZMOD)
- `engine/import3mf.py`: reads 3MF parts and colours for the preview
- `engine/printers.json`: one entry per printer. Adding a printer is mostly a new entry
