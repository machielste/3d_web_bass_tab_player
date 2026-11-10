# Third-party components and format references

- Three.js 0.180.0: https://github.com/mrdoob/three.js — MIT. Installed locally
  through npm; its license is in `node_modules/three/LICENSE`.
- PyCryptodome: https://www.pycryptodome.org/ — BSD/public-domain components.
  Installed in the project virtual environment.
- Pillow: https://python-pillow.org/ — MIT-CMU/HPND and bundled library notices.
  Used for library artwork; installed in the project virtual environment.
- vgmstream r2168 (Windows x64, Linux x86_64): https://github.com/vgmstream/vgmstream —
  ISC and bundled codec licenses. The original distribution and its `COPYING` file are
  retained under `.tools/vgmstream/`. The launcher and the portable build download
  the official release and verify its SHA-256 checksum.
- RS2IR Converter by Jeremy Terhune:
  https://github.com/jermn007/rs2ir-converter — MIT. Its PSARC and SNG layout
  explanations informed `tabplayer/psarc.py` and `tabplayer/sng.py`; its notice is retained in
  `LICENSE-RS2IR.txt`. The complete converter is not a runtime dependency.
- RocksmithToolkit: https://github.com/rscustom/rocksmith-custom-song-toolkit —
  reference for Rocksmith 2014 chart layout and phrase difficulty semantics.
  Technique masks and single-note/chord layouts were checked against
  `RocksmithToolkitLib/Sng/Constants.cs`, `Sng2014HSL.cs` and
  `Sng2014FileWriter.cs` in that repository.
- ToneLib `.song` archive/XML knowledge comes from the adjacent Transcriber V3
  project's generated archives. ToneLib does not publish a format specification;
  only the documented subset is supported here.

No recordings or song archives are bundled with the application.

Portable builds include Python, Pillow, PyCryptodome and Three.js notices under
`licenses/`, including Python's bundled-component notices. The vgmstream
distribution and its notices are under `_internal/.tools/vgmstream/`.
PyInstaller (https://pyinstaller.org/) is a build-only dependency; its bootloader
exception permits redistribution of the generated application.
