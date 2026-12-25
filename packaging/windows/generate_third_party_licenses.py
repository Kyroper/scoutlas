"""Regenerate THIRD_PARTY_LICENSES.txt from the build environment (run with the build venv's python).

    <venv>\\Scripts\\python.exe packaging\\windows\\generate_third_party_licenses.py

Python-side licences come from the installed distributions, the Python runtime licence from the interpreter's own
LICENSE.txt, UI licences from ui/node_modules, and the libraries compiled into those binaries from the licenses folder
next to this file. Nothing is downloaded.
"""
from __future__ import annotations

import json
import sys
from importlib import metadata
from importlib.util import find_spec
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parents[1]
OUT = HERE / "THIRD_PARTY_LICENSES.txt"

PY_PACKAGES = ["zstandard", "pywebview", "pythonnet", "clr_loader", "bottle", "cffi", "pycparser", "typing_extensions", "pyinstaller"]
UI_PACKAGES = [
    "react", "react-dom", "scheduler", "@tanstack/react-virtual", "@tanstack/virtual-core", "lucide-react", "flag-icons",
    "@fontsource-variable/geist", "@fontsource-variable/geist-mono", "@fontsource/barlow", "@fontsource/barlow-condensed",
]

HEADER = """SCOUTLAS - THIRD-PARTY SOFTWARE NOTICES
========================================

Scoutlas is an independent, unofficial tool. It is not affiliated with, endorsed by or sponsored by Electronic Arts Inc.
"EA SPORTS FC" and related names are trademarks of Electronic Arts Inc. Scoutlas reads save files that you own, on your own
computer, and does not modify them.

This package contains (or was built from) the open-source components listed below. Each is distributed under its own
licence, reproduced in full after the list.

The MIT licence of Scoutlas covers only Scoutlas itself. The Microsoft files listed under "Microsoft components" stay under
Microsoft's terms. The Microsoft Edge WebView2 Runtime that draws the window is not part of this package; it is the runtime
already installed with Windows.

The save field names in schemas/ build on the field list of https://github.com/mhirst1992/fc26-save-parser.
"""


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").strip()


def python_section() -> list[tuple[str, str, str]]:
    base = Path(sys.base_prefix)
    candidates = [base / "LICENSE.txt", base / "LICENSE"]
    text = next((read(p) for p in candidates if p.is_file()), "")
    if not text:
        raise SystemExit("Python LICENSE.txt not found next to the interpreter")
    return [(f"Python {sys.version.split()[0]} runtime (with the components bundled in its Windows build, e.g. OpenSSL, SQLite, zlib, expat)",
             "Python Software Foundation License and the notices below", text)]


def dist_section(name: str) -> tuple[str, str, str]:
    dist = metadata.distribution(name)
    meta = dist.metadata
    version = meta["Version"]
    license_expression = meta.get("License-Expression") or meta.get("License") or ""
    classifiers = [c.split("::")[-1].strip() for c in (meta.get_all("Classifier") or []) if c.startswith("License ::")]
    texts = []
    for file in dist.files or []:
        parts = [p.lower() for p in file.parts]
        if file.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")) and any(p.endswith(".dist-info") for p in parts):
            texts.append(read(Path(dist.locate_file(file))))
    if not texts:
        texts.append(f"(The distribution ships no licence file. Declared licence: {license_expression or ', '.join(classifiers) or 'see project page'}. "
                     f"Project page: {meta.get('Home-page') or meta.get('Project-URL') or 'n/a'}.)")
    if name == "pyinstaller":
        return f"PyInstaller {version} (the start program inside Scoutlas.exe)", "GPL-2.0-or-later with an exception that allows any licence for the packaged app", "\n\n".join(texts)
    label = license_expression if license_expression and len(license_expression) < 60 else ", ".join(classifiers) or ("MIT" if "Permission is hereby granted, free of charge" in texts[0] else "see text")
    return f"{meta['Name']} {version}", label, "\n\n".join(texts)


def ui_folder(name: str) -> Path:
    modules = APP / "ui" / "node_modules"
    if (modules / name).is_dir():
        return modules / name
    # pnpm keeps the dependencies of dependencies in its own store
    found = sorted((modules / ".pnpm").glob(f"{name.replace('/', '+')}@*/node_modules/{name}"))
    if len(found) != 1:
        raise SystemExit(f"{name}: expected one installed version, found {len(found)}")
    return found[0]


def ui_section(name: str) -> tuple[str, str, str]:
    folder = ui_folder(name)
    package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    license_file = next((p for p in sorted(folder.iterdir()) if p.is_file() and p.name.upper().startswith(("LICENSE", "COPYING"))), None)
    if license_file is None:
        raise SystemExit(f"No licence file for {name}")
    return f"{name} {package['version']}", str(package.get("license", "see text")), read(license_file)


def embedded_sections() -> list[tuple[str, str, str]]:
    """Libraries inside the binaries above that carry no licence file of their own. Versions come from the libraries."""
    import _decimal
    import pyexpat
    import sqlite3
    import ssl
    import zlib

    import zstandard

    texts = HERE / "licenses"
    mit = read(texts / "mit.txt")
    webview_js = Path(find_spec("webview").origin).parent / "js" / "lib"
    for file, notice in (("dom_json.js", "Copyright (c) 2013 Alex Zaslavsky"), ("polyfill.js", "(c) Kyle Simpson"), ("polyfill.js", "Rousan Ali")):
        if notice not in read(webview_js / file):
            raise SystemExit(f"pywebview's {file} changed; check its licence notices")
    return [
        (f"{ssl.OPENSSL_VERSION.rsplit(' ', 3)[0]}", "Apache-2.0", "Copyright The OpenSSL Project Authors. The Apache License 2.0 is reproduced in the Python section above."),
        (f"SQLite {sqlite3.sqlite_version}", "public domain", "The authors of SQLite dedicated the code to the public domain. https://sqlite.org/copyright.html"),
        ("XZ Utils (liblzma)", "public domain", "liblzma, used by Python's lzma module, is in the public domain. https://tukaani.org/xz/"),
        (f"zlib {zlib.ZLIB_RUNTIME_VERSION}", "zlib", read(texts / "zlib.txt")),
        (f"Expat {pyexpat.EXPAT_VERSION.removeprefix('expat_')}", "MIT", read(texts / "expat.txt")),
        (f"mpdecimal {_decimal.__libmpdec_version__}", "BSD-2-Clause", read(texts / "mpdecimal.txt")),
        (f"Zstandard {'.'.join(map(str, zstandard.ZSTD_VERSION))}", "BSD-3-Clause (chosen from BSD-3-Clause OR GPL-2.0)", read(texts / "zstd.txt")),
        (f"proxy_tools {metadata.version('proxy_tools')}", "MIT", "Copyright (c) 2013 Armin Ronacher\nCopyright (c) 2014 Jonathan Tushman\nExtracted from Werkzeug.\n\n" + mit),
        ("domJSON 0.1.2 (in pywebview)", "MIT", "Copyright (c) 2013 Alex Zaslavsky\n\n" + mit),
        ("Native Promise Only 0.8.1 (in pywebview)", "MIT", "Copyright (c) Kyle Simpson\n\n" + mit),
        ("Symbol-ES6 0.1.2 (in pywebview)", "MIT", read(texts / "symbol-es6.txt")),
        ("Microsoft components", "Microsoft software licence terms",
         "These unmodified Microsoft files are included so that Scoutlas can run. They are not covered by the licence of Scoutlas.\n"
         "You may use them only as part of Scoutlas, and Microsoft's terms apply to them. Microsoft does not endorse Scoutlas.\n\n"
         "- Microsoft Edge WebView2 SDK: Microsoft.Web.WebView2.*.dll, WebView2Loader.dll\n  https://aka.ms/webview2-sdk-license\n"
         "- Microsoft .NET libraries: _internal/pythonnet/runtime/System.*.dll, netstandard.dll, Microsoft.Win32.Primitives.dll\n"
         "  https://dotnet.microsoft.com/dotnet_library_license.htm\n"
         "- Microsoft Visual C++ runtime: VCRUNTIME140.dll, VCRUNTIME140_1.dll\n  https://visualstudio.microsoft.com/license-terms/"),
    ]


def main() -> None:
    sections = python_section()
    sections += [dist_section(n) for n in PY_PACKAGES]
    sections += embedded_sections()
    sections += [ui_section(n) for n in UI_PACKAGES]
    lines = [HEADER, "COMPONENT LIST", "--------------"]
    for title, label, _ in sections:
        lines.append(f"- {title}  [{label}]")
    for title, label, text in sections:
        lines += ["", "", "=" * 78, f"{title}", f"Licence: {label}", "=" * 78, "", text]
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB, {len(sections)} components)")


if __name__ == "__main__":
    main()
