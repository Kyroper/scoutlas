# Building the Windows package

You need Python 3.13, Node.js 20 or newer, pnpm and, for the installer, [Inno Setup](https://jrsoftware.org/isinfo.php) 6.3 or newer.
Users of the finished package need none of these.

```powershell
pip install -e . pyinstaller
cd ui; pnpm install --frozen-lockfile; cd ..
.\packaging\windows\build-onedir.ps1 -InnoSetupPath "C:\Program Files (x86)\Inno Setup 6"
```

| Result | |
|---|---|
| `dist\Scoutlas\` | the program folder |
| `dist\Scoutlas-Setup-<version>.exe` | the per-user installer (only with `-InnoSetupPath`) |
| `dist\Scoutlas-Setup-<version>.exe.sha256` | its checksum, published next to it |
| `dist\Scoutlas-package-manifest.json` | size and SHA-256 of every file |

`-SkipUiBuild` uses the existing `ui\dist`, `-Launch` starts the result and `-PythonPath` chooses another Python.

## What the build checks

The package is made in a temporary folder and replaces `dist\Scoutlas` only when every check passes:

- Scoutlas is not running.
- No user data, save, database, log, source or note is inside, and no EA game data.
- No path of the build computer is in any file, including the compressed code inside `Scoutlas.exe`.
- The window bridge, interface, schemas, `Scoutlas.exe.config` and licence texts are inside.
- The package is smaller than 64 MB, and `pyproject.toml` and `version_info.txt` name the same version.

`Scoutlas.exe.config` lets .NET load the window components when the files carry Windows' "downloaded" mark. Without it
the window does not open for people who unpack a downloaded zip.

## Before a release

1. Set the version in `pyproject.toml`, `src/scoutlas/__init__.py` and `packaging/windows/version_info.txt`.
2. After a dependency change run `python packaging\windows\generate_third_party_licenses.py`.
3. Build with `-InnoSetupPath`, install the result and import a save. Then install it over the previous version and
   check that the careers are still there.

User data is in `%LOCALAPPDATA%\Scoutlas`, never in the program folder, so an update does not touch it.
