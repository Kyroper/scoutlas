"""Check the code inside a frozen Scoutlas.exe: the window bridge is there, and no path of the build PC is.

    python check_package.py <Scoutlas.exe> <forbidden text> [<forbidden text> ...]

The archive inside the executable is compressed, so a plain search of the file cannot see either.
"""
import sys
import tempfile
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

REQUIRED = {"webview", "webview.platforms.winforms", "webview.platforms.edgechromium", "clr"}


def main(executable: str, *forbidden: str) -> int:
    archive = CArchiveReader(executable)
    contents = {name: archive.extract(name) for name in archive.toc if name != "PYZ.pyz"}
    with tempfile.TemporaryDirectory() as folder:
        pyz = Path(folder, "PYZ.pyz")
        pyz.write_bytes(archive.extract("PYZ.pyz"))
        modules = ZlibArchiveReader(str(pyz))
        contents.update({name: modules.extract(name, raw=True) for name in modules.toc})
    missing = REQUIRED - set(contents)
    texts = [text.lower().encode(encoding) for text in forbidden for encoding in ("utf-8", "utf-16-le")]
    leaks = [name for name, data in contents.items() if data and any(text in bytes(data).lower() for text in texts)]
    print(f"{len(contents)} parts checked; missing: {sorted(missing) or 'none'}; build paths in: {sorted(leaks) or 'none'}")
    return 1 if missing or leaks else 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
