# Forge sim log samples

Real output from Forge 2.0.16 (banner: `Forge v.2.0.16-SNAPSHOT-11.11`), Java 21.0.12, Windows 11, recorded 2026-12-15 for the play-order spike (issue #9).

## Files

| File | What it is |
|---|---|
| `spike_green.dck`, `spike_red.dck` | Two simple 40-card test decks, in the same layout `write_decks` writes. |
| `spike_lands.dck` | 40 Plains: the basic-lands-only goldfish deck. |
| `sim_green_vs_red.txt` | `-d spike_green.dck spike_red.dck`, 5 games. Seat 1 wins every game. |
| `sim_red_vs_green.txt` | `-d spike_red.dck spike_green.dck`, 5 games. Seat 2 wins every game. |
| `sim_green_vs_green.txt` | `-d spike_green.dck spike_green.dck`, 5 games. Mixed winners; four games end by decking (full final turn of game 2 kept). |
| `sim_green_vs_lands.txt` | Goldfish in seat 2, 5 games (full final turn of game 1 kept). |
| `sim_lands_vs_red.txt` | Goldfish in seat 1, 5 games. Game 1: seat 2 plays first, and the Mulligan lines start with the other player. |
| `sim_stopped_game.txt` | Not recorded: a trimmed log built from the lines issue #63 quotes, plus first-player lines. Game 1 is one Forge stopped at the time limit: both players "won because all opponents have lost", and its `Game Result:` line names seat 1. Game 2 is a normal game that seat 2 wins. |

## Command

Run with the jar's folder as the working directory; this is the command `run_batch` runs (without `-q` since #11):

```
java -Xmx2g -jar <forge jar> sim -D <deck folder> -d <deck1.dck> <deck2.dck> -n 5 -f constructed -c 300
```

## How the samples were trimmed

Only stdout is kept. Lines are in their original order and unedited. The samples keep the start-up banner, `Simulation mode`, the match header, and every `Mulligan:`, `Game Outcome:`, `Match Result:` and `Game Result:` line. They also keep the first two and last two `Turn:` lines of each game, plus the blank lines after results. Phase, mana, combat, damage, life and stack lines were dropped, except in the full final turns kept for `sim_green_vs_green.txt` game 2 and `sim_green_vs_lands.txt` game 1. Line endings are LF, and the `Match Result:` lines keep Forge's trailing space. stderr held only card-database warnings (`... was not assigned to any set`, `Upcoming set ...`).

## Findings

- **Who plays first:** seat 1 started game 1 in three launches (all three normal matchups) and seat 2 in two (both goldfish launches). The logs don't show how the opener is chosen. Random is the likely reading, but five launches can't prove it. In all 20 later games, the loser of the previous game started. Deck order in `-d` doesn't decide play or draw after game 1.
- **First-player line:** `Turn: Turn 1 (Ai(N)-<deck name>)`. This is the only signal. No coin-flip or play/draw line is logged, and the order of the `Mulligan:` lines isn't reliable.
- **Turn lines:** `Turn:` lines count both players' turns. `Game Outcome: Turn N` is the round, i.e. the last `Turn:` number divided by 2, rounded up.
- **Result lines:** `Game Result: Game N ended in <ms> ms. Ai(N)-<deck name> has won!`, plus `Game Outcome: ... has lost because life total reached 0` or `... has lost trying to draw cards from empty library`. Each game's log is printed in one burst when the game ends. No draws were seen.
- **Goldfish:** the all-Plains deck loads and plays. Forge's AI mulligans it to 5 cards every game, and it loses to damage on the attacker's turn 5 or 6. Because it always loses, it plays first from game 2 on, so the real deck is on the draw in every game except possibly game 1.
- **Start-up time:** about 14.3-15.4 s from launch to the `Simulation mode` line, and game 1 starts right after. Of the 21 games that ended at zero life, 19 took about 0.7-3.3 s and the other two took 6.4 and 12.6 s. The four decking games took 15.9-32.8 s. Game 1 was the slowest game in three of the five launches.
- **Memory:** the JVM's peak working set was 670-915 MB with `-Xmx2g`. The full log is about 20-55 KB per game.
