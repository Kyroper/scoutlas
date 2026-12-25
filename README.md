# Scoutlas: FC 27 Career Mode scouting and squad manager

**A free Windows companion app for EA SPORTS FC 27 Career Mode that reads your own save file.**

Find wonderkids, regens and bargains in the player database of *your* career, follow how your squad develops,
keep a transfer shortlist and see what changed between two saves: ratings, potential, transfers and contracts.
Offline, open source, and it never changes your save.

![Overview of a career](docs/screenshots/overview.png)

> Scoutlas is an independent fan project. It is **not affiliated with, endorsed by or connected to Electronic Arts Inc.**

## What it does

- **Players:** more than 22,000 players of your career with filters for ratings, attributes, PlayStyles, roles, contract, wage and release clause.
- **My Team:** current squad, loans, youth, a timeline per season, development and a season report.
- **Transfer board:** saved players, contracts that end soon, possible regens, notes and priorities, side-by-side comparison.
- **Snapshots:** two saves of a career compared: ratings, potential, club moves, new players.
- **Data health:** where every value comes from and what your save does not contain.
- English, Turkish, Spanish and Italian.

| Player database | My Team |
|---|---|
| ![Players with filters](docs/screenshots/players.png) | ![Current squad](docs/screenshots/my-team.png) |
| **Transfer board** | **Season report** |
| ![Transfer board](docs/screenshots/transfer-board.png) | ![Season report](docs/screenshots/season-report.png) |

*The pictures show an invented career. Every player, club and number in them is made up.*

## Install

1. Download `Scoutlas-Setup-<version>.exe` from the [releases page](https://github.com/Kyroper/scoutlas/releases).
2. Run it. It installs for your Windows account only and needs no administrator rights.
3. Start Scoutlas and choose a career save. The FC 27 save folder is found automatically.

The installer is not code-signed, so Windows SmartScreen may show "Windows protected your PC". **More info → Run anyway**
starts it. To make sure the file is the published one, compare its checksum with the `.sha256` file of the release:

```powershell
Get-FileHash .\Scoutlas-Setup-<version>.exe
```

### You need

- 64-bit Windows 10 (1809 or newer) or Windows 11, with the Microsoft Edge WebView2 Runtime (part of Windows 11 and of current Windows 10)
- A Career Mode save of the PC version of **EA SPORTS FC 27**. FC 26 and older saves are refused.
- FC 27 installed on the same computer, if you want player names. A save stores only name numbers; Scoutlas reads the
  texts from your own game files. Without the game everything else still works.

## Your files are safe

- A save is copied, checked and read from the copy. **Scoutlas never writes to your saves or to the game.**
- It does not attach to the game, read its memory or inject anything.
- There is no account, no telemetry and no upload. The app makes no internet connection.
- Its data is in `%LOCALAPPDATA%\Scoutlas`. **Data health** shows how much space it uses and can clear copies that are no
  longer needed. An update keeps your data, and the uninstaller asks before removing it.

Scoutlas contains no EA game files or databases.

## Real data, or none

A value that cannot be confirmed is not shown as fact. Every value has one of four states, and only the first two can be used in filters.

| State | Meaning | Examples |
|---|---|---|
| `VERIFIED` | Read directly from a checked field of the save | ratings, attributes, wage, release clause, PlayStyles, roles |
| `COMPUTED` | Follows from checked fields without guessing | age, contract years left |
| `HEURISTIC` | An estimate, always marked | market value, regen matches, position fit |
| `UNKNOWN` | Not in the save or not confirmed, never filled in | names without the game installed |

If a game update changes the save structure, the import stops with a message instead of showing guessed players.

## How it works

```mermaid
flowchart LR
    Save["Career save (never changed)"] -->|copy + SHA-256| Copy["Private copy"]
    Copy -->|structure check| Parser["Save parser"]
    Game["Installed game (read only)"] -->|names| Parser
    Parser --> Store["SQLite history"]
    Store --> API["Local API, 127.0.0.1 only"]
    API --> UI["React interface in a WebView2 window"]
```

- **Backend:** Python 3.13, SQLite, `zstandard`. A Full Snapshot stores every player, and a player who did not change is not
  stored again; a Mini Update stores only rating changes and your own club, about 94 KB.
- **Interface:** React and Vite in a `pywebview` window. The local address is protected by a per-start token, and requests from websites are refused.

## Run from source

Windows, Python 3.11 or newer, Node.js 20 or newer and pnpm:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
cd ui
pnpm install --frozen-lockfile
pnpm run build
cd ..
scoutlas-desktop
```

Set `SCOUTLAS_WORKSPACE` to a folder of your choice to keep test data apart from your real careers. The installer is
described in [docs/BUILDING_WINDOWS.md](docs/BUILDING_WINDOWS.md).

For interface work with live reload, start `scoutlas-server` with `SCOUTLAS_INSECURE_DEV=1` and `pnpm run dev` in `ui`.
That variable switches off the token check, so use it only for development. The packaged app ignores it.

## Report a problem

Open an [issue](https://github.com/Kyroper/scoutlas/issues) and describe the steps. The log is
`%LOCALAPPDATA%\Scoutlas\logs\scoutlas.log`; folder paths are removed from it. Please do not attach a save file to a
public issue.

## Development

Scoutlas was built with an AI-assisted workflow. Architecture, data rules and verification against real saves were
directed and checked by hand.

## Licence

[MIT](LICENSE). Notices for the included libraries and fonts are in
[THIRD_PARTY_LICENSES.txt](packaging/windows/THIRD_PARTY_LICENSES.txt). EA SPORTS FC, club and player names belong to their owners.
