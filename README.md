# Sealed deck sim

`sealed_sim.py` reads your pool and your opponent's pool, has Claude build your 2–3 best decks and predict their 2–3 most likely decks, then plays every matchup in Forge on your computer.

## One-time setup

1. **Python 3.15+** (the latest stable release). The script uses only the standard library, so there's nothing to pip install.
2. **Forge.** Download the latest release from https://github.com/Card-Forge/forge/releases and unzip it. Use a recent build so the Star Trek cards are included. Forge needs **Java 17 or newer**. Find the file named like `forge-gui-desktop-<version>-jar-with-dependencies.jar` in the Forge folder; that's what `--forge` points to.
3. **Either** an API key from the Claude Console (set it as `ANTHROPIC_API_KEY`), **or** skip the Claude API and use `--manual` to paste a prompt into a Claude chat.

## Run it

Pool files can be the CSV export you already use, or a plain list like `2 Horta`. A foil or etched mark at the end of a list line (`2 Tribble *F*`, `*E*`) isn't part of the name. A CSV must use commas: one with semicolons, as some versions of Excel save it, isn't recognized.

**With an API key** (one command does everything):

```
# Windows (PowerShell)
$env:ANTHROPIC_API_KEY = "sk-ant-..."
python sealed_sim.py all --mine my_pool.csv --opp opp_pool.csv --forge "C:\Forge\forge-gui-desktop-2.0.xx-jar-with-dependencies.jar" --games 1000

# Mac / Linux
export ANTHROPIC_API_KEY="sk-ant-..."
python3 sealed_sim.py all --mine my_pool.csv --opp opp_pool.csv --forge ~/Forge/forge-gui-desktop-2.0.xx-jar-with-dependencies.jar --games 1000
```

**Step by step** (lets you read and edit the decks before simulating):

```
python sealed_sim.py build --mine my_pool.csv --opp opp_pool.csv
#   -> review run/decks.md; edit any run/decks/*.dck by hand if you like
python sealed_sim.py sim --forge <path to Forge jar> --games 1000
```

**Without an API key**:

```
python sealed_sim.py build --mine my_pool.csv --opp opp_pool.csv --manual
#   -> paste run/prompt.md into a Claude chat, save its JSON reply as reply.json
python sealed_sim.py import --reply reply.json
python sealed_sim.py sim --forge <path to Forge jar> --games 1000
```

**Goldfish** (how fast each of your decks wins on its own, after build or import):

```
python sealed_sim.py goldfish --forge <path to Forge jar> --games 200
```

It writes `decks/goldfish.dck` (40 Plains that do nothing) and plays each of your decks in `plan.json` against it in Forge. `goldfish.txt` and `goldfish.csv` show, on the play and on the draw, the median Forge round in which your deck won, the middle half of its winning rounds (the quartiles) and how many wins came in each round. The round is Forge's game turn (`Game Outcome: Turn N`): usually your deck's Nth turn, but on the draw your deck can win in round N after only N-1 turns of its own, if the goldfish loses during its own turn (e.g. by running out of cards). Games your deck didn't win (a loss, e.g. running out of cards, or a draw) are counted on the same line; games with no result or no logged first player are counted on neither side. A deck that wins consistently is usually on the draw after game 1, because Forge has the previous game's loser play first. `--batch 1` starts a new match for each game, which reduces that skew but doesn't force an even split, and each game then waits about 15 s for Forge to start. `sim` and its results are unchanged.

## Desktop app

A window for the same tool. It has Claude build the decks from both pools, shows them with Claude's analysis and tests them in Forge. The commands above need no Python packages: only the desktop app uses uv and PySide6. On Windows and Ubuntu you can install it from a release instead (see [Install on Windows](#install-on-windows) and [Install on Ubuntu](#install-on-ubuntu)).

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
2. In this folder, run `uv sync`. It downloads PySide6 (and Python 3.15 if you don't have it) and puts PySide6 in `.venv`.
3. Start the app:

```
uv run python -m desktop
```

**File > Settings** has a tab for each part, listed below. **OK** saves all of them, and **Cancel** discards the changes not yet saved with **OK**; **Save key** and **Remove key** act at once. They're kept for your user account, outside the repo (on Windows, in the registry under `HKEY_CURRENT_USER\Software\mtg_sim`; on Linux, in `~/.config/mtg_sim/mtg_sim.conf`). A setting that is missing or can't be read is the default. Your Claude API key goes on the **Claude** tab: paste it, then choose **Save key** (or **OK**). The field shows dots, and a saved key is never shown again: Settings only says that one is saved. **Remove key** deletes it. On Windows the app keeps it in Credential Manager, for your user account on this PC, never in these settings or a file. On other systems it can't save it yet, so it uses the key only until you close the app. If `ANTHROPIC_API_KEY` is set when the app starts, the app uses that key instead, and Settings says so. Only the app's requests to Claude get the key: Forge and the update installer never get the one from Settings.

- **General**: the Forge jar and the matchup folder (the parent folder that will hold one folder per matchup; pick one outside this repo).
- **Claude**: the Claude model and your API key.
- **Tests**: what every new test starts with. These are the command line's defaults and checks: games for a full sim (1000) and for the goldfish (200), Forge at once (2, like `--workers`), games per Forge launch (50, like `--batch`), the time limit per game in seconds (300, like `--game-timeout`; 0 means none), Java memory per Forge (2g, like `--java-mem`: the most memory each Forge jar may use, Java's heap limit `-Xmx`; `forge.exe` doesn't get it) and the Forge game type (constructed or sealed, like `--format`). Each number is checked as the command line checks it, the games can be up to 100,000 and Forge at once up to 64, as on the Test tab, and Java memory is a number with k, m or g after it. A bad value is refused with a message, and nothing is saved. A matchup's **Test** tab can still change the games and Forge at once for one test.
- **Updates**: **Get nightly builds** (see [Update the app](#update-the-app)).

**File > Exit** (Ctrl+Q on Ubuntu) closes the app, and asks first while a build or a test runs.

**New matchup** asks for a name, both pool files and optional notes for Claude. **Build decks** then makes the same Claude requests as the `build` command, billed to your API key. If Claude's decks break the pool rules, or it answers in text without decks, the build asks again by itself, up to 3 requests in all, not counting network retries (see [If something goes wrong](#if-something-goes-wrong)). If any card has no text from Scryfall, the build stops before Claude is asked, so nothing is billed, and names those cards. When no card of a pool has text, it names the first few and says the file's format may not be recognized (see [If something goes wrong](#if-something-goes-wrong)). You can go back to the list during a build: it goes on, the matchup's page shows how far it is when you open it again, and the list shows the new status when it ends. If it fails, the matchup's page says why. Only one build runs at a time. Keep the app open until it's done: closing it during a build loses the decks, and the request may still be billed. If a build fails, the matchup stays in the list, and you can build it again with the same or other pools, as long as it has no `plan.json` and nothing in its `decks` folder. The app never replaces decks that are there, not even ones the command line made; for new ones, make a new matchup. If other decks turn up in the matchup during a build, they stay, and the new ones are kept in a folder in it that the message names. Move that folder into the matchup folder to make it a matchup of its own.

The **Test** tab of a matchup with decks plays one of your decks against one of theirs (full sim) or against the goldfish, one test at a time, with the number of games and Forges at once that you choose. Both start from the **Tests** settings, which also set the other options of each test. The draw sim there needs no Forge: it shuffles a deck 10,000 times each on the play and on the draw and shows how often you can cast its spells on curve. It isn't saved.

- **Cancel** stops Forge and keeps every finished batch. **Resume** then plays only the missing games, also after you restart the app. If the app says that it can't keep the number of games, enter it again after a restart, and for the goldfish set **New match for every game** as it was too.
- **Start over** deletes the logs of that test's own batches and plays all its games again. Its old result stays until the new one is finished.
- Closing the app during a test asks first. It then stops Forge, keeps the finished batches and closes.
- A finished test updates the matchup's results files. Results of your other decks stay in them, unless those decks have changed since.

**Chat about the decks** is at the right of the decks, or below them in a narrow window. Ask why a card is in or out, how a deck wins, how to play it, or what to bring in after game 1. Enter sends the question, and Shift+Enter starts a new line. Claude answers questions only: the chat never changes the decks. Each question, and each **Try again**, is a request to the Claude model in the settings, billed to your API key. It sends the whole conversation, both pools, Claude's analysis, and every deck with its cards and sideboard notes as they are in the files at that moment. If a request times out, or its reply stops partway, the app sends it once more, and you may be billed twice (see [If something goes wrong](#if-something-goes-wrong)). Other connection errors and a busy API are tried up to 5 times in all. A reply can be up to 16,000 tokens, Claude's thinking included. A longer one is cut off at that limit and not sent again: it keeps its text and says so. You can leave the matchup while Claude replies. If you close the app, that reply is lost and may still be billed. The conversation is kept in `chat.json` in the matchup's folder. In everything the chat sends to Claude, shows or saves, the app puts `[removed]` in place of the API key that `ANTHROPIC_API_KEY` holds now, and of the one from Settings. It doesn't recognize an older key, so never paste an older key that still works into the chat. If one of those keys is already in `chat.json`, it's hidden on the page and not sent, and it leaves the file with the next question that is saved. To start a new conversation, move or rename `chat.json` while the matchup is closed. If something else moves or changes that file while you chat, for example a second window of the app, the app doesn't overwrite it. The page then shows the chat that's in the file now and, below it, the question or reply that couldn't be saved. Copy that if you want to keep it: it's gone when you close the app.

A matchup is a folder in the matchup folder, named after it, with the same files as `--out`. So you can edit its `decks/*.dck` by hand, and test it with `sim` and `goldfish` too: the app and the commands go on with each other's finished batches and show each other's results. If a deck's file is newer than the results, for example because you edited it, its old win rate is hidden until the next test:

```
python sealed_sim.py sim --out "<matchup folder>/Week 6" --forge <path to Forge jar> --games 1000
```

The app's two fonts, Cinzel and Cormorant Garamond, are included under the SIL Open Font License (`desktop/fonts`). The app's icon (`desktop/mtg-sim.png`) is the PSL icon, all rights reserved, with its notice in `desktop/mtg-sim-LICENSE.txt`.

### Install on Windows

Each release on GitHub has a Windows installer, `mtg-sim-X.Y.Z-setup.exe`, under **Assets**. It installs the desktop app for your user account only, in `%LOCALAPPDATA%\Programs\Sealed deck sim`, without asking for admin rights, and adds **Sealed deck sim** to the Start menu. Setup also offers a desktop shortcut, ticked by default. It needs no Python or uv, but Forge and **Java 17 or newer** are still needed: set them up as in [One-time setup](#one-time-setup). Enter your API key in **File > Settings**. The app keeps it in Credential Manager, for your user account on this PC, and gives it only to its requests to Claude. A key in `ANTHROPIC_API_KEY` still works, and wins over the one in Settings. Started from the Start menu, it sees only your user account's environment, not a variable set in a terminal. To use that variable, start it from a PowerShell terminal where `ANTHROPIC_API_KEY` is set, as in [Run it](#run-it): `& "$env:LOCALAPPDATA\Programs\Sealed deck sim\mtg_sim.exe"`. The variable stays available to later commands in that terminal until you clear it or close the terminal. A secret manager can set the key for this launch without setting it in your terminal. Programs the app starts, including Forge, can inherit it.

The installer isn't signed, so the first time you run it, Windows SmartScreen may say "Windows protected your PC". Click **More info**, then **Run anyway**.

- **Upgrade**: run a newer release's installer, or have the app download it (see [Update the app](#update-the-app)). It offers to close the app if it's open, replaces it where it is and keeps your settings and matchups. An older release's installer doesn't replace a newer version: it says so and stops. If Windows has the app registered but its version can't be read, every installer says so and stops: uninstall the app first, then install again.
- **Uninstall**: in **Settings > Apps > Installed apps**. It removes only what the installer put there: your settings, matchup folders, `run/` folders and Forge stay.

### Install on Ubuntu

Each release on GitHub also has an Ubuntu package, `mtg-sim_X.Y.Z_amd64.deb`, under **Assets**, for 64-bit PCs (amd64). It's built on Ubuntu 26.04, which GitHub's `ubuntu-latest` is today, so it's for Ubuntu 26.04 and newer. In the folder you downloaded it to, run:

```
sudo apt install ./mtg-sim_X.Y.Z_amd64.deb
```

apt also installs the system libraries the app needs. The app goes in `/opt/mtg-sim`: start it from the app menu (**Sealed deck sim**) or with `mtg-sim`. It needs no Python or uv, but Forge and **Java 17 or newer** are still needed: set them up as in [One-time setup](#one-time-setup). Enter your API key in **File > Settings**. The app can't save it on Ubuntu yet, so it uses it only until you close the app. A key in `ANTHROPIC_API_KEY` still works, and wins over the one in Settings. Started from the app menu, it sees only your desktop session's environment, not a variable set in a terminal. To use that variable, start it from a terminal where `ANTHROPIC_API_KEY` is set, as in [Run it](#run-it): `mtg-sim`. The variable stays available to later commands in that terminal until you clear it or close the terminal. A secret manager can set the key for this launch without setting it in your terminal. Programs the app starts, including Forge, can inherit it.

- **Upgrade**: install a newer release's `.deb` the same way, or have the app download it (see [Update the app](#update-the-app)). It replaces the app where it is and keeps your settings and matchups.
- **Uninstall**: `sudo apt remove mtg-sim`. It removes only what the package put there: your settings, matchup folders, `run/` folders and Forge stay.

### Update the app

**Help > Check for updates** asks GitHub for the latest release, only when you click it: the app never checks by itself. The request has no token and nothing about you, and never the API key. The app then says that it's up to date, or names the newer version with a link to its release notes, or says why the check failed: no network, an error from GitHub (404 when the repository is private or gone), or an answer it doesn't expect, such as a latest release not named `vX.Y.Z` or `vX.Y.Z.N`.

With **Get nightly builds** ticked in **File > Settings** (it's off by default), the check asks GitHub for its recent releases instead, and takes the newest version among them, nightly pre-releases included (see [Releases](#releases)). A nightly build is made from each change merged into `nightly`, before the next release, and it can have bugs. Its files have its four numbers in their names, such as `mtg-sim-X.Y.Z.N-setup.exe`. Unticking it doesn't downgrade the app: the check then sees only releases, and a nightly you installed stays until a release with a higher X.Y.Z. A nightly built after the version is bumped for a release, such as `0.1.1.8`, is newer than that release, `0.1.1`, so it waits for `0.1.2`.

For a newer version, **Download** gets its file for your system into a new temporary folder: `mtg-sim-X.Y.Z-setup.exe` on Windows, `mtg-sim_X.Y.Z_amd64.deb` on Ubuntu. The app checks the file against the release's `SHA256SUMS`. If that file is missing or malformed, has no line for the download, or the download doesn't match, the download is deleted and nothing runs. This catches a broken download, not a release that was changed on GitHub: it's the same trust as downloading the file yourself.

- **Windows**: the app asks, then starts the installer and closes. While Claude builds decks or a test runs, it doesn't start the installer: it says so, and you choose **Install and close** again when that's done. It starts the installer without `ANTHROPIC_API_KEY`. The installer upgrades it as in [Install on Windows](#install-on-windows).
- **Ubuntu**: the app shows the `sudo apt install` command for the downloaded file, with a button that copies it. Run it in a terminal, then start the app again. The app never asks for admin rights and starts nothing itself.

By hand: download the newer release's installer or `.deb` from GitHub, under **Assets**, and run it as in [Install on Windows](#install-on-windows) or [Install on Ubuntu](#install-on-ubuntu). Either way your settings, matchups and `run/` folders stay.

### Build the app folder

PyInstaller makes a folder that runs the desktop app without Python, for the system it's built on (Windows or Ubuntu). In this folder, run:

```
uv run --group build pyinstaller --noconfirm packaging/mtg_sim.spec
```

PyInstaller is only for building: it's in the `build` group of `uv.lock`, so plain `uv sync` leaves it out. The app is then in `dist/mtg_sim`: start `dist/mtg_sim/mtg_sim` (`mtg_sim.exe` on Windows). The folder holds the app, PySide6, the fonts with their licenses, the app's icon (`desktop/mtg-sim.png`) and `pyproject.toml` for the app's version. It has no API key, settings, pools or results, and no Java or Forge: set those up as above. Its version is the one in `pyproject.toml`; on Windows it's in the `.exe`'s properties. On Windows the build also draws `dist/mtg_sim.ico` from the icon, for the `.exe` and the installer. `build/` holds PyInstaller's work files. Git ignores both folders.

To check that the built app starts and ends, without a window, run `QT_QPA_PLATFORM=offscreen dist/mtg_sim/mtg_sim --self-test` (in PowerShell, set `$env:QT_QPA_PLATFORM = "offscreen"` first). It opens the main window on throwaway settings, closes it after a second and ends with code 0, or with 1 if the fonts didn't load, if the icon couldn't be drawn, or if the app's version couldn't be read from that `pyproject.toml` or isn't X.Y.Z, or a nightly build's X.Y.Z.N.

On Windows, [Inno Setup 6.3 or later](https://jrsoftware.org/isinfo.php) (the script uses `x64compatible`) then makes the installer from that folder with `packaging/mtg_sim.iss`. Pass it the version in `pyproject.toml`: `iscc /DAppVersion=X.Y.Z packaging\mtg_sim.iss` (`ISCC.exe` is in Inno Setup's folder). It writes `dist\mtg-sim-X.Y.Z-setup.exe`.

On Ubuntu, the **Build the .deb** step of `.github/workflows/build.yml` makes `dist/mtg-sim_X.Y.Z_amd64.deb` from that folder with `dpkg-deb`, which comes with Ubuntu. It puts the folder in `/opt/mtg-sim`, the `mtg-sim` command in `/usr/bin` and the menu entry, `packaging/deb/mtg-sim.desktop`, in `/usr/share/applications` and the icon in `/usr/share/icons/hicolor/256x256/apps`, and fills in the version in `packaging/deb/control`.

## Output (in the `run` folder)

| File | What it is |
|---|---|
| `decks.md` | Every deck with its game plan and, for the opponent, how likely Claude thinks it is |
| `decks/*.dck` | The Forge deck files |
| `plan.json` | What the other commands and the desktop app read: Claude's analysis and, for each deck, its file, colors, likelihood, game plan and sideboard notes |
| `matchup.json` | Desktop app only: where the two pool files are, your notes for Claude, and the number of games each test was last run for. The pool files themselves aren't copied |
| `chat.json` | Desktop app only: your chat with Claude about the decks. The empty `chat.lock` next to it keeps two windows of the app from saving the chat at the same time |
| `results.txt` / `results.csv` | Your win % in each matchup: the headline is the 50/50 blend of your win % on the play and on the draw, with a 95% range. Below it: on the play and on the draw, each with its range and game count, and all games together. If one side has no games, the headline is the all-games % instead, marked as such; that fallback needs at least one decided game, and a matchup with none shows n/a. Plus one number weighted by how likely each opponent deck is; it's n/a while any opponent deck with a likelihood above 0 has no decided games. `results.csv` adds the play, draw and blend columns after the existing ones |
| `decks/goldfish.dck` | `goldfish` only: 40 Plains, the do-nothing deck your decks play against |
| `goldfish.txt` / `goldfish.csv` | `goldfish` only: for each of your decks, on the play and on the draw: games, wins, games not won, the median winning Forge round, the middle half (quartiles) and wins per round. `goldfish.csv` has one row per deck and side, with the columns `my_deck`, `side`, `games`, `wins`, `not_won`, `median_turns`, `q1_turns`, `q3_turns` and `turn_counts` (wins per round, like `5:12 6:30 7:8`); those last four are empty when no win has a logged round. `turn_counts` can add up to fewer than `wins`: a win with no logged round counts as a win, and `goldfish.txt` notes it on its line |
| `logs/` | Forge's per-game lines for every batch (who played first, how long the game ran, who won), plus the end of Forge's output for a batch that's missing results. `goldfish` names its logs `goldfish_*`, so they never mix with `sim`'s |

## Useful options

| Option | Default | Meaning |
|---|---|---|
| `--mine` | | `build` and `all`, required: your pool (CSV export or text list) |
| `--opp` | | `build` and `all`, required: the opponent's pool (CSV export or text list) |
| `--manual` | off | `build` only (`all` rejects it): skip the Claude API (card text still comes from Scryfall) and write `prompt.md` to paste into a Claude chat; load the reply with `import` |
| `--reply` | | `import`, required: the file holding the JSON reply from the Claude chat |
| `--forge` | | `sim`, `all` and `goldfish`, required: path to Forge's `forge-gui-desktop-...-jar-with-dependencies.jar` (or `forge.exe`) |
| `--games` | 1000 | `sim`, `all` and `goldfish`: games per matchup (for `goldfish`, per deck) |
| `--workers` | 2 | `sim`, `all` and `goldfish`: Forge processes at once; raise it if your PC has spare cores and RAM. Each Forge jar may use up to `--java-mem` of memory, 2 GB by default (Java's heap limit, `-Xmx`); `forge.exe` doesn't get it |
| `--batch` | 50 | `sim`, `all` and `goldfish`: games per Forge launch. Seats alternate between batches, but Forge decides who plays first in each game, so the results count games on the play and on the draw separately. For `goldfish`, `--batch 1` reduces the skew toward your deck being on the draw, but doesn't force an even split (see above) |
| `--format` | constructed | `sim`, `all` and `goldfish`: Forge game type passed to `-f`; `sealed` also exists |
| `--game-timeout` | 300 | `sim`, `all` and `goldfish`: Forge's per-game time limit in seconds, passed to `-c`; 0 or more, and 0 leaves out `-c` |
| `--java-mem` | 2g | `sim`, `all` and `goldfish`: the most memory each Forge jar may use, Java's heap limit (`-Xmx`); `forge.exe` doesn't get it |
| `--model` | claude-opus-5-5 | `build` and `all`: use `claude-sonnet-5-5` for a cheaper build step |
| `--notes` | | `build` and `all`: extra context for Claude, e.g. `--notes "they played mono-red last week"` |
| `--out` | run | Every command: output folder. Use a new one per opponent |
| `--fresh` | off | `sim`, `all` and `goldfish`: ignore earlier logs. Without it, re-running `sim` (or `goldfish`) reuses a batch only if it finished every game with the same decks and settings and its log names no card Forge doesn't know. That check can't tell that Forge was replaced at the same path: after doing so, run with `--fresh` (desktop: **Start over**) to recompute the results |

## Continuous integration

GitHub runs `.github/workflows/ci.yml` on every pull request and on every push to `nightly` and `main`, with Python 3.15:

- **Engine**, on Ubuntu and Windows: with nothing installed, it runs the tests (the desktop tests skip), compiles `sealed_sim.py` and `drawsim.py`, and shows `--help` for the script and each command.
- **Desktop**, on Ubuntu and Windows: `uv sync --locked` installs PySide6 from `uv.lock`, then the tests run again with the desktop tests, offscreen.

`.github/workflows/build.yml` builds the app folder (see [Build the app folder](#build-the-app-folder)) on Ubuntu and Windows, for pull requests that change `packaging/`, `desktop/`, `pyproject.toml`, `uv.lock` or the workflow, when started by hand from the Actions tab, and for each release (`release.yml` runs it). It checks that the fonts and their licenses are in the folder, then runs the built app's `--self-test` offscreen. On Windows it then builds the installer and a `0.0.0` one. It installs the `0.0.0` one and upgrades it to this version, checking the registered version each time, then checks the Start menu entry and runs the installed app's `--self-test`. It installs it again over itself and runs it again, checks that the `0.0.0` setup refuses to replace it, and that both setups refuse when the registered version is deleted or can't be read. Then it uninstalls the app and checks that the app's `mtg_sim.exe` is gone and that a setting it planted before the first install still has its value. Last, it installs the `0.0.0` setup again, opens the app with a window and upgrades it while it's open, then checks that the app it opened has closed, that the app's `mtg_sim.exe` was replaced, that the new version is registered and that the upgraded app's `--self-test` passes. On Ubuntu it builds the .deb and a `0.0.0` one instead. It installs the `0.0.0` one with apt and upgrades it to this version, checking the installed version each time, then checks the `mtg-sim` command, the menu entry and the icon and runs `mtg-sim --self-test`. Last, it removes the package and checks that `/opt/mtg-sim`, the `mtg-sim` command, the menu entry and the icon are gone and that a setting it planted before the first install still has its value. It keeps the installer as the run's `installer` artifact and the .deb as `deb`. It isn't one of the checks `main` requires.

`.github/workflows/release.yml` runs on every push to `nightly` and to `main`, so on every merge (see [Releases](#releases)). On `nightly` the version is the one in `pyproject.toml` with the run number added, `X.Y.Z.N`. On `main` it's `X.Y.Z`. Either way the workflow first fails if that version is already released. It then runs `build.yml` with that version, which `build.yml` writes into `pyproject.toml` for that run only. Its release job makes the tag at the merge commit, with a call that fails if the tag is there, then publishes the pre-release or the release on it as a draft with the installer, the .deb and `SHA256SUMS`, and makes it public, never as the latest, only once every file is uploaded and the tag is still at that commit. On `main` the job's next step makes the highest release by version the latest, and looks again after each change, so a run that ends after a newer one's, or a re-run, never leaves an older release the latest. On `nightly` the job's last step deletes the nightlies older than the newest 10 published ones by their IDs, each after its tag: a nightly only if it's still the pre-release it listed, and its tag only while it's at the commit the nightly was built from, as its release records it. A re-run finds a nightly whose tag was deleted before its own delete failed, and deletes it. It skips what's already deleted, never deletes a tag without its nightly, leaves alone a nightly's draft that still has its tag or gets it back, and stops at anything else. Every push gets a run of its own, and runs don't wait for each other. The release job is the only one that can write to the repository: the others only read.

If the release job fails, re-run its failed jobs. With the tag at the merge commit, the re-run goes on from there: it deletes the draft an earlier try left and publishes a new one, or, if the release is published already, goes on to the next step. With the tag at another commit it fails, and a release is never public with a file missing. **Re-run all jobs** stops at the first check instead, which finds the tag.

No workflow needs secrets: the tests and the self-test never call Claude, Scryfall or Forge, and `release.yml` publishes with the run's own token. Each week Dependabot (`.github/dependabot.yml`) checks the workflows' actions and opens a pull request to `nightly` for any that has a new version.

## If something goes wrong

- **"Forge did not report a game result"**: the script runs one test game for each matchup first (again on every resume) and shows the Forge output available for the matchup that failed. The usual causes are a wrong path or Java older than 17.
- **"Java wasn't found"**: Forge needs Java 17 or newer, installed and on the PATH. Batches that finished before are kept.
- **"Forge doesn't know these cards"**: Forge would play a card it doesn't know as a card that does nothing, so when a test game reports one, the run stops before the first batch and names every such card. Check their spelling in the pool file and the deck, or update Forge to a build that has them. A batch whose log names such a card plays again on the next run, but after replacing Forge at the same path, run with `--fresh` (desktop: **Start over**) to recompute every result: logs from before this check may not have kept that line.
- **Many draws**: Forge stops a game that reaches the time limit, and it counts as a draw, which the win rates leave out (in `goldfish`, a game not won). Try `--game-timeout 600`.
- **"No card text found for" a card**: Scryfall didn't find it. Check its spelling, and its set code and collector number if the line has them. A line's set code and collector number only find the card. If they find another card, the line still gets its text when its name is found by another line, or was found before under the same spelling; otherwise it's reported, and the other card's text is never used. Two lines with the same spelling are looked up once, by the first line, and both get what it finds. Names match without accents or capitals. `Fire/Ice` matches `Fire // Ice` only once Scryfall has found the card, for example by its set code and collector number; on a line without them, write `Fire // Ice`. `build` warns and still asks Claude, who then sees the card without its text. The desktop app stops before asking Claude. When no card of a pool has text, the message names the first few and says the file's format may not be recognized, for example a CSV with semicolons. If the format is fine, check those names: a pool of basic lands and one misspelled card gets this message too.
- **"Scryfall error"**: after a 429 (too many requests) the script waits 31 s, and after a 500, 502, 503 or 504 or a dropped connection 5 s, then sends the request once more. Other errors, such as 400, stop at once.
- **"Claude API request timed out" or "was cut off"**: the request timed out, or its reply stopped partway. The script retries such a call only once, and a timeout and a cut-off reply share that one retry, because it can be billed again on top of the first call. Other connection errors, such as a reset, and a busy API (429, 500, 502, 503 or 529) are tried up to 5 times in all, after waiting 10, 20, 30, then 40 s.
- **"Claude's reply was cut off at the length limit"** or **"Claude refused"**: Claude used up the reply's tokens, thinking included, or declined. Neither is sent again, so nothing more is billed. A build stops; build again.
- **Deck problems after `import`** (**"The decks in ... have the problems above"**): paste the listed problems back into the chat and ask Claude to fix the JSON. Besides the pool rules, every deck needs a name, every count must be a whole number of at least 1 (basic lands too), a likelihood must be a number (0 to 1), not text such as "60%", and the analysis and each deck's name, colors, plan and sideboard notes must be text that can be saved (not a lone escape such as `\ud800`). Nothing is written until every deck passes.
- **"The JSON in ... is broken or cut off"**, **"No JSON object found in"** or **"Can't open"** the reply after `import`: the reply file is cut off, has a typo such as an extra comma, or isn't there. Nothing is written. Ask Claude for the whole JSON again, save it in that file and import again.
- **"plan.json is damaged"**: `sim` and `goldfish` can't read it, or it has no decks to play (`goldfish` needs only yours). Nothing is written, so earlier results stay. Run `build` (or `import`) again to write it anew.
- **"card_cache.json was damaged"**: `build` looks the cards up on Scryfall again and saves a whole `card_cache.json`. If the damaged file is a link, `build` stops instead, so the file it links to isn't overwritten. It also stops, without opening it, when `card_cache.json` is a folder or another special file. Remove or replace it, then build again.
- **Stopping a run**: press Ctrl+C and let it finish stopping; it tries to stop every Forge it started and names any it couldn't, so you can end that process yourself. On Windows, a `java` launcher that has already exited can leave its Java running without a warning. On Mac/Linux, closing the terminal window instead can leave Forge running until its batch ends.

## Contributing

### Branches

- `nightly` is the default branch. Start each change on a `feature/<n>-<slug>` branch made from `nightly` (`<n>` is the issue number, e.g. `feature/74-nightly-branch`) and open its pull request against `nightly`. Pull requests are merged with a merge commit.
- `main` holds releases. A release pull request merges `nightly` into `main`, only with the owner's OK.
- An urgent fix goes on a `hotfix/<n>-<slug>` branch made from `main` and is merged into `main`. Then `main` is merged into `nightly`.
- A ruleset protects `main`: changes reach it only through a pull request merged with a merge commit, after the checks Engine (ubuntu-latest), Engine (windows-latest), Desktop (ubuntu-latest) and Desktop (windows-latest) pass, and it can't be force-pushed or deleted. The rest (feature branches into `nightly`, hotfix branches) is a convention.

### Releases

Versions follow semver, still at 0.x, and live in `pyproject.toml` (`[project].version`). A release is the source, the Windows installer and the Ubuntu package, and there is no fixed schedule. `.github/workflows/release.yml` publishes one on every merge, with generated notes, the installer, the .deb and `SHA256SUMS`, after building and checking them with `build.yml` (see [Continuous integration](#continuous-integration)):

- **Nightly builds**: each merge into `nightly` publishes the pre-release `vX.Y.Z.N`, the version in `pyproject.toml` with the workflow's run number added, for example `v0.1.0.7`. It's never marked as the latest release, so only the app's **Get nightly builds** offers it (see [Update the app](#update-the-app)). The workflow writes that version into `pyproject.toml` for its own build and never commits it. Versions order as `0.1.0` < `0.1.0.7` < `0.1.1` < `0.1.1.8` in the app, in Windows setup and in apt alike. So a nightly built after the version is bumped, such as `0.1.1.8`, is newer than the release it comes before, `0.1.1`, and unticking **Get nightly builds** doesn't downgrade the app: it waits for a release with a higher X.Y.Z. Only the newest 10 nightlies are kept: older ones are deleted with their tags. Releases are never deleted.
- **Releases**: each merge into `main` publishes `vX.Y.Z` from `pyproject.toml`, with its tag at the merge commit. The highest release by version is the latest, the one **Help > Check for updates** offers, even when an older one is published after it. If that version is already released, the workflow fails with "vX.Y.Z is already released; bump the version in pyproject.toml" and publishes nothing.

Every merge gets its own release, even when several land close together: their runs don't wait for each other, so nightlies may be published out of order, but they still order by version.

1. On a branch made from `nightly`, bump the version in `pyproject.toml`, then run `uv lock` so `uv.lock` follows it. Merge it into `nightly` as usual.
2. Open the release pull request, `nightly` into `main`, and merge it only with the owner's OK. The merge makes the release.
3. Check the release on GitHub. Check that `mtg-sim-X.Y.Z-setup.exe` is attached: download it, install it over the previous release (not over a nightly of this version, which is newer) and start the app. Do the same on Ubuntu with `mtg-sim_X.Y.Z_amd64.deb`: `sudo apt install ./mtg-sim_X.Y.Z_amd64.deb` over the previous version, then start the app from the app menu. Check that `SHA256SUMS` is attached with a line for each of the two files, and that **Help > Check for updates** in the installed app says it's up to date.
4. Bring `nightly` up to date with `main`: merge `main` into `nightly`.
