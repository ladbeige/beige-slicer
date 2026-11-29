# How to add your printer to Beige Slicer

Beige Slicer comes with three printers it has been tested on (Flashforge AD5X,
Creality K1C, Snapmaker U1). You can add your own, and bring your settings with
it, as long as you use an **Orca-based slicer**:

- OrcaSlicer
- Orca-Flashforge
- Snapmaker Orca
- Bambu Studio (untested)

Other slicers (PrusaSlicer, Cura) can't be imported. Install OrcaSlicer
(free), add your printer there, and follow the steps below.

## 1. Get your printer into your slicer first

Open your Orca-based slicer and check your printer is set up there, the way you
like it. If you've tuned settings (speeds, temperatures, your own filament),
**save them as presets** (the save icon next to each setting list). Beige Slicer
reads those saved presets straight from your PC. You don't need to export anything.

## 2. Add it in Beige Slicer

1. Open Beige Slicer and click the **printer** button (top right).
2. Click **Add my printer**.
3. Pick your printer from the list. **Your own saved presets are marked ★** and
   come first; type in the search box to find one fast (e.g. "Kobra", "Voron", "K1").
4. **Print settings**: your own saved process is picked first if you have one.
   Otherwise the printer maker's 0.20 mm "Standard".
5. **Connection**: Beige guesses this from the printer. Change it if needed:

   | Your printer | Pick |
   |---|---|
   | Klipper printers: Voron, Sovol, Elegoo, Qidi, Snapmaker, anything with Mainsail/Fluidd | **Klipper / Moonraker** (port 7125; Snapmaker U1 uses 80) |
   | Creality on stock firmware: K1, K1C, K1 Max, Ender-3 V3, Hi | **Creality stock firmware** |
   | Flashforge AD5X, Adventurer 5M / 5M Pro | **Flashforge** |
   | Anything else (or you'd rather use a USB stick) | **No connection** (slice, then save the file) |

6. Give it a name and click **Add it**.
7. Fill in the IP address (and anything else it asks for), then **Save and connect**.
8. It gets its own pill at the top. Click it to print on it.

## What carries over, and what Beige adds

- **From your slicer:** the printer itself (bed size, start and end code), your
  chosen print settings, and your filament presets (yours first, then the maker's,
  then generic ones) for PLA, PETG, TPU, ABS and ASA.
- **From Beige, on top:** the goal you pick (Everyday, Fast, Strong, Pretty)
  sets layer height, walls and infill, and Beige keeps the top and bottom solid.
  Everything else (speeds, temperatures, fans, retraction) stays as you had it.

## Good to know

- Added printers show as **"(yours, untested)"**. The three built-in ones say
  **✓ tested** because they've printed real parts from Beige Slicer.
- Do a small test print first (a 20 mm cube or a calibration square).
- Change a preset in your slicer later? Just restart Beige Slicer: it reads your
  presets fresh each time it starts. (If you **rename** or delete the preset,
  remove the printer in Beige Slicer and add it again.)
- Removing a printer from Beige Slicer never touches your slicer's presets.
- Your added printers are kept in `%LOCALAPPDATA%\BeigeSlicer\my_printers.json`,
  so updating Beige Slicer doesn't remove them.
- Got it printing well? That's how a printer earns ✓ tested. Tell us the
  printer and firmware version.
