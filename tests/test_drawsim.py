"""Tests for drawsim.py: seeded draw checks on small inline decks (no network, no Forge)."""
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import drawsim  # noqa: E402


def entry(name, cost, mv, type_line, colors):
    """A card as fetch_card_data caches it (slim_card's fields)."""
    return {"name": name, "cost": cost, "mv": mv, "type": type_line, "pt": "", "rarity": "common",
            "colors": colors, "text": ""}


# The cache's by_name dict: lowercased name -> card. No basic lands in it on purpose.
CACHE = {c["name"].lower(): c for c in [
    entry("Grizzly Bears", "{1}{G}", 2.0, "Creature — Bear", "G"),
    entry("Counterspell", "{U}{U}", 2.0, "Instant", "U"),
    entry("Ornithopter", "{0}", 0.0, "Artifact Creature — Thopter", "C"),
    entry("Kitchen Finks", "{1}{G/W}{G/W}", 3.0, "Creature — Ouphe", "GW"),
    entry("Lightning Helix", "{R}{W}", 2.0, "Instant", "RW"),
    entry("Mutagenic Growth", "{G/P}", 1.0, "Instant", "G"),
    entry("Fireball", "{X}{R}", 1.0, "Sorcery", "R"),
    entry("Spectral Procession", "{2/W}{2/W}{2/W}", 6.0, "Sorcery", "W"),
    entry("Thought-Knot Seer", "{3}{C}", 4.0, "Creature — Eldrazi", "C"),
    entry("Fire // Ice", "{1}{R} // {1}{U}", 4.0, "Instant // Instant", "RU"),
    # Made up, to pin how a split half's mana value counts each symbol.
    entry("Odd // Even", "{X}{2/W}{G/P}{3}{C}{S} // {U}", 9.0, "Sorcery // Sorcery", "GUW"),
    entry("Kazandu Mammoth", "{1}{G}{G}", 3.0, "Creature — Elephant // Land", "G"),
    entry("Emrakul, the Aeons Torn", "{15}", 15.0, "Legendary Creature — Eldrazi", "C"),
    entry("Boros Guildgate", "", 0.0, "Land — Gate", "RW"),
    entry("Mishra's Factory", "", 0.0, "Land", "C"),
]}


def hand(*names):
    return [drawsim.card_info(n, CACHE) for n in names]


class Shuffles:
    """A stand-in rng whose shuffles put the library in the given orders, one per call."""
    def __init__(self, *orders):
        self.orders = list(orders)

    def shuffle(self, cards):
        cards[:] = self.orders.pop(0)


class HypergeometricTest(unittest.TestCase):
    def test_mulligan_rate_matches_exact_odds(self):
        # 40 cards, 17 lands: a 7 is kept with 2-5 lands, so the mulligan rate is
        # (1 - P(at least 2 lands)) + P(6 or 7 lands).
        def p(lands):
            return math.comb(17, lands) * math.comb(23, 7 - lands) / math.comb(40, 7)
        at_least_2 = 1 - p(0) - p(1)
        expected = (1 - at_least_2) + p(6) + p(7)
        result = drawsim.simulate([(17, "Forest"), (23, "Grizzly Bears")], CACHE, games=20000, seed=1)
        # 20000 games: one standard deviation is about 0.0023
        self.assertAlmostEqual(result["mulligan_rate"], expected, delta=0.01)


class SeedTest(unittest.TestCase):
    def test_same_seed_same_results_other_seed_differs(self):
        deck = [(17, "Forest"), (12, "Grizzly Bears"), (11, "Kitchen Finks")]
        first = drawsim.simulate(deck, CACHE, games=500, seed=7)
        self.assertEqual(first, drawsim.simulate(deck, CACHE, games=500, seed=7))
        self.assertNotEqual(first, drawsim.simulate(deck, CACHE, games=500, seed=8))


class CardInfoTest(unittest.TestCase):
    def test_basics_need_no_cache(self):
        self.assertEqual(drawsim.card_info("Forest", {})["land"], "G")
        self.assertEqual(drawsim.card_info("Snow-Covered Swamp", {})["land"], "B")
        self.assertEqual(drawsim.card_info("Wastes", {})["land"], "C")
        result = drawsim.simulate([(20, "Plains"), (20, "Snow-Covered Island")], {}, games=50)
        self.assertEqual(result["spells"], {})

    def test_other_lands_make_their_color_identity(self):
        self.assertEqual(drawsim.card_info("Boros Guildgate", CACHE)["land"], "RW")
        self.assertEqual(drawsim.card_info("Mishra's Factory", CACHE)["land"], "C")
        # A spell on the front face is a spell, even with a land on the back.
        self.assertFalse(drawsim.card_info("Kazandu Mammoth", CACHE)["land"])

    def test_pips(self):
        def pips(name):
            return drawsim.card_info(name, CACHE)["pips"]
        self.assertEqual(pips("Counterspell"), ("U", "U"))
        self.assertEqual(pips("Kitchen Finks"), ("GW", "GW"))  # hybrid takes either color
        self.assertEqual(pips("Mutagenic Growth"), ())  # Phyrexian: no color need
        self.assertEqual(pips("Fireball"), ("R",))  # {X} adds nothing
        self.assertEqual(pips("Spectral Procession"), ())  # {2/W} can be paid with generic mana
        self.assertEqual(pips("Thought-Knot Seer"), ("C",))
        self.assertEqual(pips("Fire // Ice"), ("R",))  # front face only

    def test_split_card_uses_the_front_half_mana_value(self):
        # The cache holds a split card's combined mana value (Fire // Ice: 4).
        self.assertEqual(drawsim.card_info("Fire // Ice", CACHE)["mv"], 2)
        # {X} 0, {2/W} 2, {G/P} 1, {3} 3, {C} 1, {S} 1
        self.assertEqual(drawsim.card_info("Odd // Even", CACHE)["mv"], 8)
        self.assertEqual(drawsim.card_info("Kazandu Mammoth", CACHE)["mv"], 3)
        result = drawsim.simulate([(17, "Mountain"), (23, "Fire // Ice")], CACHE, games=1000, seed=2)
        self.assertEqual(result["spells"]["Fire // Ice"]["on_curve"], result["land_drops"][2])

    def test_missing_cards_raise_naming_each(self):
        with self.assertRaises(ValueError) as caught:
            drawsim.simulate([(1, "Nope One"), (16, "Forest"), (1, "Nope Two")], CACHE, games=10)
        self.assertIn("Nope One", str(caught.exception))
        self.assertIn("Nope Two", str(caught.exception))

    def test_negative_counts_and_games_raise(self):
        deck = [(17, "Forest"), (23, "Grizzly Bears")]
        with self.assertRaisesRegex(ValueError, "Grizzly Bears"):
            drawsim.simulate([(17, "Forest"), (-1, "Grizzly Bears")], CACHE, games=10)
        for games in (0, -5):
            with self.assertRaisesRegex(ValueError, "games"):
                drawsim.simulate(deck, CACHE, games=games)
        result = drawsim.simulate(deck + [(0, "Counterspell")], CACHE, games=10)
        self.assertEqual(result["spells"]["Counterspell"]["copies"], 0)


class ColorsMetTest(unittest.TestCase):
    def test_a_dual_pays_only_one_pip(self):
        helix = drawsim.card_info("Lightning Helix", CACHE)["pips"]
        self.assertFalse(drawsim.colors_met(("RW",), helix))
        self.assertFalse(drawsim.colors_met(("RW", "R"), ("R", "R", "W")))
        # The R pip first takes the dual, then moves to the Mountain so W can have it.
        self.assertTrue(drawsim.colors_met(("RW", "R"), helix))

    def test_hybrid_and_phyrexian(self):
        finks = drawsim.card_info("Kitchen Finks", CACHE)["pips"]
        self.assertTrue(drawsim.colors_met(("W", "G"), finks))
        self.assertTrue(drawsim.colors_met(("G", "G"), finks))
        self.assertFalse(drawsim.colors_met(("G",), finks))
        self.assertFalse(drawsim.colors_met(("R", "U"), finks))
        self.assertTrue(drawsim.colors_met((), drawsim.card_info("Mutagenic Growth", CACHE)["pips"]))

    def test_colorless_pip_needs_a_colorless_land(self):
        seer = drawsim.card_info("Thought-Knot Seer", CACHE)["pips"]
        self.assertTrue(drawsim.colors_met(("G", "C"), seer))
        self.assertFalse(drawsim.colors_met(("G", "RW"), seer))


class MulliganTest(unittest.TestCase):
    def test_bottom_excess_lands_then_highest_mana_value(self):
        cards = hand("Forest", "Forest", "Forest", "Forest", "Forest", "Forest", "Grizzly Bears")
        self.assertEqual([c["name"] for c in drawsim.bottom(cards, 1)], ["Forest"])
        self.assertEqual(len(cards), 6)
        cards = hand("Forest", "Forest", "Kitchen Finks", "Forest", "Forest", "Grizzly Bears", "Forest")
        self.assertEqual([c["name"] for c in drawsim.bottom(cards, 2)], ["Forest", "Kitchen Finks"])
        self.assertEqual(sum(1 for c in cards if c["land"]), 4)

    def test_rejects_the_seven_and_keeps_six(self):
        forest, bears, finks = hand("Forest", "Grizzly Bears", "Kitchen Finks")
        first = [forest] + [bears] * 6 + [forest] * 3 + [finks] + [bears] * 9  # one land in the 7
        second = [forest, bears, forest, finks, bears, forest, bears] + [forest] + [bears] * 12
        with mock.patch.object(drawsim, "bottom", wraps=drawsim.bottom) as spy:
            mulligans, in_play, lands = drawsim.play_game(list(first), Shuffles(first, second), 5, True)
        kept = spy.call_args.args[0]  # bottom takes cards out of this hand in place
        self.assertEqual(mulligans, 1)
        self.assertEqual(len(kept), 6)
        self.assertEqual(sum(1 for card in kept if card["land"]), 3)
        self.assertNotIn(finks, kept)  # the highest mana value went to the bottom
        self.assertEqual(in_play, [0, 1, 2, 3, 4, 4])

    def test_mulligans_to_five_and_keeps_it(self):
        for deck, drops in (([(40, "Forest")], 1.0), ([(40, "Grizzly Bears")], 0.0)):
            result = drawsim.simulate(deck, CACHE, games=100)
            self.assertEqual(result["mulligan_rate"], 1.0)
            self.assertEqual(result["mulligan_to_5"], 1.0)
            self.assertEqual(result["land_drops"], {2: drops, 3: drops, 4: drops, 5: drops})


class ReportTest(unittest.TestCase):
    def test_on_the_draw_hits_more_land_drops(self):
        deck = [(17, "Forest"), (23, "Grizzly Bears")]
        play = drawsim.simulate(deck, CACHE, games=2000, seed=3)["land_drops"]
        draw = drawsim.simulate(deck, CACHE, games=2000, seed=3, on_play=False)["land_drops"]
        for turn in range(2, 6):
            self.assertGreater(draw[turn], play[turn])

    def test_spell_results_and_weighted_on_curve(self):
        deck = [(20, "Forest"), (10, "Ornithopter"), (10, "Counterspell"), (1, "Emrakul, the Aeons Torn")]
        result = drawsim.simulate(deck, CACHE, games=200)
        spells = result["spells"]
        self.assertEqual(spells["Ornithopter"], {"copies": 10, "colors_by_mv": 1.0, "on_curve": 1.0})
        self.assertEqual(spells["Counterspell"], {"copies": 10, "colors_by_mv": 0.0, "on_curve": 0.0})
        # Mana value 15 is checked on turn 12, the cap: never 15 lands by then.
        self.assertEqual(spells["Emrakul, the Aeons Torn"]["on_curve"], 0.0)
        self.assertAlmostEqual(result["castable_on_curve"], 10 / 21)

    def test_on_curve_needs_enough_lands_as_well_as_colors(self):
        # Land-light, so many games keep 5 cards with only one land.
        result = drawsim.simulate([(6, "Forest"), (34, "Grizzly Bears")], CACHE, games=1000, seed=5)
        bears = result["spells"]["Grizzly Bears"]
        # All Forests: colors are met whenever a Forest is down, but on curve needs two.
        self.assertGreater(bears["colors_by_mv"], bears["on_curve"])
        self.assertAlmostEqual(bears["on_curve"], result["land_drops"][2])
        self.assertAlmostEqual(result["castable_on_curve"], bears["on_curve"])


class DescriptionTest(unittest.TestCase):
    def test_description_names_the_test_tab(self):
        # The desktop app's Test tab has called simulate() since #18.
        self.assertIn("Test tab", drawsim.__doc__)
        self.assertNotIn("Not a command yet", drawsim.__doc__)


if __name__ == "__main__":
    unittest.main()
