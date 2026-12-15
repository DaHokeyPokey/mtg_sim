# Sealed deck sim

`sealed_sim.py` reads your pool and your opponent's pool, has Claude build your 2–3 best decks and predict their 2–3 most likely decks, then plays every matchup in Forge on your computer.

## One-time setup

1. **Python 3.15+** (the latest stable release). The script uses only the standard library, so there's nothing to pip install.
2. **Forge.** Download the latest release from https://github.com/Card-Forge/forge/releases and unzip it. Use a recent build so the Star Trek cards are included. Forge needs **Java 17 or newer**. Find the file named like `forge-gui-desktop-<version>-jar-with-dependencies.jar` in the Forge folder; that's what `--forge` points to.
3. **Either** an API key from the Claude Console (set it as `ANTHROPIC_API_KEY`), **or** skip the Claude API and use `--manual` to paste a prompt into a Claude chat.

## Run it

Pool files can be the CSV export you already use, or a plain list like `2 Horta`.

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

## Output (in the `run` folder)

| File | What it is |
|---|---|
| `decks.md` | Every deck with its game plan and, for the opponent, how likely Claude thinks it is |
| `decks/*.dck` | The Forge deck files |
| `results.txt` / `results.csv` | Your win % in each matchup: the headline is the 50/50 blend of your win % on the play and on the draw, with a 95% range. Below it: on the play and on the draw, each with its range and game count, and all games together. If one side has no games, the headline is the all-games % instead, marked as such. Plus one number weighted by how likely each opponent deck is. `results.csv` adds the play, draw and blend columns after the existing ones |
| `logs/` | Forge's per-game lines for every batch (who played first, how long the game ran, who won), plus the end of Forge's output for a batch that's missing results |

## Useful options

| Option | Default | Meaning |
|---|---|---|
| `--mine` | | `build` and `all`, required: your pool (CSV export or text list) |
| `--opp` | | `build` and `all`, required: the opponent's pool (CSV export or text list) |
| `--manual` | off | `build` only (`all` rejects it): skip the Claude API (card text still comes from Scryfall) and write `prompt.md` to paste into a Claude chat; load the reply with `import` |
| `--reply` | | `import`, required: the file holding the JSON reply from the Claude chat |
| `--forge` | | `sim` and `all`, required: path to Forge's `forge-gui-desktop-...-jar-with-dependencies.jar` (or `forge.exe`) |
| `--games` | 1000 | Games per matchup |
| `--workers` | 2 | Forge processes at once. Each uses about 2 GB of memory; raise it if your PC has spare cores and RAM |
| `--batch` | 50 | Games per Forge launch. Seats alternate between batches, but Forge decides who plays first in each game, so the results count games on the play and on the draw separately |
| `--format` | constructed | Forge game type passed to `-f`; `sealed` also exists |
| `--game-timeout` | 300 | Forge's per-game time limit passed to `-c` |
| `--java-mem` | 2g | Java heap per Forge process |
| `--model` | claude-opus-5-5 | Use `claude-sonnet-5-5` for a cheaper build step |
| `--notes` | | Extra context for Claude, e.g. `--notes "they played mono-red last week"` |
| `--out` | run | Output folder. Use a new one per opponent |
| `--fresh` | off | Ignore earlier logs. Without it, re-running `sim` reuses a batch only if it finished every game with the same decks and settings; logs from older versions run again once |

## If something goes wrong

- **"Forge did not report a game result"**: the script runs one test game for each matchup first (again on every resume) and shows the Forge output available for the matchup that failed. The usual causes are a wrong path, Java older than 17, or a card your Forge version doesn't have yet (update Forge).
- **Many games with "no result"**: some games hit the time limit. Try `--game-timeout 600`.
- **"Claude API request timed out" or "was cut off"**: the script retries such a call only once, because that retry can be billed again on top of the first call.
- **Deck problems after `import`**: paste the listed problems back into the chat and ask Claude to fix the JSON.
- **Stopping a run**: press Ctrl+C and let it finish stopping; it tries to stop every Forge it started and names any it couldn't, so you can end that process yourself. On Windows, a `java` launcher that has already exited can leave its Java running without a warning. On Mac/Linux, closing the terminal window instead can leave Forge running until its batch ends.
