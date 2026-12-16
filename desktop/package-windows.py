"""Write an Explorer-compatible ZIP with the executable at its root."""

import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


root, archive = map(Path, sys.argv[1:])
logo = Path(__file__).with_name("src").joinpath("locket.png").read_bytes()
if logo not in (root / "Locket Recorder.exe").read_bytes():
    raise RuntimeError("Windows executable is missing the squirrel icon")

with ZipFile(archive, "w", ZIP_DEFLATED, compresslevel=9, allowZip64=False) as output:
    for file in sorted(root.rglob("*")):
        if file.is_file():
            output.write(file, file.relative_to(root).as_posix())

with ZipFile(archive) as output:
    names = output.namelist()
    for required in ("Locket Recorder.exe", "resources/app.asar", "locales/en-US.pak"):
        if required not in names:
            raise RuntimeError(f"Missing Windows recorder file: {required}")
    bad_file = output.testzip()
    if bad_file:
        raise RuntimeError(f"Windows recorder ZIP failed its CRC check: {bad_file}")
