# Third-party code and fonts

Beige Slicer bundles these, each under its own licence:

| What | Where | Licence |
|---|---|---|
| [three.js](https://threejs.org) r160 and its addons (OrbitControls, STLLoader, FontLoader, TextGeometry, BufferGeometryUtils) | `app/lib/` | MIT, Copyright 2010-2023 Three.js Authors, see `app/lib/LICENSE.txt` |
| Helvetiker Bold (the letters the sample models use, from three.js) | inside `app/index.html` | MgOpen font licence, see `app/lib/HELVETIKER-LICENSE.txt` |
| [Archivo](https://github.com/Omnibus-Type/Archivo) | `app/fonts/archivo-*` | SIL Open Font License 1.1, see `app/fonts/OFL-Archivo.txt` |
| [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) | `app/fonts/jetbrains-mono-*` | SIL Open Font License 1.1, see `app/fonts/OFL-JetBrainsMono.txt` |

Beige Slicer's slicing engine is OrcaSlicer, used unchanged:

| What | Where | Licence |
|---|---|---|
| [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer) 2.5.3 portable build (downloaded by `tools/get_orca.py`, included in the installer) | `orca/` | AGPL-3.0, see `orca/LICENSE.txt`. Source: https://github.com/OrcaSlicer/OrcaSlicer/tree/v2.5.3 |
| OrcaSlicer 2.5.3 printer profiles (all brands, data files only) and its filament library | `orca-profiles/` | AGPL-3.0, see `orca-profiles/ORCASLICER-LICENSE.txt` |

The installer also includes, unchanged:

| What | Where | Licence |
|---|---|---|
| [Python](https://www.python.org) 3.12.10 embeddable build | `python/` | Python Software Foundation License, see `python/LICENSE.txt` |
| [Pillow](https://python-pillow.org) 11.3 | `python/Lib/site-packages/` | MIT-CMU (HPND), see its `LICENSE` file |
| [go2rtc](https://github.com/AlexxIT/go2rtc) 1.9.15 (downloaded by `tools/get_go2rtc.py`): turns a Creality K1 camera into a photo for Discord posts | `go2rtc/` | MIT, see `licenses/go2rtc-LICENSE.txt` |

Beige runs OrcaSlicer as a separate program. To bring your own printer across,
it also reads presets from slicers you have installed (OrcaSlicer,
Orca-Flashforge, Snapmaker Orca, Bambu Studio); those aren't included here.

Printer and brand names are used only to say which printers work.
