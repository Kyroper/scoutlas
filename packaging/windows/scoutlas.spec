# PyInstaller onedir specification for the read-only Scoutlas app.
# Build from the repository root after `cd ui; pnpm run build`.
from pathlib import Path


ROOT = Path(SPECPATH).resolve().parents[1]
UI_DIST = ROOT / "ui" / "dist"
SCHEMAS = ROOT / "schemas"

if not UI_DIST.is_dir():
    raise SystemExit(f"Missing Vite production output: {UI_DIST}")
if not (SCHEMAS / "fc26_structural.json").is_file():
    raise SystemExit(f"Missing schema manifest: {SCHEMAS}")
if not (Path(SPECPATH) / "version_info.txt").is_file():
    raise SystemExit("Missing version_info.txt next to the spec")


a = Analysis(
    [str(ROOT / "src" / "scoutlas" / "desktop.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[
        (str(UI_DIST), "ui-dist"),
        (str(SCHEMAS), "schemas"),
    ],
    # desktop.py imports pywebview lazily so that headless/API use does not
    # require a GUI. PyInstaller cannot see that import during static
    # analysis; keep the Windows bridge explicit or the frozen EXE silently
    # falls back to Edge app mode (and may fail on machines where that window
    # cannot be detected).
    hiddenimports=[
        "webview",
        "webview.platforms.winforms",
        "webview.platforms.edgechromium",
        "clr",
        "zstandard",
        "scoutlas.fc27_save",
        "scoutlas.fc27_container",
        "scoutlas.fc27_db",
        "scoutlas.game_names",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "_tkinter",
        "tcl",
        "tk",
        "unittest",
        "test",
        "pydoc",
        # Scoutlas serves its already-built UI from its own loopback HTTP
        # server. pywebview's optional SSL helper is never used, but its
        # lazy imports otherwise pull the full cryptography wheel into the
        # frozen app.
        "cryptography",
        # bottle can use these template engines; Scoutlas never does.
        "jinja2",
        "markupsafe",
        # The Windows build is deliberately pinned to WinForms/WebView2.
        "webview.platforms.android",
        "webview.platforms.cef",
        "webview.platforms.cocoa",
        "webview.platforms.gtk",
        "webview.platforms.qt",
        # clr_loader uses CFFI strictly in ABI mode (cdef + dlopen). These
        # modules only support compiling/verifying new C extensions at
        # runtime, and otherwise drag setuptools/distutils into the package.
        "cffi._shimmed_dist_utils",
        "cffi.ffiplatform",
        "cffi.pkgconfig",
        "cffi.recompiler",
        "cffi.setuptools_ext",
        "cffi.verifier",
        "cffi.vengine_cpy",
        "cffi.vengine_gen",
    ],
    noarchive=False,
)

# Files the libraries bring along for other systems and for developers; the app is 64-bit Windows only.
# The WebView2 loaders for x86 and arm64 stay: pywebview stops at start-up when one of the three folders is missing.
UNUSED = ("pywebview-android.jar", "webbrowserinterop.x86.dll", "dlls\\x86", "python.runtime.xml")


def used(entry):
    return not any(part in entry[0].lower().replace("/", "\\") for part in UNUSED)


a.binaries = [entry for entry in a.binaries if used(entry)]
a.datas = [entry for entry in a.datas if used(entry)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    name="Scoutlas",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    exclude_binaries=True,
    # The packaged product is a desktop app; do not expose the backend console
    # window to end users. Startup failures are surfaced by desktop.py.
    console=False,
    # File Properties / SmartScreen metadata (company, product, version).
    version=str(Path(SPECPATH) / "version_info.txt"),
    icon=str(Path(SPECPATH) / "scoutlas.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Scoutlas",
)

