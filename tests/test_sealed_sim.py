"""Characterization tests: they pin how sealed_sim.py behaves today, before any refactor."""
import _thread
import argparse
import contextlib
import csv
import http.client
import io
import itertools
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sealed_sim  # noqa: E402

REAL_HTTP_JSON = sealed_sim.http_json  # setUpModule swaps it out

_patches = []


def setUpModule():
    # No test may reach the network or launch Forge.
    def refuse(*args, **kwargs):
        raise AssertionError("tests must stub network and Forge calls")
    _patches.extend([mock.patch.object(sealed_sim, "http_json", refuse),
                     mock.patch.object(sealed_sim.subprocess, "run", refuse),
                     mock.patch.object(sealed_sim.subprocess, "Popen", refuse)])
    for p in _patches:
        p.start()


def tearDownModule():
    for p in _patches:
        p.stop()
    _patches.clear()


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name, text, encoding="utf-8"):
        path = self.dir / name
        path.write_text(text, encoding=encoding)
        return path


class LoadPoolTest(TempDirTest):
    def test_csv_export_with_bom(self):
        path = self.write("pool.csv",
                          "Quantity,Name,Set code,Collector number,Scryfall ID\n"
                          "2,Horta,STX,12,abc-123\n"
                          ",,,,\n"
                          "1,Plains,STX,250,\n",
                          encoding="utf-8-sig")
        self.assertEqual(sealed_sim.load_pool(path), [
            {"qty": 2, "name": "Horta", "set": "STX", "number": "12", "id": "abc-123"},
            {"qty": 1, "name": "Plains", "set": "STX", "number": "250", "id": ""},
        ])

    def test_csv_count_column_and_missing_quantity(self):
        path = self.write("pool.csv", "Count,Name\n3,Horta\n,Island\n")
        self.assertEqual([(e["qty"], e["name"]) for e in sealed_sim.load_pool(path)],
                         [(3, "Horta"), (1, "Island")])

    def test_text_list(self):
        path = self.write("pool.txt",
                          "# comment\n// also a comment\nDeck\n2 Horta\n1x Lightning Bolt\n\n"
                          "3 Island (M21) 263\nSideboard\nLlanowar Elves\n")
        self.assertEqual(sealed_sim.load_pool(path), [
            {"qty": 2, "name": "Horta", "set": "", "number": "", "id": ""},
            {"qty": 1, "name": "Lightning Bolt", "set": "", "number": "", "id": ""},
            {"qty": 3, "name": "Island", "set": "M21", "number": "263", "id": ""},
            # Cards after a "Sideboard" line still count as pool cards.
            {"qty": 1, "name": "Llanowar Elves", "set": "", "number": "", "id": ""},
        ])

    def test_a_foil_mark_at_the_end_of_a_list_line_is_not_part_of_the_name(self):
        path = self.write("pool.txt", "2 Tribble *F*\n1 Shock (M21) 159 *e*\nLlanowar Elves *f*\n1 Lightning *Bolt*\n")
        self.assertEqual([(e["qty"], e["name"], e["set"], e["number"]) for e in sealed_sim.load_pool(path)],
                         [(2, "Tribble", "", ""), (1, "Shock", "M21", "159"), (1, "Llanowar Elves", "", ""),
                          (1, "Lightning *Bolt*", "", "")])

    def test_empty_file_raises_sim_error(self):
        for text in ("", "\n# only a comment\n"):
            with self.subTest(text=text):
                path = self.write("empty.txt", text)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    sealed_sim.load_pool(path)
                # GUI workers catch Exception, so SimError must not be a SystemExit.
                self.assertIsInstance(cm.exception, Exception)
                self.assertEqual(str(cm.exception), f"No cards found in {path}")

    def test_a_file_that_cannot_be_read_as_a_pool_is_a_plain_error(self):
        path = self.dir / "pool.csv"
        for content, part in ((None, "Can't open pool.csv: "),
                              ("2 Æther Vial".encode("cp1252"), "pool.csv isn't plain text (UTF-8)"),
                              (b"PK\x03\x04\xff\xfe", "pool.csv isn't plain text (UTF-8)"),
                              (b"Quantity,Name\ntwo,Horta\n", "Check that every quantity is a whole number"),
                              (b"Quantity,Name\n1.5,Horta\n", "Check that every quantity is a whole number"),
                              (b"9" * 5000 + b" Horta\n", "Check that every quantity is a whole number"),
                              (b"Quantity,Name\n1,Bolt\n1,Horta,extra\n", "than the first line: 1,Horta,extra"),
                              (b"Quantity,Name\n1,Horta,\n", "than the first line: 1,Horta,"),
                              (b"Quantity,Name\n1," + b"x" * 200_000, "Its CSV is broken: ")):
            with self.subTest((content or b"missing")[:40]):
                if content is not None:
                    path.write_bytes(content)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    sealed_sim.load_pool(path)
                self.assertIn(part, str(cm.exception))
                self.assertIn("pool.csv", str(cm.exception))
        with self.assertRaises(sealed_sim.SimError) as cm:
            sealed_sim.load_pool(self.dir)  # a folder
        self.assertTrue(str(cm.exception).startswith(f"Can't open {self.dir.name}: "), cm.exception)


class SimErrorTest(TempDirTest):
    def test_cli_prints_message_and_exits_1_on_empty_pool(self):
        path = self.write("empty.txt", "")
        argv = ["sealed_sim.py", "build", "--mine", str(path), "--opp", str(path),
                "--manual", "--out", str(self.dir / "run")]
        with mock.patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as cm:
            sealed_sim.main()
        # A string exit code is printed to stderr and exits with status 1.
        self.assertEqual(cm.exception.code, f"No cards found in {path}")

    def test_other_engine_errors_raise_sim_error(self):
        self.write("pools.json", '{"mine": [], "theirs": []}')
        reply = self.write("reply.txt", "no json here")
        no_decks = self.write("no_decks.json", "{}")
        cases = {
            "forge_command": (lambda: sealed_sim.forge_command(self.dir / "missing.jar", "2g"),
                              f"Forge not found at {(self.dir / 'missing.jar').resolve()}"),
            "find_tool_use": (lambda: sealed_sim.find_tool_use({"content": [{"type": "text"}],
                                                                "stop_reason": "refusal"}),
                              "Claude refused to build these decks."),
            "cmd_sim": (lambda: sealed_sim.cmd_sim(argparse.Namespace(out=str(self.dir))),
                        f"No {self.dir / 'plan.json'}; run build (or import) first."),
            "cmd_import": (lambda: sealed_sim.cmd_import(
                argparse.Namespace(out=str(self.dir), reply=str(reply))),
                           f"No JSON object found in {reply}.\n"
                           "Ask Claude for the whole JSON again, save it there, and import again."),
            "cmd_import_bad_decks": (lambda: sealed_sim.cmd_import(
                argparse.Namespace(out=str(self.dir), reply=str(no_decks))),
                                     f"The decks in {no_decks} have the problems above.\n"
                                     "Ask Claude to fix them, then import again."),
            "cmd_import_no_pools": (lambda: sealed_sim.cmd_import(
                argparse.Namespace(out=str(self.dir / "empty"), reply=str(reply))),
                                    f"No pools.json in {self.dir / 'empty'}; run build --manual first."),
        }
        for name, (call, message) in cases.items():
            with self.subTest(name):
                with self.assertRaises(sealed_sim.SimError) as cm:
                    call()
                self.assertEqual(str(cm.exception), message)


class SimArgsTest(unittest.TestCase):
    def parse(self, *extra):
        argv = ["sealed_sim.py", "sim", "--forge", "x", *extra]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(sealed_sim, "cmd_sim") as cmd_sim:
            sealed_sim.main()
        return cmd_sim.call_args[0][0]

    def test_games_batch_and_workers_below_1_are_parser_errors(self):
        for option in ("--games", "--batch", "--workers"):
            for value in ("0", "-1"):
                with self.subTest(option=option, value=value):
                    stderr = io.StringIO()
                    with mock.patch.object(sys, "stderr", stderr), self.assertRaises(SystemExit) as cm:
                        self.parse(option, value)
                    self.assertEqual(cm.exception.code, 2)
                    self.assertIn(f"argument {option}: must be at least 1", stderr.getvalue())

    def test_1_and_the_defaults_are_accepted_as_ints(self):
        args = self.parse("--games", "1", "--batch", "1", "--workers", "1")
        self.assertEqual((args.games, args.batch, args.workers), (1, 1, 1))
        args = self.parse()
        self.assertEqual((args.games, args.batch, args.workers), (1000, 50, 2))

    def test_a_negative_game_timeout_is_a_parser_error_and_0_and_300_keep_the_forge_command(self):
        for command in ("sim", "goldfish", "all"):
            argv = [command, "--forge", "x", *(["--mine", "m", "--opp", "o"] if command == "all" else [])]
            with self.subTest(command):
                with mock.patch.object(sys, "stderr", io.StringIO()) as stderr, self.assertRaises(SystemExit) as cm:
                    sealed_sim.parser().parse_args([*argv, "--game-timeout", "-1"])
                self.assertEqual(cm.exception.code, 2)
                self.assertIn("argument --game-timeout: must be 0 or more", stderr.getvalue())
        job, deck_dir = {"first": "a.dck", "second": "b.dck", "games": 5}, Path("decks")
        forge = ["java", "-Xmx2g", "-jar", "forge.jar", "sim", "-D", str(deck_dir.resolve()), "-d", "a.dck", "b.dck",
                 "-n", "5", "-f", "constructed"]
        for value, limit in (("0", []), ("300", ["-c", "300"])):  # 0: Forge gets no time limit
            with self.subTest(game_timeout=value):
                args = sealed_sim.parser().parse_args(["sim", "--forge", "x", "--game-timeout", value])
                self.assertEqual(sealed_sim.batch_command(job, forge[:4], deck_dir, args), forge + limit)

    def test_goldfish_takes_sims_forge_options_with_the_same_defaults_and_checks(self):
        def parsed(command, *extra):
            argv = ["sealed_sim.py", command, "--forge", "x", *extra]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(sealed_sim, "cmd_" + command) as cmd:
                sealed_sim.main()
            return vars(cmd.call_args[0][0])
        self.assertEqual(parsed("goldfish"), parsed("sim") | {"command": "goldfish"})
        options = ("--out", "o", "--games", "3", "--batch", "1", "--workers", "4", "--format", "sealed",
                   "--game-timeout", "60", "--java-mem", "4g", "--fresh")
        self.assertEqual(parsed("goldfish", *options), parsed("sim", *options) | {"command": "goldfish"})
        with mock.patch.object(sys, "stderr", io.StringIO()) as stderr, self.assertRaises(SystemExit) as cm:
            parsed("goldfish", "--games", "0")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("argument --games: must be at least 1", stderr.getvalue())


class CutOffReply:
    """A stub response whose read() stops part way, as http.client reports a cut-off reply."""
    PARTIAL = b'{"content": "half of a reply'

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        raise http.client.IncompleteRead(self.PARTIAL, 100)


class BrokenBody(io.BytesIO):
    """An HTTP error body whose read() fails with the given error."""
    def __init__(self, error):
        super().__init__()
        self.error = error

    def read(self, *args):
        raise self.error


class NetworkErrorTest(unittest.TestCase):
    """Network failures that aren't HTTP errors are retried, then end in a plain SimError."""
    KEY = "sk-ant-fake-test-key"

    def setUp(self):
        self.calls, self.sleeps, self.errors, self.out = [], [], [], io.StringIO()
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.object(sealed_sim.time, "sleep", self.sleeps.append),
                  mock.patch.object(sys, "stdout", self.out)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        self.calls.append((url, timeout))
        if not self.errors:
            return {"data": [], "not_found": []}
        error = self.errors.pop(0)
        if isinstance(error, CutOffReply):  # run the real http_json on the stub response
            with mock.patch.object(sealed_sim.urllib.request, "urlopen", return_value=error):
                return REAL_HTTP_JSON(url, payload, headers, timeout)
        raise error

    def network_errors(self, errors):
        self.calls.clear()
        self.sleeps.clear()
        self.errors = list(errors)
        for error in self.errors:
            if isinstance(error, urllib.error.HTTPError):
                # Unclosed, it warns whenever garbage collection reaches it, even inside a later test's stderr.
                self.addCleanup(error.close)

    def claude(self):
        return sealed_sim.call_claude([{"role": "user", "content": "hi"}], "model", self.KEY)

    def scryfall(self):
        entries = [{"qty": 1, "name": "Horta", "set": "", "number": "", "id": ""}]
        with tempfile.TemporaryDirectory() as tmp:
            return sealed_sim.fetch_card_data(entries, Path(tmp) / "card_cache.json")

    def test_claude_retries_a_dropped_connection_then_answers(self):
        self.network_errors([urllib.error.URLError(ConnectionResetError("reset")), ConnectionResetError("reset")])
        self.assertEqual(self.claude(), {"data": [], "not_found": []})
        self.assertEqual(self.calls, [(sealed_sim.ANTHROPIC_URL, 600)] * 3)
        self.assertEqual(self.sleeps, [10, 20])
        self.assertIn("(reset), retrying in 10s...", self.out.getvalue())

    def test_claude_gives_up_after_5_tries_without_the_key_in_the_message(self):
        self.network_errors([urllib.error.URLError(ConnectionRefusedError("refused"))] * 5)
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.claude()
        self.assertEqual(str(cm.exception),
                         "Couldn't reach the Claude API (refused); check your connection and try again.")
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.sleeps, [10, 20, 30, 40])
        self.assertNotIn(self.KEY, str(cm.exception) + self.out.getvalue())

    def test_claude_retries_a_timeout_only_once(self):
        timeouts = [TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out"))]
        for i, timeout in enumerate(timeouts):
            with self.subTest(i):
                self.network_errors([timeout] * 5)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    self.claude()
                self.assertEqual(str(cm.exception), "Claude API request timed out twice; try again later.")
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.sleeps, [10])

    def test_claude_counts_timeouts_apart_from_dropped_connections(self):
        self.network_errors([TimeoutError("timed out"), ConnectionResetError("reset"), TimeoutError("timed out")])
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.claude()
        self.assertEqual(str(cm.exception), "Claude API request timed out twice; try again later.")
        self.assertEqual(len(self.calls), 3)

    def test_claude_retries_a_busy_api_then_a_dropped_connection_then_answers(self):
        busy = urllib.error.HTTPError(sealed_sim.ANTHROPIC_URL, 429, "Too Many Requests", {}, io.BytesIO(b"busy"))
        self.network_errors([busy, ConnectionResetError("reset")])
        self.assertEqual(self.claude(), {"data": [], "not_found": []})
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.sleeps, [10, 20])

    def test_claude_stops_after_5_calls_whatever_the_mix_of_errors(self):
        busy = [urllib.error.HTTPError(sealed_sim.ANTHROPIC_URL, 429, "Too Many Requests", {}, io.BytesIO(b"busy"))
                for _ in range(2)]
        self.network_errors([ConnectionResetError("reset"), busy[0], ConnectionResetError("reset"), busy[1],
                             CutOffReply()])
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.claude()  # a sixth call would get an answer, so no SimError
        self.assertEqual(str(cm.exception),
                         "Couldn't reach the Claude API (reply cut off); check your connection and try again.")
        self.assertEqual(self.calls, [(sealed_sim.ANTHROPIC_URL, 600)] * 5)
        self.assertEqual(self.sleeps, [10, 20, 30, 40])

    def test_a_cut_off_reply_is_retried_without_showing_it(self):
        for call, wait in ((self.claude, 10), (self.scryfall, 5)):
            with self.subTest(call.__name__):
                self.network_errors([CutOffReply()])
                call()
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.sleeps[0], wait)
                self.assertIn(f"Network error (reply cut off), retrying in {wait}s...", self.out.getvalue())
                self.assertNotIn("half of a reply", self.out.getvalue())

    def test_claude_shares_its_one_retry_between_timeouts_and_cut_off_replies(self):
        # Both calls were probably billed, so together they get one retry.
        cases = (([TimeoutError("timed out"), CutOffReply()], 2,
                  "Claude API request timed out, then was cut off; try again later."),
                 ([CutOffReply(), TimeoutError("timed out")], 2,
                  "Claude API request was cut off, then timed out; try again later."),
                 ([CutOffReply(), ConnectionResetError("reset"), CutOffReply()], 3,
                  "Claude API request was cut off twice; try again later."))
        for errors, attempts, message in cases:
            with self.subTest(message):
                self.network_errors(errors)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    self.claude()
                self.assertEqual(str(cm.exception), message)
                self.assertEqual(len(self.calls), attempts)
                self.assertNotIn("half of a reply", self.out.getvalue())

    def test_scryfall_retries_once_after_5s(self):
        self.network_errors([TimeoutError("timed out")])
        self.scryfall()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps[0], 5)

    def test_scryfall_gives_up_after_one_retry(self):
        for error, reason in ((urllib.error.URLError(socket.gaierror("getaddrinfo failed")), "getaddrinfo failed"),
                              (TimeoutError("timed out"), "timed out"),
                              (CutOffReply(), "reply cut off")):
            with self.subTest(reason):
                self.network_errors([error] * 3)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    self.scryfall()
                self.assertEqual(str(cm.exception),
                                 f"Couldn't reach Scryfall ({reason}); check your connection and try again.")
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.sleeps, [5])
                self.assertNotIn("half of a reply", self.out.getvalue())

    def scryfall_busy(self, code):
        return urllib.error.HTTPError(sealed_sim.SCRYFALL_COLLECTION, code, "Busy", {}, io.BytesIO(b"busy"))

    def test_scryfall_sends_once_more_after_a_busy_or_failing_server(self):
        # 31 s after a 429: Scryfall limits access for 30 s. Then 0.5 s before any next request.
        for code, wait in ((429, 31), (500, 5), (502, 5), (503, 5), (504, 5)):
            with self.subTest(code):
                self.network_errors([self.scryfall_busy(code)])
                self.assertEqual(self.scryfall(), {"by_id": {}, "by_name": {}})
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.sleeps, [wait, 0.5])
                self.assertIn(f"  Scryfall busy ({code}), retrying in {wait}s...\n", self.out.getvalue())

    def test_scryfall_gives_up_after_a_second_failure_of_any_kind(self):
        reset = "Couldn't reach Scryfall (reset); check your connection and try again."
        for errors, sleeps, message in (([503, 503], [5], "Scryfall error 503: busy"),
                                        ([429, 429], [31], "Scryfall error 429: busy"),
                                        ([ConnectionResetError("reset"), 503], [5], "Scryfall error 503: busy"),
                                        ([503, ConnectionResetError("reset")], [5], reset)):
            with self.subTest(message, errors=errors):
                self.network_errors([self.scryfall_busy(e) if isinstance(e, int) else e for e in errors])
                with self.assertRaises(sealed_sim.SimError) as cm:
                    self.scryfall()
                self.assertEqual(str(cm.exception), message)
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.sleeps, sleeps)

    def test_http_errors_are_not_retried_as_network_errors(self):
        def http_error(url):
            return urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b"bad"))
        for call, url, message in ((self.claude, sealed_sim.ANTHROPIC_URL, "Claude API error 400: bad"),
                                   (self.scryfall, sealed_sim.SCRYFALL_COLLECTION, "Scryfall error 400: bad")):
            with self.subTest(message):
                self.network_errors([http_error(url)])
                with self.assertRaises(sealed_sim.SimError) as cm:
                    call()
                self.assertEqual(str(cm.exception), message)
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.sleeps, [])

    def test_an_empty_or_unreadable_error_body_still_shows_the_status(self):
        # With a body the message is "... error 400: <body>" (see the test above).
        for call, url, message in ((self.claude, sealed_sim.ANTHROPIC_URL, "Claude API error 400"),
                                   (self.scryfall, sealed_sim.SCRYFALL_COLLECTION, "Scryfall error 400")):
            for body in (io.BytesIO(b""), BrokenBody(TimeoutError("timed out")),
                         BrokenBody(ConnectionResetError("reset")),
                         BrokenBody(http.client.IncompleteRead(b"partial"))):
                with self.subTest(message, body=getattr(body, "error", "empty")):
                    self.network_errors([urllib.error.HTTPError(url, 400, "Bad Request", {}, body)])
                    with self.assertRaises(sealed_sim.SimError) as cm:
                        call()
                    self.assertEqual(str(cm.exception), message)
                    self.assertEqual(len(self.calls), 1)
                    self.assertEqual(self.sleeps, [])

    def test_claude_backs_off_a_busy_api_whose_error_body_fails(self):
        busy = urllib.error.HTTPError(sealed_sim.ANTHROPIC_URL, 429, "Too Many Requests", {},
                                      BrokenBody(ConnectionResetError("reset")))
        self.network_errors([busy])
        self.assertEqual(self.claude(), {"data": [], "not_found": []})
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [10])


# Fake keys. http.client shows a key with a line break in its error, so none of these may reach it.
UNUSABLE_KEYS = ("sk-ant-fake-key\n", "sk-ant-fake-key\r", "sk-ant-fake-key\r\n", "sk-ant-\nfake-key",
                 "\u201csk-ant-fake-key\u201d", "sk-ant-fake-key\xa0", "sk-ant-fake-key\t", "sk-ant-\x1bfake-key",
                 "sk-ant-fake-key\x7f")
UNUSABLE_KEY_ERROR = ("ANTHROPIC_API_KEY contains a line break or another character that can't be in a key. "
                      "Copy the key again and set it without extra characters.")


class ChatCallTest(unittest.TestCase):
    """Deck building offers the strict submit_decks tool; a chat turn sends its own prompt and no tools."""
    KEY = "sk-ant-dummy-chat-key"
    HEADERS = {"x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"}

    def setUp(self):
        self.calls, self.errors, self.sleeps = [], [], []
        self.out, self.err = io.StringIO(), io.StringIO()
        self.reply = {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1, "output_tokens": 1}}
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.object(sealed_sim.time, "sleep", self.sleeps.append),
                  mock.patch.object(sys, "stdout", self.out),
                  mock.patch.object(sys, "stderr", self.err)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        # The body as http_json would send it: json.dumps keeps key order, so this is byte for byte.
        self.calls.append((url, json.dumps(payload), headers, timeout))
        if self.errors:
            raise self.errors.pop(0)
        return self.reply

    def test_deck_building_offers_strict_submit_decks_with_tool_choice_auto(self):
        # The default model rejects a forced tool_choice ("tool" or "any") with a 400.
        messages = [{"role": "user", "content": "Build the decks."}]
        sealed_sim.call_claude(messages, "model", self.KEY)
        tool = {"name": "submit_decks", "description": sealed_sim.SUBMIT_TOOL["description"], "strict": True,
                "input_schema": sealed_sim.SUBMIT_TOOL["input_schema"]}
        expected = {"model": "model", "max_tokens": 16000, "system": sealed_sim.SYSTEM_PROMPT,
                    "tools": [tool], "tool_choice": {"type": "auto"}, "messages": messages}
        self.assertEqual(self.calls, [(sealed_sim.ANTHROPIC_URL, json.dumps(expected), self.HEADERS, 600)])

    def test_submit_decks_schema_meets_the_strict_tool_rules(self):
        # Strict tool use rejects these keywords; "strict" belongs on the tool, never in its schema.
        unsupported = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                       "minLength", "maxLength", "maxItems", "uniqueItems", "oneOf", "not", "strict"}
        objects = []

        def walk(node):
            if isinstance(node, list):
                for item in node:
                    walk(item)
            elif isinstance(node, dict):
                self.assertFalse(unsupported & node.keys(), node)
                self.assertIn(node.get("minItems", 0), (0, 1), node)
                self.assertIs(node.get("additionalProperties", False), False, node)
                if node.get("type") == "object":
                    objects.append(node)
                    self.assertIn("additionalProperties", node)
                for value in node.values():
                    walk(value)

        walk(sealed_sim.SUBMIT_TOOL["input_schema"])
        self.assertEqual(len(objects), 5)  # the input, then a deck and its card entries, for each side

    def test_none_leaves_tools_or_tool_choice_out_of_the_request(self):
        messages = [{"role": "user", "content": "hi"}]
        cases = (({"tools": None, "tool_choice": None}, ["model", "max_tokens", "system", "messages"]),
                 ({"tool_choice": None}, ["model", "max_tokens", "system", "tools", "messages"]))
        for kwargs, keys in cases:
            with self.subTest(**{k: "None" for k in kwargs}):
                self.calls.clear()
                sealed_sim.call_claude(messages, "model", self.KEY, system="Just chat.", **kwargs)
                body = json.loads(self.calls[0][1])
                self.assertEqual(list(body), keys)
                self.assertEqual(body["system"], "Just chat.")

    def test_custom_tools_and_tool_choice_reach_the_request(self):
        tool = {"name": "take_note", "description": "Save a note.", "input_schema": {"type": "object"}}
        choice = {"type": "none"}  # not the default, so it proves a custom choice reaches the request
        sealed_sim.call_claude([{"role": "user", "content": "hi"}], "model", self.KEY, system="S",
                               tools=[tool], tool_choice=choice)
        body = json.loads(self.calls[0][1])
        self.assertEqual((body["tools"], body["tool_choice"]), ([tool], choice))

    def test_chat_turn_sends_the_chat_prompt_no_tools_and_the_history_in_order(self):
        history = [{"role": "user", "content": "Which of my decks is faster?"},
                   {"role": "assistant", "content": "Me1."},
                   {"role": "user", "content": "Why?"}]
        sealed_sim.chat_turn(history, "CHAT PROMPT", "model", self.KEY)
        self.assertEqual(len(self.calls), 1)
        url, body, headers, timeout = self.calls[0]
        self.assertEqual(json.loads(body), {
            "model": "model", "max_tokens": 16000,
            "system": [{"type": "text", "text": "CHAT PROMPT", "cache_control": {"type": "ephemeral"}}],
            "messages": history})
        self.assertEqual((url, headers, timeout), (sealed_sim.ANTHROPIC_URL, self.HEADERS, 600))

    def test_chat_turn_returns_the_reply_text_and_usage(self):
        usage = {"input_tokens": 900, "output_tokens": 12, "cache_read_input_tokens": 850}
        self.reply = {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "Curve out, "},
                                  {"type": "text", "text": "then swing."}], "usage": usage}
        self.assertEqual(sealed_sim.chat_turn([{"role": "user", "content": "How?"}], "S", "model", self.KEY),
                         ("Curve out, then swing.", usage))

    def test_chat_turn_retries_like_deck_building_and_keeps_the_key_in_the_header(self):
        self.errors = [ConnectionResetError("reset")]
        sealed_sim.chat_turn([{"role": "user", "content": "hi"}], "S", "model", self.KEY)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [10])
        self.assertIn("retrying in 10s", self.out.getvalue())
        for url, body, headers, timeout in self.calls:
            self.assertEqual(headers["x-api-key"], self.KEY)
            self.assertNotIn(self.KEY, url + body)
        self.assertNotIn(self.KEY, self.out.getvalue() + self.err.getvalue())

    def test_an_unusable_key_is_refused_before_any_request_and_never_shown(self):
        history = [{"role": "user", "content": "hi"}]
        for name, call in (("call_claude", lambda key: sealed_sim.call_claude(history, "model", key)),
                           ("chat_turn", lambda key: sealed_sim.chat_turn(history, "S", "model", key))):
            for key in UNUSABLE_KEYS:
                with self.subTest(name, key=key):
                    self.calls.clear()
                    with self.assertRaises(sealed_sim.SimError) as cm:
                        call(key)
                    self.assertEqual(cm.exception.args, (UNUSABLE_KEY_ERROR,))
                    # A chained exception could still hold the key.
                    self.assertIsNone(cm.exception.__cause__)
                    self.assertIsNone(cm.exception.__context__)
                    self.assertEqual((self.calls, self.sleeps), ([], []))
        self.assertEqual(self.out.getvalue() + self.err.getvalue(), "")

    def test_a_key_of_any_printable_ascii_characters_is_sent_unchanged(self):
        key = "".join(map(chr, range(0x20, 0x7f)))  # starts with a space
        sealed_sim.call_claude([{"role": "user", "content": "hi"}], "model", key)
        self.assertEqual([headers for _, _, headers, _ in self.calls], [{**self.HEADERS, "x-api-key": key}])

    def chat_plan(self):
        """A plan.json as write_decks saves it, plus stray keys the prompt must leave out."""
        return {"analysis": "Green is deep.", "player": "alice@example.com",
                "mine": [{"label": "Me1 RG Landfall", "file": "me1_RG-Landfall.dck", "likelihood": 0,
                          "colors": "RG", "plan": "Ramp and stomp.", "owner": "alice"}],
                "theirs": [{"label": "Opp1 WU Fliers", "file": "opp1_WU-Fliers.dck", "likelihood": 0.75,
                            "colors": "WU", "plan": "Fly over."},
                           {"label": "Opp2 B Removal", "file": "opp2_B-Removal.dck", "likelihood": 0.25,
                            "colors": "B", "plan": "Kill everything."}]}

    def test_chat_prompt_has_both_pools_every_deck_and_plan_and_the_analysis(self):
        opp_pool = {"Lightning Bolt": POOL["Lightning Bolt"]}
        prompt = sealed_sim.chat_system_prompt(POOL, opp_pool, self.chat_plan())
        self.assertTrue(prompt.startswith(sealed_sim.CHAT_ROLE))
        for text in (sealed_sim.pool_to_text(POOL, "MY POOL"), sealed_sim.pool_to_text(opp_pool, "OPPONENT'S POOL"),
                     "Green is deep.", "## Me1 RG Landfall (RG)\nRamp and stomp.",
                     "## Opp1 WU Fliers (WU) - likelihood 75%\nFly over.",
                     "## Opp2 B Removal (B) - likelihood 25%\nKill everything."):
            self.assertIn(text, prompt)

    def test_chat_prompt_holds_no_user_details_or_file_names_and_is_stable(self):
        plan = self.chat_plan()
        before = json.dumps(plan)
        prompt = sealed_sim.chat_system_prompt(POOL, POOL, plan)
        for text in ("alice", "@", ".dck"):
            self.assertNotIn(text, prompt)
        self.assertEqual(json.dumps(plan), before)
        self.assertEqual(sealed_sim.chat_system_prompt(POOL, POOL, plan), prompt)  # same bytes keep the cache warm

    def test_chat_turn_never_sends_emails_or_handles_from_included_text(self):
        plan = self.chat_plan()
        plan["analysis"] = "Built for player@example.invalid. Green is deep."
        plan["mine"][0]["plan"] = "Ramp and stomp, says @someone"
        plan["theirs"][0]["label"] = "Opp1 WU Fliers by @rival"
        plan["theirs"][1]["plan"] = "Kill everything. Ask rival@ or @"
        # A card Scryfall didn't know keeps the name typed in the pool file.
        entry = {"qty": 1, "name": "Card from owner@example.invalid", "set": "", "number": "", "id": ""}
        opp_pool = sealed_sim.build_pool([entry], {"by_id": {}, "by_name": {}})
        prompt = sealed_sim.chat_system_prompt(POOL, opp_pool, plan)
        sealed_sim.chat_turn([{"role": "user", "content": "hi"}], prompt, "model", self.KEY)
        sent = json.loads(self.calls[0][1])["system"][0]["text"]
        self.assertNotIn("@", sent)
        for text in ("Built for [removed] Green is deep.", "Ramp and stomp, says [removed]",
                     "## Opp1 WU Fliers by [removed] (WU)", "Kill everything. Ask [removed] or [removed]",
                     "1x Card from [removed] |"):
            self.assertIn(text, sent)

    def test_chat_prompt_keeps_long_words_and_the_spacing_around_a_removed_one(self):
        long_word = "x" * 50_000  # an unanchored "@" pattern takes quadratic time on this
        plan = self.chat_plan()
        plan["analysis"] = f"{long_word}\nBuilt for player@example.invalid today"
        prompt = sealed_sim.chat_system_prompt(POOL, POOL, plan)
        self.assertIn(f"=== ANALYSIS ===\n{long_word}\nBuilt for [removed] today\n", prompt)


class DeckBuildingCliTest(TempDirTest):
    """build through main(): a reply without decks, and the schema --manual writes into prompt.md."""
    KEY = "sk-ant-dummy-build-key"

    def setUp(self):
        super().setUp()
        self.calls, self.out, self.err = [], io.StringIO(), io.StringIO()
        # Horta is cached and basics are never looked up, so Scryfall is not needed.
        (self.dir / "run").mkdir()
        (self.dir / "run" / "card_cache.json").write_text(
            json.dumps({"by_id": {}, "by_name": {"horta": HORTA}}), encoding="utf-8")
        self.pool = self.write("pool.txt", "2 Horta\n8 Forest\n")
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": self.KEY}),
                  mock.patch.object(sys, "stdout", self.out),
                  mock.patch.object(sys, "stderr", self.err)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        self.assertEqual(url, sealed_sim.ANTHROPIC_URL)
        self.calls.append((payload, headers))
        return self.reply

    def run_build(self, *extra):
        argv = ["sealed_sim.py", "build", "--mine", str(self.pool), "--opp", str(self.pool),
                "--out", str(self.dir / "run"), *extra]
        with mock.patch.object(sys, "argv", argv):
            sealed_sim.main()

    def test_replies_without_submit_decks_stop_after_three_requests_and_never_show_the_key(self):
        # With tool_choice auto, Claude may answer in text only. It's asked again within the build's 3 requests.
        self.reply = {"content": [{"type": "text", "text": "Here are my thoughts."}], "stop_reason": "end_turn",
                      "usage": {"input_tokens": 10, "output_tokens": 5}}
        with self.assertRaises(SystemExit) as cm:
            self.run_build()
        self.assertEqual(cm.exception.code, "Claude gave no decks in its last reply, after 3 requests. "
                                            "Try the build again.")
        self.assertEqual(len(self.calls), 3)
        for payload, headers in self.calls:
            self.assertEqual(headers["x-api-key"], self.KEY)  # the key goes in the header only
        written = "".join(p.read_text(encoding="utf-8") for p in self.dir.rglob("*") if p.is_file())
        self.assertNotIn(self.KEY, json.dumps([payload for payload, _ in self.calls]) + cm.exception.code
                         + self.out.getvalue() + self.err.getvalue() + written)

    def test_a_reply_without_decks_that_asking_again_cannot_fix_stops_at_once_in_plain_words(self):
        refused = "Claude refused to build these decks."
        cut_off = "Claude's reply was cut off at the length limit before it gave the decks. Try the build again."
        too_long = "Claude's reply was cut off before it gave the decks, because the request is too long for Claude."
        ended = "Claude's reply ended without the decks. Try the build again."
        text = {"type": "text", "text": "My pool has"}
        thinking = {"type": "thinking", "thinking": "Hm.", "signature": "sig"}
        for stop, content, message in (
                ("refusal", [], refused),
                ("refusal", [{"type": "text", "text": "I can't"}], refused),
                ("max_tokens", [text], cut_off),
                ("max_tokens", [thinking], cut_off),
                ("model_context_window_exceeded", [text], too_long),
                ("model_context_window_exceeded", [], too_long),
                ("end_turn", [], ended),  # asked again, it would be an empty turn, which the API refuses
                ("end_turn", [thinking, {"type": "text", "text": " \n"}], ended),
                ("end_turn", [thinking], ended),
                (None, [text], ended),  # no stop_reason
                ("pause_turn", [text], ended)):  # one the build doesn't expect
            with self.subTest(stop=stop, content=content):
                self.calls.clear()
                self.reply = {"content": content, "usage": {"input_tokens": 10, "output_tokens": 5}}
                if stop:
                    self.reply["stop_reason"] = stop
                with self.assertRaises(SystemExit) as cm:
                    self.run_build()
                self.assertEqual((cm.exception.code, len(self.calls)), (message, 1))

    def test_an_unusable_key_ends_in_a_plain_message_without_a_request_or_the_key(self):
        self.reply = {"content": []}
        for key in UNUSABLE_KEYS:
            with self.subTest(key=key), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": key}):
                self.calls.clear()
                with self.assertRaises(SystemExit) as cm:
                    self.run_build()
                self.assertEqual(cm.exception.code, UNUSABLE_KEY_ERROR)
                self.assertEqual(self.calls, [])
        written = "".join(p.read_text(encoding="utf-8") for p in self.dir.rglob("*") if p.is_file())
        shown = self.out.getvalue() + self.err.getvalue() + written
        for part in ("sk-ant-", "fake-key"):
            self.assertNotIn(part, shown)

    def test_manual_prompt_shows_the_strict_schema_but_not_the_strict_flag(self):
        self.run_build("--manual")
        text = (self.dir / "run" / "prompt.md").read_text(encoding="utf-8")
        self.assertIn(json.dumps(sealed_sim.SUBMIT_TOOL["input_schema"], indent=1), text)
        self.assertEqual(text.count('"additionalProperties": false'), 5)
        self.assertNotIn('"strict"', text)
        self.assertEqual(self.calls, [])


class BuildCommandTest(TempDirTest):
    """The build command end to end: its requests byte for byte, the files it writes and what it prints."""
    KEY = "sk-ant-dummy-build-key"

    def setUp(self):
        super().setUp()
        self.run_dir = self.dir / "run"
        self.mine = self.write("mine.csv", "Quantity,Name,Scryfall ID\n2,Horta,id-1\n8,Forest,\n")
        self.opp = self.write("opp.txt", "1 Lightning Bolt\n")
        self.calls, self.replies, self.out = [], [], io.StringIO()
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.object(sealed_sim.time, "sleep"),
                  mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": self.KEY}),
                  mock.patch.object(sys, "stdout", self.out)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        self.calls.append((url, json.dumps(payload), headers, timeout))  # as sent: the messages grow afterwards
        if url == sealed_sim.SCRYFALL_COLLECTION:
            card = {"cmc": 4, "type_line": "Creature", "rarity": "common", "color_identity": ["G"],
                    "oracle_text": "Trample", "power": "4", "toughness": "4"}
            return {"data": [dict(card, id="id-1", name="Horta", mana_cost="{3}{G}"),
                             dict(card, id="id-2", name="Lightning Bolt", mana_cost="{R}")]}
        n, reply = len(self.calls), self.replies.pop(0)
        if "content" in reply:  # a whole reply, not decks
            return reply
        return {"content": [{"type": "text", "text": f"Thoughts {n}"},
                            {"type": "tool_use", "id": f"call-{n}", "name": "submit_decks", "input": reply}],
                "usage": {"input_tokens": 100 * n, "output_tokens": n}}

    def result(self, my_card="horta", hortas=2, opp_forests=39):
        """Claude's decks. The pool writes the card "Horta": the deck check corrects my_card to that."""
        def deck(name, count, card, forests, **more):
            return {"name": name, "colors": "G", "likelihood": 0.5, "plan": f"{name} wins.",
                    "main": [{"count": count, "name": card}, {"count": forests, "name": "Forest"}], **more}
        return {"analysis": "Green is deep.",
                "my_decks": [deck("Stompy", hortas, my_card, 38, sideboard_notes="More Hortas.")],
                "opponent_decks": [deck(name, 1, "Lightning Bolt", opp_forests) for name in ("Burn", "Bolts")]}

    def build(self, *extra):
        argv = ["sealed_sim.py", "build", "--mine", str(self.mine), "--opp", str(self.opp),
                "--out", str(self.run_dir), "--model", "some-model", "--notes", "They like red.", *extra]
        with mock.patch.object(sys, "argv", argv):
            sealed_sim.main()

    def check_requests(self, *fixes):
        """One Scryfall lookup, then one Claude request and one more for each (result sent back, its problems)."""
        self.assertEqual(self.calls[0], (
            sealed_sim.SCRYFALL_COLLECTION,
            json.dumps({"identifiers": [{"id": "id-1"}, {"name": "Lightning Bolt"}]}),
            {"User-Agent": sealed_sim.USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"},
            60))
        prompt = ("=== MY POOL: 2 cards, plus unlimited basic lands ===\n"
                  "2x Horta | {3}{G} | Creature | 4/4 | common | Trample\n\n"
                  "=== OPPONENT'S POOL: 1 cards, plus unlimited basic lands ===\n"
                  "1x Lightning Bolt | {R} | Creature | 4/4 | common | Trample\n\n"
                  "Extra notes from the user:\nThey like red.\n\n"
                  "Build 2-3 decks for MY POOL and predict the opponent's 2-3 most likely decks.")
        messages = [{"role": "user", "content": prompt}]
        for n, (result, problems) in enumerate(fixes, 2):
            messages += [
                {"role": "assistant", "content": [
                    {"type": "text", "text": f"Thoughts {n}"},
                    {"type": "tool_use", "id": f"call-{n}", "name": "submit_decks", "input": result}]},
                {"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": f"call-{n}", "is_error": True,
                    "content": "These decks break the pool rules:\n- " + "\n- ".join(problems)
                               + "\nFix them and call submit_decks again with all decks."}]}]
        expected = [(sealed_sim.ANTHROPIC_URL,
                     json.dumps({"model": "some-model", "max_tokens": 16000, "system": sealed_sim.SYSTEM_PROMPT,
                                 "tools": [sealed_sim.SUBMIT_TOOL], "tool_choice": {"type": "auto"},
                                 "messages": messages[:1 + 2 * i]}),
                     {"x-api-key": self.KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                     600) for i in range(len(fixes) + 1)]
        self.assertEqual(self.calls[1:], expected)

    def files(self):
        return {p.relative_to(self.run_dir).as_posix(): p.read_text(encoding="utf-8")
                for p in self.run_dir.rglob("*") if p.is_file()}

    START = ("Fetching card text from Scryfall...\n  Scryfall: looking up 2 cards...\n"
             "Asking some-model to build the decks (this can take a minute or two)...\n")

    def finish_text(self):
        return ("\nAnalysis:\nGreen is deep.\n\nWrote 1 of your decks and 2 opponent decks to "
                f"{self.run_dir / 'decks'}\nRead {self.run_dir / 'decks.md'} to review them before simulating.\n")

    def test_a_clean_build(self):
        self.replies = [self.result()]
        self.build()
        self.check_requests()
        self.assertEqual(self.out.getvalue(), self.START + "  tokens used: 200 in, 2 out\n" + self.finish_text())
        files = self.files()
        self.assertEqual(sorted(files), ["card_cache.json", "claude_reply.json", "decks.md", "decks/me1_Stompy.dck",
                                         "decks/opp1_Burn.dck", "decks/opp2_Bolts.dck", "plan.json", "pools.json"])
        self.assertEqual(json.loads(files["claude_reply.json"]), self.result())
        self.assertEqual({side: {name: card["qty"] for name, card in pool.items()}
                          for side, pool in json.loads(files["pools.json"]).items()},
                         {"mine": {"Horta": 2}, "theirs": {"Lightning Bolt": 1}})
        self.assertEqual(files["decks/me1_Stompy.dck"],
                         "[metadata]\nName=Me1-Stompy\n[Main]\n2 Horta\n38 Forest\n[Sideboard]\n")
        plan = json.loads(files["plan.json"])
        self.assertEqual([d["label"] for d in plan["mine"] + plan["theirs"]], ["Me1 Stompy", "Opp1 Burn", "Opp2 Bolts"])
        self.assertNotIn(self.KEY, "".join(files.values()) + self.out.getvalue())

    def test_a_build_fixed_on_the_second_try(self):
        self.replies = [self.result(hortas=3), self.result()]
        self.build()
        problem = "My deck 'Stompy': 3x \"Horta\" but the pool only has 2"
        self.check_requests((self.result("Horta", hortas=3), [problem]))
        self.assertEqual(self.out.getvalue(),
                         self.START + "  tokens used: 200 in, 2 out\n  Fixing deck problems:\n    " + problem
                         + "\n  tokens used: 300 in, 3 out\n" + self.finish_text())
        files = self.files()
        self.assertEqual(json.loads(files["claude_reply.json"]), self.result())
        self.assertIn("\n2 Horta\n", files["decks/me1_Stompy.dck"])

    def test_each_reply_is_checked_once(self):
        self.replies = [self.result(hortas=3), self.result()]
        with mock.patch.object(sealed_sim, "validate_all", wraps=sealed_sim.validate_all) as check:
            self.build()
        self.assertEqual(check.call_count, 2)
        self.assertIn("plan.json", self.files())

    def test_a_deck_without_a_name_or_with_a_count_below_1_is_sent_back_to_be_fixed(self):
        bad = self.result("Horta")
        del bad["my_decks"][0]["name"]
        bad["opponent_decks"][1]["main"].append({"count": -1, "name": "Mountain"})
        self.replies = [bad, self.result()]
        self.build()
        self.check_requests((bad, ["My deck 1: has no name",
                                   "Opponent deck 'Bolts': -1x \"Mountain\": every count must be at least 1"]))
        self.assertEqual(json.loads(self.files()["claude_reply.json"]), self.result())

    def test_fields_of_the_wrong_type_are_sent_back_to_be_fixed(self):
        bad = self.result("Horta")
        bad["opponent_decks"][0]["plan"] = None
        bad["opponent_decks"][1]["likelihood"] = 10 ** 400
        self.replies = [bad, self.result()]
        self.build()
        self.check_requests((bad, ["Opponent deck 'Burn': plan is not text",
                                   f"Opponent deck 'Bolts': likelihood {10 ** 400} is not a number (0 to 1)"]))
        self.assertEqual(json.loads(self.files()["claude_reply.json"]), self.result())

    def test_a_reply_in_plain_text_is_asked_again_for_the_decks(self):
        # The default model can't be made to use the tool, so it may answer in text and end normally.
        text_only = {"content": [{"type": "thinking", "thinking": "Hm.", "signature": "sig"},
                                 {"type": "text", "text": "Stompy looks best."}],
                     "stop_reason": "end_turn", "usage": {"input_tokens": 10, "output_tokens": 5}}
        self.replies = [text_only, self.result()]
        self.build()
        requests = [json.loads(body) for url, body, *_ in self.calls if url == sealed_sim.ANTHROPIC_URL]
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[1]["messages"][1:], [
            {"role": "assistant", "content": text_only["content"]},
            {"role": "user", "content": "Your reply had no decks. Call submit_decks with all decks."}])
        self.assertEqual(self.out.getvalue(),
                         self.START + "  tokens used: 10 in, 5 out\n  No decks in Claude's reply; asking again.\n"
                         + "  tokens used: 300 in, 3 out\n" + self.finish_text())
        self.assertEqual(json.loads(self.files()["claude_reply.json"]), self.result())

    def test_a_refused_or_cut_off_reply_stops_even_with_decks_and_saves_nothing(self):
        # Its submit_decks call may be incomplete, and fixing it would be billed again.
        for stop, message in (
                ("refusal", "Claude refused to build these decks."),
                ("max_tokens", "Claude's reply was cut off at the length limit before it gave the decks. "
                               "Try the build again."),
                ("model_context_window_exceeded",
                 "Claude's reply was cut off before it gave the decks, because the request is too long for Claude.")):
            for decks in (self.result(opp_forests=38), self.result()):
                with self.subTest(stop=stop, decks=decks):
                    self.calls.clear()
                    self.replies = [{"content": [{"type": "tool_use", "id": "call-1", "name": "submit_decks",
                                                  "input": decks}],
                                     "stop_reason": stop, "usage": {"input_tokens": 10, "output_tokens": 5}}]
                    steps, error = self.build_decks()
                    self.assertEqual(str(error), message)
                    self.assertEqual([url for url, *_ in self.calls].count(sealed_sim.ANTHROPIC_URL), 1)
                    self.assertEqual(sorted(self.files()), ["card_cache.json", "pools.json"])

    def test_two_replies_in_text_then_decks_with_problems_count_three_attempts(self):
        text_only = {"content": [{"type": "text", "text": "Stompy looks best."}], "stop_reason": "end_turn",
                     "usage": {"input_tokens": 10, "output_tokens": 5}}
        self.replies = [text_only, text_only, self.result(opp_forests=38)]
        steps, error = self.build_decks()
        problems = [f"Opponent deck '{name}': only 39 cards (needs at least 40)" for name in ("Burn", "Bolts")]
        self.assertEqual(error.problems, problems)
        self.assertEqual(str(error), "Claude's decks still had problems after three attempts:\n  "
                         + "\n  ".join(problems))
        requests = [json.loads(body) for url, body, *_ in self.calls if url == sealed_sim.ANTHROPIC_URL]
        self.assertEqual(len(requests), 3)
        ask_again = [{"role": "assistant", "content": text_only["content"]},
                     {"role": "user", "content": "Your reply had no decks. Call submit_decks with all decks."}]
        self.assertEqual(requests[2]["messages"][1:], ask_again * 2)

    def test_a_build_that_fails_three_times(self):
        self.replies = [self.result(opp_forests=38) for _ in range(3)]
        problems = [f"Opponent deck '{name}': only 39 cards (needs at least 40)" for name in ("Burn", "Bolts")]
        with self.assertRaises(SystemExit) as cm:
            self.build()
        self.assertEqual(cm.exception.code,
                         "Claude's decks still had problems after three attempts:\n  " + "\n  ".join(problems))
        self.check_requests(*[(self.result("Horta", opp_forests=38), problems)] * 2)
        fixing = "  Fixing deck problems:\n    " + "\n    ".join(problems) + "\n"
        self.assertEqual(self.out.getvalue(), self.START + "  tokens used: 200 in, 2 out\n" + fixing
                         + "  tokens used: 300 in, 3 out\n" + fixing + "  tokens used: 400 in, 4 out\n")
        self.assertEqual(sorted(self.files()), ["card_cache.json", "claude_reply.json", "pools.json"])

    def test_the_command_line_warns_about_a_card_without_text_and_goes_on(self):
        self.opp.write_text("1 Lightning Bolt\n1 Gornn\n1 Gornn\n", encoding="utf-8")  # Scryfall doesn't return it
        self.replies = [self.result()]
        self.build()
        out = self.out.getvalue()
        self.assertIn("  WARNING: no card text found for Gornn (in opp.txt)\nAsking some-model", out)
        self.assertEqual(out.count("Gornn"), 1)
        self.assertEqual([url for url, *_ in self.calls], [sealed_sim.SCRYFALL_COLLECTION, sealed_sim.ANTHROPIC_URL])
        self.assertIn("2x Gornn | ? | ? | (card text not found)", self.calls[1][1])
        self.assertIn("plan.json", self.files())

    def test_a_pool_that_cannot_be_read_is_a_message_and_nothing_is_fetched(self):
        self.mine.write_text("Quantity,Name\n1,Horta,extra\n", encoding="utf-8")
        for path in (self.mine, self.dir / "gone.csv"):
            self.mine = path
            with self.subTest(path.name), self.assertRaises(SystemExit) as cm:
                self.build()
            self.assertIn(path.name, str(cm.exception.code))
        self.assertEqual(self.calls, [])

    def test_a_damaged_card_cache_is_looked_up_again_and_saved_whole(self):
        # Like the desktop app: the same lookups as a first build, a short note, and the build goes on.
        self.run_dir.mkdir()
        for damaged in (b'{"by_id": {', b'{"by_id": {}}', b"[]", "{\"by_name\": {\"\xc6ther\"".encode("cp1252")):
            with self.subTest(damaged):
                self.calls.clear()
                self.out.truncate(0)
                self.out.seek(0)
                (self.run_dir / "card_cache.json").write_bytes(damaged)
                self.replies = [self.result()]
                self.build()
                self.check_requests()
                self.assertEqual(self.out.getvalue(), (
                    "Fetching card text from Scryfall...\n"
                    "  card_cache.json was damaged; looking the cards up again.\n"
                    "  Scryfall: looking up 2 cards...\n"
                    "Asking some-model to build the decks (this can take a minute or two)...\n"
                    "  tokens used: 200 in, 2 out\n" + self.finish_text()))
                cache = json.loads(self.files()["card_cache.json"])
                self.assertEqual((sorted(cache), sorted(cache["by_id"])), (["by_id", "by_name"], ["id-1", "id-2"]))
                self.assertIn("plan.json", self.files())

    def test_a_damaged_card_cache_that_is_a_link_stops_before_any_lookup_and_its_target_stays(self):
        self.run_dir.mkdir()
        cache, target = self.run_dir / "card_cache.json", self.dir / "not a cache.txt"
        for kind in ("symbolic link", "hard link"):
            with self.subTest(kind):
                target.write_bytes(b"someone's notes \x00\xff")
                cache.unlink(missing_ok=True)
                try:
                    os.link(target, cache) if kind == "hard link" else cache.symlink_to(target)
                except OSError:
                    self.skipTest(f"This user can't make a {kind}")
                with self.assertRaises(SystemExit) as cm:
                    self.build()
                self.assertEqual(cm.exception.code, f"{cache} is damaged, and it's a link or not a plain file, "
                                                    "so it isn't replaced.\nRemove or replace it, then build again.")
                self.assertEqual(target.read_bytes(), b"someone's notes \x00\xff")
                self.assertEqual(self.calls, [])  # no lookup on Scryfall, no request to Claude
                # A whole cache behind a link is read and saved through it, as before.
                target.write_text('{"by_id": {}, "by_name": {}}', encoding="utf-8")
                self.replies = [self.result()]
                self.build()
                self.check_requests()
                self.assertEqual(sorted(json.loads(target.read_text(encoding="utf-8"))["by_id"]), ["id-1", "id-2"])
                self.calls.clear()

    def test_a_card_cache_that_is_a_folder_or_another_special_file_stops_without_being_opened(self):
        cache = self.run_dir / "card_cache.json"
        real_stat, real_read = Path.stat, Path.read_text

        def fifo_stat(path, *args, **kwargs):  # a FIFO's read can wait for a writer forever
            if path == cache:
                return os.stat_result((stat.S_IFIFO | 0o644, 0, 0, 1, 0, 0, 0, 0, 0, 0))
            return real_stat(path, *args, **kwargs)

        def no_cache_read(path, *args, **kwargs):
            if path == cache:
                raise AssertionError("the card cache was opened")
            return real_read(path, *args, **kwargs)
        for kind in ("folder", "FIFO"):
            with self.subTest(kind):
                shutil.rmtree(self.run_dir, ignore_errors=True)
                if kind == "folder":
                    cache.mkdir(parents=True)
                    special = contextlib.nullcontext()
                else:
                    self.run_dir.mkdir()
                    cache.write_text('{"by_id": {}, "by_name": {}}', encoding="utf-8")
                    special = mock.patch.object(Path, "stat", fifo_stat)
                with special, mock.patch.object(Path, "read_text", no_cache_read), \
                        self.assertRaises(SystemExit) as cm:
                    self.build()
                self.assertEqual(cm.exception.code, f"{cache} is damaged, and it's a link or not a plain file, "
                                                    "so it isn't replaced.\nRemove or replace it, then build again.")
                self.assertEqual(self.calls, [])  # no lookup on Scryfall, no request to Claude

    def old_decks(self, name):
        path = self.run_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")

    def test_the_command_line_replaces_decks(self):
        for name in ("plan.json", "decks/me1_Stompy.dck"):
            self.old_decks(name)
        self.replies = [self.result()]
        self.build()
        self.check_requests()
        self.assertNotIn("old", self.files().values())

    def build_decks(self):
        """The same build through the function the desktop app calls. Returns (progress steps, SimError or None)."""
        steps, error = [], None
        try:
            sealed_sim.build_decks(self.mine, self.opp, self.run_dir, "some-model", "They like red.",
                                   progress=lambda *step: steps.append((*step, len(self.calls))))
        except sealed_sim.SimError as err:
            error = err
        return steps, error

    def test_progress_tells_each_step_as_it_is_reached(self):
        self.replies = [self.result(hortas=3), self.result()]
        steps, error = self.build_decks()
        self.assertIsNone(error)
        # Each with the requests made so far: the step is told before the wait it's about. My 8 Forests count.
        self.assertEqual(steps, [("pools", (10, 1), 0), ("cards", None, 1), ("building", None, 1),
                                 ("building", None, 2), ("checked", None, 3)])
        self.check_requests(
            (self.result("Horta", hortas=3), ["My deck 'Stompy': 3x \"Horta\" but the pool only has 2"]))
        self.assertIn("plan.json", self.files())

    def test_the_error_after_two_fixes_also_lists_the_problems(self):
        self.replies = [self.result(opp_forests=38) for _ in range(3)]
        steps, error = self.build_decks()
        self.assertEqual(error.problems, [f"Opponent deck '{name}': only 39 cards (needs at least 40)"
                                          for name in ("Burn", "Bolts")])
        self.assertEqual(str(error), "Claude's decks still had problems after three attempts:\n  "
                         + "\n  ".join(error.problems))
        self.assertEqual([name for name, *_ in steps], ["pools", "cards"] + ["building"] * 3)
        self.assertEqual(sealed_sim.SimError("Other").problems, [])

    def test_the_desktop_apps_key_is_used_instead_of_the_environments(self):
        self.replies = [self.result()]
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-some-other-key"}):
            sealed_sim.build_decks(self.mine, self.opp, self.run_dir, "some-model", "They like red.", api_key=self.KEY)
        self.check_requests()

    def test_a_missing_key_stops_before_claude_is_asked_and_manual_needs_none(self):
        with mock.patch.dict(os.environ):
            del os.environ["ANTHROPIC_API_KEY"]
            with self.assertRaises(SystemExit) as cm:
                self.build()
            self.assertEqual(cm.exception.code, "Set the ANTHROPIC_API_KEY environment variable, or use --manual.")
            self.assertEqual(sorted(self.files()), ["card_cache.json", "pools.json"])
            self.out.truncate(0)
            self.out.seek(0)
            self.build("--manual")
        self.assertEqual([url for url, *_ in self.calls], [sealed_sim.SCRYFALL_COLLECTION])  # the second time: cached
        self.assertEqual(sorted(self.files()), ["card_cache.json", "pools.json", "prompt.md"])
        self.assertEqual(self.out.getvalue(), (
            "Fetching card text from Scryfall...\n"
            f"\nWrote {self.run_dir / 'prompt.md'}. Paste it into a Claude chat, save the JSON reply as "
            f"a file, then run:\n  python sealed_sim.py import --out {self.run_dir} --reply reply.json\n"))


class SlimCardTest(unittest.TestCase):
    def test_single_faced_card(self):
        card = {"name": "Horta", "mana_cost": "{3}{G}", "cmc": 4.0,
                "type_line": "Creature — Horta", "oracle_text": "Trample\nWard {2}",
                "power": "4", "toughness": "4", "rarity": "common", "color_identity": ["G"]}
        self.assertEqual(sealed_sim.slim_card(card), {
            "name": "Horta", "cost": "{3}{G}", "mv": 4.0, "type": "Creature — Horta",
            "pt": "4/4", "rarity": "common", "colors": "G", "text": "Trample / Ward {2}"})

    def test_transform_card_uses_front_face_name(self):
        card = {"name": "Delver of Secrets // Insectile Aberration", "layout": "transform",
                "cmc": 1.0, "type_line": "Creature — Human Wizard // Creature — Human Insect",
                "rarity": "common", "color_identity": ["U"],
                "card_faces": [
                    {"name": "Delver of Secrets", "mana_cost": "{U}",
                     "oracle_text": "Look at the top card.", "power": "1", "toughness": "1"},
                    {"name": "Insectile Aberration", "mana_cost": "",
                     "oracle_text": "Flying", "power": "3", "toughness": "2"}]}
        slim = sealed_sim.slim_card(card)
        self.assertEqual(slim["name"], "Delver of Secrets")
        self.assertEqual(slim["cost"], "{U}")
        self.assertEqual(slim["pt"], "1/1 // 3/2")
        self.assertEqual(slim["text"], "Look at the top card. // Flying")

    def test_split_card_keeps_full_name_and_colorless_is_c(self):
        card = {"name": "Fire // Ice", "layout": "split", "mana_cost": "{1}{R} // {1}{U}",
                "cmc": 4.0, "type_line": "Instant // Instant", "rarity": "uncommon",
                "color_identity": [],
                "card_faces": [{"name": "Fire", "mana_cost": "{1}{R}", "oracle_text": "Deal 2."},
                               {"name": "Ice", "mana_cost": "{1}{U}", "oracle_text": "Tap."}]}
        slim = sealed_sim.slim_card(card)
        self.assertEqual(slim["name"], "Fire // Ice")
        self.assertEqual(slim["cost"], "{1}{R} // {1}{U}")
        self.assertEqual(slim["colors"], "C")
        self.assertEqual(slim["pt"], "")


HORTA = {"name": "Horta", "cost": "{3}{G}", "mv": 4, "type": "Creature", "pt": "4/4",
         "rarity": "common", "colors": "G", "text": "Trample"}


class BuildPoolTest(unittest.TestCase):
    def test_combines_rows_skips_basics_and_marks_unknown_cards(self):
        entries = [
            {"qty": 2, "name": "Horta", "set": "", "number": "", "id": "id-1"},
            {"qty": 1, "name": "horta", "set": "", "number": "", "id": ""},
            {"qty": 5, "name": "Forest", "set": "", "number": "", "id": ""},
            {"qty": 1, "name": "Mystery Card", "set": "", "number": "", "id": ""},
        ]
        # A distinct by-name record proves the first row's ID lookup wins.
        cache = {"by_id": {"id-1": HORTA}, "by_name": {"horta": dict(HORTA, text="By-name record")}}
        self.assertEqual(sealed_sim.build_pool(entries, cache), {
            "Horta": {"qty": 3, "card": HORTA},
            "Mystery Card": {"qty": 1, "card": {
                "name": "Mystery Card", "cost": "?", "mv": 0, "type": "?", "pt": "",
                "rarity": "", "colors": "?", "text": "(card text not found)"}},
        })


def scryfall_card(name, text, **more):
    return {"id": f"id-{name}", "name": name, "mana_cost": "{1}", "cmc": 1, "type_line": "Instant",
            "rarity": "rare", "color_identity": ["W"], "oracle_text": text, **more}


SEANCE = scryfall_card("Séance", "At the beginning of each upkeep, you may exile a creature card.")
FIRE_ICE = scryfall_card("Fire // Ice", "", layout="split", card_faces=[
    {"name": "Fire", "mana_cost": "{1}{R}", "oracle_text": "Fire deals 2 damage divided as you choose."},
    {"name": "Ice", "mana_cost": "{1}{U}", "oracle_text": "Tap target permanent.\nDraw a card."}])
FIRE_ICE_TEXT = "Fire deals 2 damage divided as you choose. // Tap target permanent. / Draw a card."
VAULT = scryfall_card("Lim-Dûl's Vault", "Look at the top five cards of your library.")
UGIN = scryfall_card("Ugin, the Spirit Dragon", "+2: Ugin deals 3 damage to any target.")
DELVER = scryfall_card("Delver of Secrets // Insectile Aberration", "", layout="transform", card_faces=[
    {"name": "Delver of Secrets", "mana_cost": "{U}", "oracle_text": "Look at the top card."},
    {"name": "Insectile Aberration", "mana_cost": "", "oracle_text": "Flying"}])


class CardLookupTest(TempDirTest):
    """Which text each pool card gets from what Scryfall (stubbed) returns for the identifiers sent."""
    # Scryfall's answer for each identifier's values. It finds a two-part card by its first part only.
    SCRYFALL = {("dka", "20"): SEANCE, ("Seance",): SEANCE, ("mh2", "290"): FIRE_ICE, ("Fire",): FIRE_ICE,
                ("Lim-Dul's Vault",): VAULT, ("m21", "1"): UGIN, ("isd", "51"): DELVER}

    def setUp(self):
        super().setUp()
        self.sent, self.out = [], io.StringIO()
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.object(sealed_sim.time, "sleep"),
                  mock.patch.object(sys, "stdout", self.out)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        self.assertEqual(url, sealed_sim.SCRYFALL_COLLECTION)
        self.sent += payload["identifiers"]
        found = [(ident, self.SCRYFALL.get(tuple(ident.values()))) for ident in payload["identifiers"]]
        return {"data": [card for _, card in found if card], "not_found": [ident for ident, card in found if not card]}

    def texts(self, pool):
        """{name: card text} of my pool when it's these lines; the opponent's has only basics."""
        run = self.dir / "run"
        shutil.rmtree(run, ignore_errors=True)  # no cache
        mine, _ = sealed_sim.prepare_pools(self.write("mine.txt", pool), self.write("opp.txt", "8 Forest\n"), run)
        return {name: row["card"]["text"] for name, row in mine.items()}

    def test_a_card_scryfall_spells_otherwise_gets_its_text_under_the_pool_files_name(self):
        for line, sent, name, text in (
                ("1 Seance (DKA) 20", {"set": "dka", "collector_number": "20"}, "Seance", SEANCE["oracle_text"]),
                ("1 Fire/Ice (MH2) 290", {"set": "mh2", "collector_number": "290"}, "Fire/Ice", FIRE_ICE_TEXT),
                ("1 Seance", {"name": "Seance"}, "Seance", SEANCE["oracle_text"]),
                ("1 Lim-Dul's Vault", {"name": "Lim-Dul's Vault"}, "Lim-Dul's Vault", VAULT["oracle_text"])):
            with self.subTest(line):
                self.sent.clear()
                self.assertEqual(self.texts(line), {name: text})
                self.assertEqual(self.sent, [sent])

    def test_another_card_for_a_wrong_collector_number_gives_no_text(self):
        self.assertEqual(self.texts("1 Seance\n1 Shock (M21) 1\n"),
                         {"Seance": SEANCE["oracle_text"], "Shock": "(card text not found)"})
        self.assertNotIn("Ugin", (self.dir / "run" / "pools.json").read_text(encoding="utf-8"))
        self.assertIn("  WARNING: no card text found for Shock (in mine.txt)\n", self.out.getvalue())

    def test_a_two_part_name_alone_is_looked_up_by_its_first_part(self):
        self.assertEqual(self.texts("1 Fire // Ice\n"), {"Fire // Ice": FIRE_ICE_TEXT})
        self.assertEqual(self.sent, [{"name": "Fire"}])

    def test_a_card_forge_knows_by_its_front_face_keeps_that_name_in_every_spelling(self):
        main = [{"name": "Delver of Secrets", "count": 1}, {"name": "Island", "count": 39}]
        for spelling in ("Delver of Secrets//Insectile Aberration", "Delver of Secrets // Insectile Aberration"):
            with self.subTest(spelling):
                self.assertEqual(self.texts(f"1 {spelling} (ISD) 51\n"),
                                 {"Delver of Secrets": "Look at the top card. // Flying"})
                run = self.dir / "run"
                pool = json.loads((run / "pools.json").read_text(encoding="utf-8"))["mine"]
                self.assertEqual(sealed_sim.validate_deck({"main": main}, pool), [])
                sealed_sim.write_decks({"my_decks": [{"name": "Tempo", "main": main}], "opponent_decks": []}, run)
                # The listing, so the name's case matters on Windows too
                self.assertEqual([file.name for file in (run / "decks").iterdir()], ["me1_Tempo.dck"])
                self.assertIn("\n1 Delver of Secrets\n", (run / "decks" / "me1_Tempo.dck").read_text(encoding="utf-8"))

    def warnings(self):
        return [line for line in self.out.getvalue().splitlines() if "WARNING" in line]

    def both(self, mine, opp):
        """{name: card text} of both pools, but the fillers, from these lines, using the cache there is."""
        self.out.truncate(0)
        self.out.seek(0)
        pools = sealed_sim.prepare_pools(self.write("mine.txt", mine), self.write("opp.txt", opp), self.dir / "run")
        return {name: row["card"]["text"] for pool in pools for name, row in pool.items()
                if not name.startswith("Filler")}

    def test_a_wrong_set_and_number_gets_the_text_of_its_name_found_by_any_line_in_any_request(self):
        fillers = "".join(f"1 Filler {n}\n" for n in range(74))  # pushes the next pool's line into a second request
        self.SCRYFALL = {**self.SCRYFALL, **{(f"Filler {n}",): scryfall_card(f"Filler {n}", "") for n in range(74)}}
        wrong, right = "1 Seance (M21) 1\n", "1 Séance (DKA) 20\n"  # Scryfall returns Ugin for the wrong one
        found = {"Seance": SEANCE["oracle_text"], "Séance": SEANCE["oracle_text"]}
        for mine, opp, texts, warnings in (
                (wrong, right, found, []), (right, wrong, found, []),
                (wrong + fillers, right, found, []), (right + fillers, wrong, found, []),
                ("1 Shock (M21) 1\n" + fillers, right, {"Shock": sealed_sim.NO_TEXT, "Séance": SEANCE["oracle_text"]},
                 ["  WARNING: no card text found for Shock (in mine.txt)"])):
            with self.subTest(mine=mine[:18], opp=opp):
                shutil.rmtree(self.dir / "run", ignore_errors=True)  # no cache
                self.sent.clear()
                self.assertEqual(self.both(mine, opp), texts)
                self.assertEqual(self.warnings(), warnings)
                self.assertEqual(len(self.sent), 2 + 74 * (fillers in mine))  # one lookup per line, as before
                self.assertEqual(self.out.getvalue().count("Scryfall: looking up"), 1 + (fillers in mine))

    def test_a_wrong_set_and_number_gets_the_text_of_its_name_that_is_in_the_cache(self):
        self.texts("1 Seance\n")  # leaves the card in the cache
        self.sent.clear()
        self.assertEqual(self.both("1 Seance (M21) 1\n", "1 Séance (DKA) 20\n"),
                         {"Seance": SEANCE["oracle_text"], "Séance": SEANCE["oracle_text"]})
        self.assertEqual((self.sent, self.warnings()), ([], []))

    VAULT_LINE = "1 Lim-Dul's Vault\n"  # a card with text, so the pool's other card is named on its own line

    def test_a_name_found_before_counts_only_under_the_same_spelling(self):
        self.texts("1 Séance (DKA) 20\n")  # leaves the card in the cache only as séance
        self.sent.clear()
        self.assertEqual(self.both("1 Seance (M21) 1\n" + self.VAULT_LINE, "8 Forest\n"),
                         {"Seance": sealed_sim.NO_TEXT, "Lim-Dul's Vault": VAULT["oracle_text"]})  # not Ugin's
        self.assertEqual(self.sent, [{"set": "m21", "collector_number": "1"}, {"name": "Lim-Dul's Vault"}])
        self.assertEqual(self.warnings(), ["  WARNING: no card text found for Seance (in mine.txt)"])

    def test_two_lines_with_one_spelling_use_the_first_lines_lookup(self):
        wrong, right = "1 Seance (M21) 1\n", "1 Seance (DKA) 20\n"
        for first, second, sent, text, warnings in (
                (wrong, right, {"set": "m21", "collector_number": "1"}, sealed_sim.NO_TEXT,
                 ["  WARNING: no card text found for Seance (in mine.txt)"]),
                (right, wrong, {"set": "dka", "collector_number": "20"}, SEANCE["oracle_text"], [])):
            with self.subTest(first=first):
                shutil.rmtree(self.dir / "run", ignore_errors=True)  # no cache
                self.sent.clear()
                self.assertEqual(self.both(first + second + self.VAULT_LINE, "8 Forest\n"),
                                 {"Seance": text, "Lim-Dul's Vault": VAULT["oracle_text"]})  # one row for both lines
                self.assertEqual(self.sent, [sent, {"name": "Lim-Dul's Vault"}])
                self.assertEqual(self.warnings(), warnings)

    def test_a_pool_without_any_card_text_names_its_first_cards_and_says_its_format_may_not_be_recognized(self):
        for pool, named in (("8 Forest\n1 Gornn\n", "Gornn"),
                            ("".join(f"1 Card {c}\n" for c in "ABCDEFG"),
                             "Card A, Card B, Card C, Card D, Card E and 2 more")):
            with self.subTest(named):
                self.out.truncate(0)
                self.out.seek(0)
                self.texts(pool)
                self.assertEqual(self.warnings(), [
                    f"  WARNING: no card text found for every card in mine.txt: {named}. Its format may not be "
                    "recognized, for example a CSV with semicolons. If so, save it as a CSV with commas, "
                    "or as a list like 2 Horta."])

    def test_two_files_with_one_name_are_told_apart_and_one_file_for_both_pools_is_named_once(self):
        for folder in ("a", "b"):
            (self.dir / folder).mkdir()
        a, b = (self.write(f"{folder}/pool.txt", "1 Seance\n1 Gornn\n") for folder in ("a", "b"))
        for opp, labels in ((b, [a, b]), (a, ["pool.txt"])):
            with self.subTest(opp=str(opp)):
                self.out.truncate(0)
                self.out.seek(0)
                sealed_sim.prepare_pools(a, opp, self.dir / "run")
                self.assertEqual(self.warnings(), [f"  WARNING: no card text found for Gornn (in {label})"
                                                   for label in labels])


POOL = {"Horta": {"qty": 2, "card": HORTA},
        "Lightning Bolt": {"qty": 1, "card": dict(HORTA, name="Lightning Bolt")}}


def deck(*items, name="Test"):
    return {"name": name, "main": [{"count": c, "name": n} for c, n in items]}


class ValidateDeckTest(unittest.TestCase):
    def test_legal_deck_normalises_names(self):
        d = deck((2, "horta"), (1, "Lightning Bolt"), (37, "Forest"))
        self.assertEqual(sealed_sim.validate_deck(d, POOL), [])
        self.assertEqual(d["main"][0]["name"], "Horta")

    def test_reports_each_problem(self):
        d = deck((2, "Horta"), (1, "HORTA"), (1, "Black Lotus"), (30, "forest"))
        self.assertEqual(sealed_sim.validate_deck(d, POOL), [
            '"Black Lotus" is not in this pool',
            '3x "Horta" but the pool only has 2',
            "only 34 cards (needs at least 40)",
        ])

    def test_validate_all_flags_missing_side_and_labels_errors(self):
        # Only my pool has Black Lotus, so swapping the pools would hide the opponent error.
        my_pool = {**POOL, "Black Lotus": {"qty": 40, "card": dict(HORTA, name="Black Lotus")}}
        result = {"my_decks": [], "opponent_decks": [deck((40, "Black Lotus"), name="Bad")]}
        self.assertEqual(sealed_sim.validate_all(result, my_pool, POOL), [
            "My decks: none submitted",
            "Opponent deck 'Bad': \"Black Lotus\" is not in this pool",
        ])

    def test_validate_all_checks_my_decks_against_my_pool(self):
        # Only the opponent pool has Black Lotus, so checking my decks against it would hide my error.
        opp_pool = {**POOL, "Black Lotus": {"qty": 40, "card": dict(HORTA, name="Black Lotus")}}
        result = {"my_decks": [deck((40, "Black Lotus"), name="Mine")], "opponent_decks": []}
        self.assertEqual(sealed_sim.validate_all(result, POOL, opp_pool), [
            "My deck 'Mine': \"Black Lotus\" is not in this pool",
            "Opponent decks: none submitted",
        ])

    def test_a_count_below_1_is_a_problem_that_names_the_card_basic_lands_too(self):
        for count in (-1, 0):
            for card in ("Horta", "Plains"):
                with self.subTest(count=count, card=card):
                    d = deck((41, "Forest"), (count, card))
                    self.assertEqual(sealed_sim.validate_deck(d, POOL),
                                     [f'{count}x "{card}": every count must be at least 1'])

    def test_a_count_that_is_not_a_whole_number_is_a_problem(self):
        for count, shown in ((1.5, "1.5"), ("2", '"2"'), ("two", '"two"'), (None, "null"), (True, "true")):
            with self.subTest(count=count):
                d = deck((40, "Forest"), (count, "Horta"))
                self.assertEqual(sealed_sim.validate_deck(d, POOL),
                                 [f'"Horta": the count {shown} is not a whole number'])

    def test_a_likelihood_that_is_not_a_number_is_a_problem(self):
        for likelihood in ("60%", "0.6", True, [0.6]):
            with self.subTest(likelihood=likelihood):
                d = dict(deck((40, "Forest")), likelihood=likelihood)
                self.assertEqual(sealed_sim.validate_deck(d, POOL),
                                 [f"likelihood {json.dumps(likelihood)} is not a number (0 to 1)"])
        for likelihood in (0, 0.25, 1, None):  # write_decks scales them, and reads None as 0
            with self.subTest(likelihood=likelihood):
                self.assertEqual(sealed_sim.validate_deck(dict(deck((40, "Forest")), likelihood=likelihood), POOL), [])

    def test_validate_all_names_a_deck_without_a_name_by_its_place(self):
        result = {"my_decks": [deck((40, "Forest"), name="Fine"), {"main": [{"count": 30, "name": "Forest"}]}],
                  "opponent_decks": [deck((40, "Forest"), name="  "), deck((40, "Forest"), name=7)]}
        self.assertEqual(sealed_sim.validate_all(result, POOL, POOL), [
            "My deck 2: has no name",
            "My deck 2: only 30 cards (needs at least 40)",
            "Opponent deck 1: has no name",
            "Opponent deck 2: has no name",
        ])


class ImportCommandTest(TempDirTest):
    """import end to end: a reply it can't use ends in a plain message, exit code 1, and writes nothing."""
    AGAIN = "Ask Claude for the whole JSON again, save it there, and import again."

    def setUp(self):
        super().setUp()
        self.write("pools.json", json.dumps({"mine": POOL, "theirs": POOL}))
        self.reply = self.dir / "reply.json"

    def result(self):
        def one(name, likelihood):
            return {"name": name, "colors": "G", "likelihood": likelihood, "plan": "Stomp.",
                    "main": [{"count": 2, "name": "horta"}, {"count": 38, "name": "Forest"}]}
        return {"analysis": "Green is deep.", "my_decks": [one("Stompy", 0)], "opponent_decks": [one("Burn", 1)]}

    def run_import(self, text=None):
        """What import printed, and its exit code: None when it finished, else the message main() exits with."""
        if text is not None:
            self.reply.write_text(text, encoding="utf-8")
        argv = ["sealed_sim.py", "import", "--out", str(self.dir), "--reply", str(self.reply)]
        out, code = io.StringIO(), None
        with mock.patch.object(sys, "argv", argv), mock.patch.object(sys, "stdout", out):
            try:
                sealed_sim.main()
            except SystemExit as err:
                code = err.code
        return out.getvalue(), code

    def files(self):
        return sorted(p.relative_to(self.dir).as_posix() for p in self.dir.rglob("*") if p.is_file())

    def test_a_good_reply_is_imported_as_before(self):
        out, code = self.run_import("Here you go:\n```json\n" + json.dumps(self.result()) + "\n```\n")
        self.assertIsNone(code)
        self.assertEqual(out, f"\nWrote 1 of your decks and 1 opponent decks to {self.dir / 'decks'}\n"
                              f"Read {self.dir / 'decks.md'} to review them before simulating.\n")
        self.assertEqual(self.files(), ["decks.md", "decks/me1_Stompy.dck", "decks/opp1_Burn.dck", "plan.json",
                                        "pools.json", "reply.json"])
        self.assertEqual((self.dir / "decks" / "me1_Stompy.dck").read_text(encoding="utf-8"),
                         "[metadata]\nName=Me1-Stompy\n[Main]\n2 Horta\n38 Forest\n[Sideboard]\n")

    def test_a_damaged_or_missing_reply_is_a_plain_message_that_says_to_ask_again_and_writes_nothing(self):
        whole, reply = json.dumps(self.result()), str(self.reply)
        for case, text, start, end in (
                ("cut off", whole[:whole.index("}") + 1], f"The JSON in {reply} is broken or cut off (", self.AGAIN),
                ("cut off early", whole[:40], f"No JSON object found in {reply}.\n", self.AGAIN),
                ("extra comma", whole[:-1] + ",}", f"The JSON in {reply} is broken or cut off (", self.AGAIN),
                ("missing", None, f"Can't open {reply}: ",
                 ".\nCheck the --reply path, or ask Claude for the whole JSON again and save it there.")):
            with self.subTest(case):
                self.reply.unlink(missing_ok=True)
                out, code = self.run_import(text)
                self.assertIsInstance(code, str)  # main() exits with a message: exit code 1
                self.assertTrue(code.startswith(start) and code.endswith(end), code)
                self.assertEqual(out, "")
                self.assertEqual(self.files(), ["pools.json"] + (["reply.json"] if text else []))

    def test_a_deck_without_a_name_or_with_a_count_or_likelihood_in_words_writes_no_decks(self):
        def no_name(r):
            del r["my_decks"][0]["name"]

        def count_in_words(r):
            r["opponent_decks"][0]["main"].append({"count": "three", "name": "Forest"})

        def likelihood_in_words(r):
            r["opponent_decks"][0]["likelihood"] = "60%"

        def count_below_1(r):
            r["my_decks"][0]["main"].append({"count": -1, "name": "Horta"})
        self.reply = self.dir / "Claude week 6.txt"  # the message names the file it was given
        for damage, problem in (
                (no_name, "My deck 1: has no name"),
                (count_in_words, "Opponent deck 'Burn': \"Forest\": the count \"three\" is not a whole number"),
                (likelihood_in_words, "Opponent deck 'Burn': likelihood \"60%\" is not a number (0 to 1)"),
                (count_below_1, "My deck 'Stompy': -1x \"Horta\": every count must be at least 1")):
            with self.subTest(damage.__name__):
                result = self.result()
                damage(result)
                out, code = self.run_import(json.dumps(result))
                self.assertEqual(code, f"The decks in {self.reply} have the problems above.\n"
                                       "Ask Claude to fix them, then import again.")
                self.assertEqual(out, f"Deck problems:\n  {problem}\n")
                self.assertEqual(self.files(), ["Claude week 6.txt", "pools.json"])

    def test_fields_of_the_wrong_type_are_deck_problems_and_the_files_there_stay_as_they_are(self):
        old = {"plan.json": b"old plan", "decks.md": b"old summary", "decks/me1_Old.dck": b"old deck"}
        (self.dir / "decks").mkdir()
        for name, data in old.items():
            (self.dir / name).write_bytes(data)
        big = 10 ** 400  # a whole number too large for a float

        unsaved = "has a character that can't be saved (an escape such as \\ud800)"

        def opp(**fields):
            return lambda r: r["opponent_decks"][0].update(fields)
        for damage, problems in (
                (opp(plan=None), ["Opponent deck 'Burn': plan is not text"]),
                (lambda r: r.update(analysis=["Green"]), ["Analysis is not text"]),
                # A lone JSON escape decodes to text that UTF-8 files can't hold.
                (lambda r: r.update(analysis="Green \ud800"), [f"Analysis {unsaved}"]),
                (lambda r: r["my_decks"][0].update(name="Stompy \ud800"), [f"My deck 1: name {unsaved}"]),
                (opp(plan="Burn \udfff"), [f"Opponent deck 'Burn': plan {unsaved}"]),
                (lambda r: r["my_decks"][0].update(colors=5), ["My deck 'Stompy': colors is not text"]),
                (opp(sideboard_notes=["Bolt"]), ["Opponent deck 'Burn': sideboard_notes is not text"]),
                (opp(likelihood=big), [f"Opponent deck 'Burn': likelihood {big} is not a number (0 to 1)"]),
                (opp(likelihood=float("nan")), ["Opponent deck 'Burn': likelihood NaN is not a number (0 to 1)"]),
                (opp(likelihood=float("inf")),
                 ["Opponent deck 'Burn': likelihood Infinity is not a number (0 to 1)"]),
                (lambda r: r.update(my_decks=[None]), ["My deck 1: not a deck"]),
                (lambda r: r.update(opponent_decks={"name": "Burn"}), ["Opponent decks: not a list"]),
                (lambda r: r["my_decks"][0]["main"].append(None),
                 ["My deck 'Stompy': null in main is not a card with a count and a name"]),
                (lambda r: r["my_decks"][0].update(main="40 Forest"),
                 ["My deck 'Stompy': main is not a list of cards", "My deck 'Stompy': only 0 cards (needs at least 40)"])):
            with self.subTest(problems[0]):
                result = self.result()
                damage(result)
                out, code = self.run_import(json.dumps(result))
                self.assertEqual(code, f"The decks in {self.reply} have the problems above.\n"
                                       "Ask Claude to fix them, then import again.")
                self.assertEqual(out, "Deck problems:\n  " + "\n  ".join(problems) + "\n")
                self.assertEqual({p.relative_to(self.dir).as_posix(): p.read_bytes() for p in self.dir.rglob("*")
                                  if p.is_file() and p.name not in ("pools.json", "reply.json")}, old)


class SlugTest(unittest.TestCase):
    def test_slug(self):
        self.assertEqual(sealed_sim.slug("Me1 RG Landfall!"), "Me1-RG-Landfall")
        self.assertEqual(sealed_sim.slug("Opp2 W/U Fliers"), "Opp2-W-U-Fliers")
        self.assertEqual(sealed_sim.slug("!!!"), "deck")
        self.assertEqual(sealed_sim.slug("a" * 50), "a" * 40)


class ParseLogTest(unittest.TestCase):
    def test_counts_wins_by_seat_and_draws(self):
        text = ("java -jar forge.jar sim ...\n\n"
                "Game Result: Game 1 ended in 12345 ms. Ai(1)-Me1-RG-Landfall has won!\n"
                "Game Result: Game 2 ended in 2345 ms. Ai(2)-Opp1-WU-Fliers has won!\n"
                "Game Result: Game 3 ended in 999 ms. Ai(1)-Me1-RG-Landfall has won!\n"
                "Game Result: Game 4 ended in a Draw\n")
        self.assertEqual(sealed_sim.parse_log(text), ({1: 2, 2: 1}, 1))

    def test_no_results(self):
        self.assertEqual(sealed_sim.parse_log("Exception in thread main"), ({1: 0, 2: 0}, 0))

    def test_a_game_stopped_at_the_time_limit_is_a_draw_whichever_seat_its_result_names(self):
        for seat in (1, 2):
            with self.subTest(seat=seat):
                self.assertEqual(sealed_sim.parse_log(stopped_game(seat)), ({1: 0, 2: 1}, 1))


def win(game, seat=1):
    return f"Game Result: Game {game} ended in 10 ms. Ai({seat})-Deck{seat} has won!\n"


def draw(game):
    return f"Game Result: Game {game} ended in a Draw\n"


def unsupported(card):
    """Forge's line for a card it doesn't know."""
    return f'An unsupported card was requested: "{card}" from "null".\n'


def game_results(n):
    return "".join(win(g) for g in range(1, n + 1))


def forge_games(cmd):
    """The number of games a Forge command asks for (its -n value)."""
    return int(cmd[cmd.index("-n") + 1])


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "forge"


def fixture(name):
    """A Forge 2.0.16 sample from issue #9 (full output, no -q); read_text takes an LF or CRLF checkout alike."""
    return (FIXTURES / name).read_text(encoding="utf-8")


def stopped_game(seat=1):
    """Issue #63's sample: game 1 stopped at the time limit, its result line naming `seat`; seat 2 wins game 2."""
    text = fixture("sim_stopped_game.txt")
    return text if seat == 1 else text.replace("ms. Ai(1)-Me1-Green has won!", "ms. Ai(2)-Opp1-Green has won!")


class ParseGamesTest(unittest.TestCase):
    """Each game's first player, rounds and winner, by seat, from Forge's full output."""

    def test_the_play_order_spike_samples(self):
        # (seat that played first, rounds, winning seat) for games 1-5 of each sample.
        expected = {
            "sim_green_vs_red.txt": [(1, 11, 1), (2, 8, 1), (2, 11, 1), (2, 11, 1), (2, 9, 1)],
            "sim_red_vs_green.txt": [(1, 11, 2), (1, 9, 2), (1, 14, 2), (1, 11, 2), (1, 25, 2)],
            # A mirror: both players have the same deck name, so only the seat tells them apart.
            "sim_green_vs_green.txt": [(1, 18, 2), (1, 34, 1), (2, 34, 2), (1, 34, 1), (2, 34, 2)],
            "sim_green_vs_lands.txt": [(2, 5, 1), (2, 6, 1), (2, 6, 1), (2, 6, 1), (2, 6, 1)],
            "sim_lands_vs_red.txt": [(2, 6, 2), (1, 6, 2), (1, 5, 2), (1, 6, 2), (1, 5, 2)],
        }
        for name, games in expected.items():
            text = fixture(name)
            for newline in ("\n", "\r\n"):
                with self.subTest(name, newline=repr(newline)):
                    parsed = sealed_sim.parse_games(text.replace("\n", newline))
                    self.assertEqual([(g["first"], g["rounds"], g["winner"]) for g in parsed], games)

    def test_a_game_with_no_first_player_line_and_a_draw(self):
        text = ("Turn: Turn 1 (Ai(2)-Opp)\nTurn: Turn 10 (Ai(1)-Me)\nGame Outcome: Turn 7\n" + win(1, seat=1)
                + draw(2) + "Turn: Turn 1 (Ai(1)-Me)\nGame Outcome: Turn 9\n" + win(3, seat=2))
        self.assertEqual(sealed_sim.parse_games(text), [
            {"first": 2, "rounds": 7, "winner": 1},
            {"first": None, "rounds": None, "winner": None},  # as in a log from Forge's -q mode
            {"first": 1, "rounds": 9, "winner": 2},
        ])

    def test_a_game_stopped_at_the_time_limit_is_a_draw_and_a_normal_win_stays_a_win(self):
        # Forge names both players as winners of a game it stopped, then one of them in its result line.
        for seat in (1, 2):
            for newline in ("\n", "\r\n"):
                with self.subTest(seat=seat, newline=repr(newline)):
                    self.assertEqual(sealed_sim.parse_games(stopped_game(seat).replace("\n", newline)), [
                        {"first": 1, "rounds": 3, "winner": None},
                        {"first": 2, "rounds": 9, "winner": 2},
                    ])


class BrokenStderr(io.StringIO):
    """A stderr nobody reads any more (a closed pipe): every write fails."""

    def write(self, text):
        raise BrokenPipeError(32, "Broken pipe")


class FakeForge:
    """Stands in for subprocess.Popen. script(proc) returns Forge's stdout, or (stdout, stderr).

    A script plays a Forge still running by raising TimeoutExpired; proc.timeouts[-1] is the wait asked for.
    kill() sets kill_tried and killed; ending the whole process tree (kill_tree) sets tree_killed too. With
    kill_denied set, the OS won't end it: kill() raises PermissionError. hung records a wait() that would never
    return.
    """
    pids = itertools.count(1000)

    def __init__(self, cmd, script, **kwargs):
        self.cmd, self.script, self.kwargs = cmd, script, kwargs
        self.timeouts, self.killed, self.returncode = [], threading.Event(), None
        self.tree_killed, self.pid, self.kill_denied, self.hung = threading.Event(), next(self.pids), False, False
        self.kill_tried = threading.Event()

    def communicate(self, timeout=None):
        self.timeouts.append(timeout)
        if len(self.timeouts) > 50:
            raise AssertionError("Forge was never ended")  # fail rather than spin forever
        output = self.script(self)
        if self.returncode is None:
            self.returncode = 0
        return output if isinstance(output, tuple) else (output, "")

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:  # still running
            if timeout is None:
                self.hung = True
                raise AssertionError("wait() without a timeout on a running Forge would never return")
            raise subprocess.TimeoutExpired(self.cmd, timeout)
        return self.returncode

    def kill(self):
        self.kill_tried.set()
        if self.kill_denied:
            raise PermissionError(5, "Access is denied")
        self.killed.set()
        if self.returncode is None:
            self.returncode = -9


def runs_until_killed(proc, output=""):
    """Play a Forge still running: each wait times out until kill(), which closes its pipes."""
    if not proc.killed.wait(proc.timeouts[-1]):
        raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])
    return output


def pipes_held(proc):
    """Play a Forge whose pipes stay open even after kill(), as when a wrapper's Java outlives it.

    Like POSIX, each TimeoutExpired carries the raw bytes read so far.
    """
    timeout = proc.timeouts[-1]
    if timeout is None:
        raise AssertionError("communicate() without a timeout would hang here")
    time.sleep(min(timeout, 0.05))
    raise subprocess.TimeoutExpired(proc.cmd, timeout, output=b"Forge starting\n",
                                    stderr=b"Exception in thread main\n")


def jumping_clock():
    """Patch sealed_sim's monotonic clock so each reading is 1000 s later: a batch's deadline passes at once."""
    clock = itertools.count(0, 1000)
    return mock.patch.object(sealed_sim, "time", types.SimpleNamespace(time=time.time, monotonic=lambda: next(clock)))


def assert_wait_budgets(test, proc):
    """Forge's whole process tree was ended; each wait before that took _POLL_SECS, the drain after it _DRAIN_SECS."""
    test.assertTrue(proc.tree_killed.is_set())
    test.assertEqual(proc.timeouts, [sealed_sim._POLL_SECS] * (len(proc.timeouts) - 1) + [sealed_sim._DRAIN_SECS])


def first_deck(cmd):
    """The deck a Forge command seats first (after -d)."""
    return cmd[cmd.index("-d") + 1]


@contextlib.contextmanager
def fake_forge(script, launches, taskkill=None):
    """Patch subprocess.Popen with FakeForge; each process started is appended to launches.

    kill_tree is replaced by ends_tree. Given taskkill, the real kill_tree runs its Windows path instead,
    and taskkill(proc) plays taskkill.exe on the FakeForge with that PID.
    """
    def popen(cmd, **kwargs):
        proc = FakeForge(cmd, script, **kwargs)
        launches.append(proc)
        return proc

    def run(cmd, **kwargs):
        taskkill(next(p for p in launches if str(p.pid) == cmd[-1]))
        return subprocess.CompletedProcess(cmd, 0)
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(sealed_sim.subprocess, "Popen", popen))
        if taskkill:
            stack.enter_context(mock.patch.object(sealed_sim, "_WINDOWS", True))
            stack.enter_context(mock.patch.object(sealed_sim.subprocess, "run", run))
        else:
            stack.enter_context(mock.patch.object(sealed_sim, "kill_tree", ends_tree))
        yield


def ends_tree(proc):
    """What taskkill /F /T does to a FakeForge: end it and its whole tree, unless the OS won't."""
    if not proc.kill_denied:
        proc.tree_killed.set()
        proc.kill()


class KillTreeTest(unittest.TestCase):
    """kill_tree ends a Forge launch and every process it started (a java launcher's real Java, a wrapper's
    Java), then the launch itself. It never raises: the process may already be gone."""

    def kill_tree(self, windows, error=None, system_root=r"D:\Win", kill_error=None, running=True):
        """Run kill_tree on a fake process 4321; return the calls it made, in order. What it printed is in self.err.

        error is raised by taskkill or killpg, kill_error by proc.kill(); running is whether the process is
        still running when kill_tree checks.
        """
        calls = mock.Mock()
        calls.run.return_value = subprocess.CompletedProcess([], 128)  # taskkill's "not found" is ignored
        calls.run.side_effect = calls.killpg.side_effect = error
        calls.proc.pid = 4321
        calls.proc.kill.side_effect = kill_error
        calls.proc.poll.return_value = None if running else 1
        calls.proc.wait.side_effect = subprocess.TimeoutExpired("forge", 1) if running else None
        with mock.patch.object(sealed_sim, "_WINDOWS", windows), mock.patch.dict(os.environ), \
                mock.patch.object(sealed_sim.subprocess, "run", calls.run), \
                mock.patch.object(sealed_sim.os, "killpg", calls.killpg, create=True), \
                mock.patch.object(sealed_sim.signal, "SIGKILL", 9, create=True), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as self.err:
            os.environ.pop("SystemRoot", None)
            if system_root:
                os.environ["SystemRoot"] = system_root
            sealed_sim.kill_tree(calls.proc)
        return calls.mock_calls

    def test_windows_ends_the_tree_with_system32_taskkill_as_a_list_without_a_shell(self):
        # An absolute path, so no taskkill.exe in the current folder or on PATH runs in its place.
        for root, taskkill in ((r"D:\Win", r"D:\Win\System32\taskkill.exe"),
                               (None, r"C:\Windows\System32\taskkill.exe")):
            with self.subTest(SystemRoot=root):
                # CREATE_NO_WINDOW (0x08000000), so the built app, which has no console, doesn't open one.
                self.assertEqual(self.kill_tree(windows=True, system_root=root), [
                    mock.call.run([taskkill, "/F", "/T", "/PID", "4321"], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=sealed_sim._DRAIN_SECS,
                                  creationflags=0x08000000),
                    mock.call.proc.kill()])

    def test_windows_taskkill_missing_or_stuck_raises_nothing_and_still_kills_the_launch(self):
        for error in (FileNotFoundError("taskkill.exe"), subprocess.TimeoutExpired("taskkill.exe", 10)):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.kill_tree(windows=True, error=error)[-1], mock.call.proc.kill())

    def test_posix_kills_the_process_group(self):
        self.assertEqual(self.kill_tree(windows=False), [mock.call.killpg(4321, 9), mock.call.proc.kill()])

    def test_posix_group_gone_or_denied_raises_nothing_and_still_kills_the_launch(self):
        for error in (ProcessLookupError(), PermissionError()):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.kill_tree(windows=False, error=error),
                                 [mock.call.killpg(4321, 9), mock.call.proc.kill()])

    def test_posix_still_kills_the_group_after_the_launch_exited(self):
        # A forge.sh that exited can leave its Java in the group, holding the pipes; the group ID isn't
        # reused while that Java lives, and an empty group only raises ProcessLookupError.
        self.assertEqual(self.kill_tree(windows=False, running=False),
                         [mock.call.killpg(4321, 9), mock.call.proc.kill()])

    def test_a_launch_the_os_wont_end_is_named_on_stderr_without_raising(self):
        warning = "Couldn't stop Forge (process 4321); end it yourself.\n"
        for windows in (True, False):
            # Not running: kill() was refused because it was already dying, as right after a taskkill.
            for running, printed in ((True, warning), (False, "")):
                with self.subTest(windows=windows, running=running):
                    # Every stage denied: taskkill exits with an error (or killpg raises), then kill() raises.
                    self.kill_tree(windows, error=None if windows else PermissionError(),
                                   kill_error=PermissionError(5, "Access is denied"), running=running)
                    self.assertEqual(self.err.getvalue(), printed)


class RunBatchResumeTest(TempDirTest):
    """Re-running sim reuses a batch log only if it matches this batch and has every game."""
    GAMES = 4

    def setUp(self):
        super().setUp()
        self.decks = self.dir / "decks"
        self.decks.mkdir()
        for name in ("me1.dck", "opp1.dck"):
            (self.decks / name).write_text(f"[metadata]\nName={name}\n[Main]\n40 Forest\n", encoding="utf-8")
        self.job = {"i": 0, "j": 0, "games": self.GAMES, "me_seat": 1,
                    "first": "me1.dck", "second": "opp1.dck", "log": self.dir / "m1_o1_b001.log"}

    def run_batch(self, results=GAMES, game_timeout=None, fresh=False, script=None):
        """Run the batch against a fake Forge that reports `results` games; return its commands."""
        self.launches, self.live, self.halt = [], [], mock.Mock()
        args = argparse.Namespace(fresh=fresh, format="constructed", game_timeout=game_timeout)
        with fake_forge(script or (lambda proc: game_results(results)), self.launches):
            self.result = sealed_sim.run_batch(self.job, ["forge"], self.dir, self.decks, args,
                                               lambda: False, self.live, self.halt)
        return [proc.cmd for proc in self.launches]

    def rewrite_results(self, results):
        """Keep the log's fingerprint and command lines; replace Forge's output with `results`."""
        log = self.job["log"]
        head = log.read_text(encoding="utf-8").splitlines()[:2]
        log.write_text("\n".join(head) + "\n\n" + results, encoding="utf-8")

    def test_matching_complete_log_is_reused(self):
        self.assertEqual(len(self.run_batch()), 1)
        self.assertEqual(self.live, [], "a finished Forge process stayed in live")
        first, command = self.job["log"].read_text(encoding="utf-8").splitlines()[:2]
        self.assertRegex(first, r"^fingerprint: [0-9a-f]{64}$")
        self.assertTrue(command.startswith("forge sim -D "), command)
        self.assertEqual(self.run_batch(), [])

    def test_mixed_complete_log_is_reused_with_its_results(self):
        self.run_batch()
        self.rewrite_results(win(1, seat=1) + win(2, seat=2) + draw(3) + win(4, seat=1))
        self.assertEqual(self.run_batch(), [])
        _, wins, draws, _, cached, games = self.result
        self.assertEqual((wins, draws, cached), ({1: 2, 2: 1}, 1, True))
        self.assertEqual([g["winner"] for g in games], [1, 2, None, 1])

    def test_a_game_stopped_at_the_time_limit_is_a_draw_and_its_batch_counts_as_finished(self):
        self.job["games"] = 2
        self.run_batch(script=lambda proc: stopped_game())
        self.assertEqual(self.result[1:3], ({1: 0, 2: 1}, 1))
        self.assertEqual(self.run_batch(), [])  # a resume doesn't play it again
        self.assertEqual(self.result[1:3], ({1: 0, 2: 1}, 1))

    def test_forge_runs_without_q_and_a_log_from_the_old_q_command_runs_again(self):
        old = ["forge", "sim", "-D", str(self.decks.resolve()), "-d", "me1.dck", "opp1.dck",
               "-n", str(self.GAMES), "-f", "constructed", "-q"]
        self.job["log"].write_text(sealed_sim.batch_fingerprint(old, self.decks, self.job) + "\n" + " ".join(old)
                                   + "\n\n" + game_results(self.GAMES), encoding="utf-8")
        calls = self.run_batch()
        self.assertEqual(len(calls), 1)
        self.assertNotIn("-q", calls[0])

    def test_the_log_keeps_only_each_games_lines_and_a_rerun_reads_the_same_games(self):
        self.job["games"] = 5
        sample = fixture("sim_green_vs_green.txt")
        self.run_batch(script=lambda proc: (sample, "card warning\n"))
        kept = [line for line in sample.splitlines()
                if line.startswith(("Turn: Turn 1 (", "Game Outcome:", "Match Result:", "Game Result:"))]
        log = self.job["log"].read_text(encoding="utf-8").splitlines()
        self.assertRegex(log[0], r"^fingerprint: [0-9a-f]{64}$")
        self.assertEqual(log[2:], [""] + kept + ["", "--- stderr ---", "card warning"])
        self.assertEqual(len(kept), 5 * 7)  # per game: Turn 1, four Game Outcome lines, Match and Game Result
        _, wins, draws, _, cached, games = self.result
        self.assertEqual((wins, draws, cached), ({1: 2, 2: 3}, 0, False))
        self.assertEqual(games, sealed_sim.parse_games(sample))
        self.assertEqual(self.run_batch(), [])  # resumed from the kept lines alone
        self.assertEqual(self.result[1:], ({1: 2, 2: 3}, 0, 0.0, True, games))

    def test_a_batch_short_of_results_also_keeps_the_end_of_forges_output(self):
        noise = "".join(f"Phase: step {k}\n" for k in range(500))  # far more than 2,500 characters
        self.run_batch(script=lambda proc: (win(1) + noise + "java.lang.OutOfMemoryError\n", "stderr text\n"))
        log = self.job["log"].read_text(encoding="utf-8")
        self.assertTrue(log.endswith("Phase: step 499\njava.lang.OutOfMemoryError\n\n--- stderr ---\nstderr text\n"),
                        log[-200:])
        self.assertNotIn("Phase: step 0\n", log)
        self.assertLess(len(log), 3200)
        self.assertEqual(self.result[1:3], ({1: 1, 2: 0}, 0))

    def test_log_without_each_game_exactly_once_runs_again(self):
        cases = {
            "game repeated, game 4 missing": win(1) + win(2) + win(2) + win(3),
            "win and draw for one game": win(1) + win(2) + win(3) + draw(3),
            "extra game 5": game_results(self.GAMES) + win(5),
            "extra game 0": win(0) + game_results(self.GAMES),
            # parse_log only scores seats 1 and 2, so a seat-3 winner is a missing game.
            "winner in seat 3": win(1) + win(2, seat=2) + draw(3) + win(4, seat=3),
            # Only a seat-1 or seat-2 result of a stopped game is a draw.
            "stopped game naming seat 3": win(1) + win(2, seat=2) + draw(3)
            + "Game Outcome: Ai(1)-Deck1 has won because all opponents have lost\n"
              "Game Outcome: Ai(2)-Deck2 has won because all opponents have lost\n" + win(4, seat=3),
        }
        for name, results in cases.items():
            with self.subTest(name):
                self.run_batch()
                self.rewrite_results(results)
                calls = self.run_batch()
                self.assertEqual(len(calls), 1)
                self.assertFalse(self.result[4], "run_batch reported a cache hit")
                # The whole batch runs again, not just the missing games.
                cmd = calls[0]
                self.assertEqual(cmd[cmd.index("-n") + 1], str(self.GAMES))

    def test_fresh_ignores_a_matching_log(self):
        self.run_batch()
        self.assertEqual(len(self.run_batch(fresh=True)), 1)

    def test_changed_deck_runs_again(self):
        for name in ("opp1.dck", "me1.dck"):
            with self.subTest(name):
                self.run_batch()
                (self.decks / name).write_text("[metadata]\nName=x\n[Main]\n40 Island\n", encoding="utf-8")
                self.assertEqual(len(self.run_batch()), 1)

    def test_changed_forge_command_runs_again(self):
        self.run_batch()
        self.assertEqual(len(self.run_batch(game_timeout=60)), 1)

    def test_short_batch_runs_again(self):
        self.run_batch(results=self.GAMES - 1)
        self.assertEqual(len(self.run_batch()), 1)

    def test_old_log_without_fingerprint_runs_again(self):
        self.job["log"].write_text("forge sim -D decks -d me1.dck opp1.dck -n 4 -f constructed -q\n\n"
                                   + game_results(self.GAMES), encoding="utf-8")
        self.assertEqual(len(self.run_batch()), 1)

    def test_missing_deck_still_runs_forge_every_time(self):
        # Forge reports the missing deck, so sim still ends with its usual error message.
        (self.decks / "opp1.dck").unlink()
        self.assertEqual(len(self.run_batch()), 1)
        self.assertEqual(self.job["log"].read_text(encoding="utf-8").splitlines()[0],
                         "fingerprint: unavailable")
        self.assertEqual(len(self.run_batch()), 1)

    def test_unreadable_deck_still_runs_forge(self):
        # A folder where the deck file should be cannot be read as a file.
        (self.decks / "opp1.dck").unlink()
        (self.decks / "opp1.dck").mkdir()
        self.assertEqual(len(self.run_batch()), 1)

    def test_forge_is_launched_with_list_args_no_shell_and_ended_at_the_batch_deadline(self):
        def script(proc):
            if not proc.killed.is_set():
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])  # still running
            return ""
        for game_timeout, deadline in ((None, self.GAMES * 300 + 600), (60, self.GAMES * 60 + 600)):
            for wall_jump in (10 ** 6, -10 ** 6):  # the wall clock leaps; only the monotonic clock may count
                with self.subTest(game_timeout=game_timeout, wall_jump=wall_jump):
                    readings = iter([0, deadline - 1, deadline + 1])
                    clock = types.SimpleNamespace(time=itertools.count(0, wall_jump).__next__,
                                                  monotonic=lambda: next(readings, deadline + 1))
                    with mock.patch.object(sealed_sim, "time", clock), \
                            mock.patch.object(sealed_sim, "_WINDOWS", False):
                        self.run_batch(game_timeout=game_timeout, fresh=True, script=script)
                    proc = self.launches[0]
                    self.assertIsInstance(proc.cmd, list)
                    # Its own session on Mac/Linux, so kill_tree can end its process group (Windows ignores it).
                    self.assertEqual(proc.kwargs, {"cwd": self.dir, "stdout": subprocess.PIPE,
                                                   "stderr": subprocess.PIPE, "text": True, "errors": "replace",
                                                   "start_new_session": True, "creationflags": 0})
                    # Still running a second before the deadline, killed a second after: two waits, then the drain.
                    assert_wait_budgets(self, proc)
                    self.assertEqual(len(proc.timeouts), 3, proc.timeouts)

    def test_forge_opens_no_console_window_on_windows(self):
        # CREATE_NO_WINDOW (0x08000000): the built app has no console, so each batch would otherwise open one.
        with mock.patch.object(sealed_sim, "_WINDOWS", True):
            self.run_batch(fresh=True)
        self.assertEqual(self.launches[0].kwargs, {"cwd": self.dir, "stdout": subprocess.PIPE,
                                                   "stderr": subprocess.PIPE, "text": True, "errors": "replace",
                                                   "start_new_session": True, "creationflags": 0x08000000})
        self.assertEqual(self.result[1:3], ({1: self.GAMES, 2: 0}, 0))  # Forge's output still read through the pipe

    def test_timed_out_batch_is_killed_and_logged_with_its_output(self):
        def script(proc):
            if not proc.killed.is_set():
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])  # still running
            return win(1), "java.lang.OutOfMemoryError\n"
        with jumping_clock():
            self.run_batch(script=script)
        self.assertTrue(self.launches[0].tree_killed.is_set())
        self.assertTrue(self.job["log"].read_text(encoding="utf-8").endswith(
            win(1) + "\n--- stderr ---\njava.lang.OutOfMemoryError\n\n--- batch timed out ---"))
        # Short of results, the log also keeps the end of Forge's output; its result line still counts once.
        _, wins, draws, _, cached, games = self.result
        self.assertEqual((wins, draws, cached, len(games)), ({1: 1, 2: 0}, 0, False, 1))
        self.assertEqual(self.live, [])

    def test_batch_past_its_deadline_is_ended_even_if_its_pipes_stay_open(self):
        # The launch itself exited (a launcher or wrapper), but Java it left holds the pipes.
        with jumping_clock():
            self.run_batch(script=pipes_held)
        assert_wait_budgets(self, self.launches[0])
        # What the drain read before it gave up, stderr included, is kept, and the run goes on.
        self.assertTrue(self.job["log"].read_text(encoding="utf-8").endswith(
            "Forge starting\n\n--- stderr ---\nException in thread main\n\n--- batch timed out ---"))
        self.assertEqual(self.live, [])
        self.halt.assert_not_called()


class RunSimTest(TempDirTest):
    """run_sim plays the chosen pairs: one test game per pair first, then the batches."""

    def setUp(self):
        super().setUp()
        (self.dir / "decks").mkdir()
        for name in ("me1.dck", "me2.dck", "opp1.dck", "opp2.dck"):
            (self.dir / "decks" / name).write_text(f"[metadata]\nName={name}\n[Main]\n40 Forest\n", encoding="utf-8")
        self.write("forge.jar", "")
        self.plan = {"mine": [{"label": "Me1 RG", "file": "me1.dck"}, {"label": "Me2 UB", "file": "me2.dck"}],
                     "theirs": [{"label": "Opp1 WU", "file": "opp1.dck"}, {"label": "Opp2 BR", "file": "opp2.dck"}]}
        self.args = argparse.Namespace(out=str(self.dir), forge=str(self.dir / "forge.jar"), java_mem="2g",
                                       games=4, batch=2, workers=2, format="constructed", game_timeout=300,
                                       fresh=False)
        self.launches, self.progress = [], []

    def run_sim(self, pairs, script=None, cancel=None, taskkill=None):
        script = script or (lambda proc: game_results(forge_games(proc.cmd)))
        with fake_forge(script, self.launches, taskkill), mock.patch("sys.stdout", new_callable=io.StringIO):
            return sealed_sim.run_sim(self.plan, pairs, self.args, lambda *call: self.progress.append(call), cancel)

    def logs(self):
        return sorted(p.name for p in (self.dir / "logs").iterdir())

    def test_cancel_before_the_start_runs_nothing(self):
        cancel = threading.Event()
        cancel.set()
        self.assertIsNone(self.run_sim([(0, 0), (1, 1)], cancel=cancel))
        self.assertEqual((self.launches, self.progress, self.logs()), ([], [], []))

    def test_cancel_mid_run_starts_no_new_batch_and_ends_the_running_ones(self):
        self.args.games = 6  # three batches of 2 for the two workers
        cancel, lock, running = threading.Event(), threading.Lock(), []

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)  # the test game passes
            with lock:
                if proc not in running:
                    running.append(proc)
                    if len(running) == 2:
                        cancel.set()  # Cancel pressed while both workers run a batch
            # Even complete-looking output from a killed batch must not be kept.
            return runs_until_killed(proc, game_results(2))
        self.assertIsNone(self.run_sim([(0, 0)], script, cancel))
        self.assertEqual(len(self.launches), 3, "a batch started after cancel")
        self.assertTrue(all(proc.tree_killed.is_set() for proc in running), "a running Forge was not ended")
        self.assertEqual(self.progress, [])
        self.assertEqual(self.logs(), ["probe_m1_o1.log"])

    def test_cancel_ends_a_batch_whose_pipes_stay_open_promptly(self):
        self.args.workers = 1
        cancel = threading.Event()

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)
            cancel.set()  # Cancel pressed while the batch runs
            return pipes_held(proc)
        started = time.monotonic()
        self.assertIsNone(self.run_sim([(0, 0)], script, cancel))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 2], "a batch started after cancel")
        assert_wait_budgets(self, self.launches[1])
        self.assertEqual(self.logs(), ["probe_m1_o1.log"])

    def test_cancel_ends_a_java_launcher_and_its_real_java_promptly(self):
        # `java` can be a launcher (Oracle's javapath on Windows): the real Java it starts holds Forge's pipes
        # until the whole process tree is ended, so killing only the launcher waits out the drain.
        self.args.workers = 1
        cancel = threading.Event()

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)
            cancel.set()  # Cancel pressed while the batch runs
            if not proc.tree_killed.wait(proc.timeouts[-1]):
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])
            return ""
        started = time.monotonic()
        self.assertIsNone(self.run_sim([(0, 0)], script, cancel))
        self.assertLess(time.monotonic() - started, 2)
        self.assertTrue(self.launches[1].tree_killed.is_set())

    def test_a_launch_both_the_run_and_its_worker_stop_is_ended_once(self):
        # On cancel the run's own stop is still inside a slow taskkill when the batch's worker wakes from its
        # poll and sees the run stopping too: only one of them may end the launch.
        self.args.workers = 1
        cancel, taskkill_started, worker_tried = threading.Event(), threading.Event(), threading.Event()
        tree_kills = []

        def taskkill(proc):
            tree_kills.append(proc)
            if len(tree_kills) == 1:
                taskkill_started.set()
                worker_tried.wait(5)  # slow: the worker reaches its next poll timeout meanwhile
            ends_tree(proc)

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)
            if proc.timeouts[-1] == sealed_sim._POLL_SECS:
                cancel.set()  # Cancel pressed while the batch runs
                taskkill_started.wait(5)  # the run's own stop reaches this Forge first
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])
            worker_tried.set()  # the worker is past its own stop and draining the output
            return runs_until_killed(proc)
        started = time.monotonic()
        self.assertIsNone(self.run_sim([(0, 0)], script, cancel, taskkill))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(tree_kills, [self.launches[1]], "one launch was ended more than once")
        self.assertEqual(self.logs(), ["probe_m1_o1.log"])

    def test_a_forge_the_os_wont_end_is_named_and_the_others_still_end(self):
        # A failed test game stops the run while two others still run, and the OS won't end one of those
        # (taskkill and kill() both denied). The run's own error still surfaces, the other Forge still ends,
        # the stuck one is named on stderr, and no wait without a time limit hangs on it. Naming it is best
        # effort: a stderr that can't be written to changes nothing else.
        self.args.workers = 3
        for stderr in (io.StringIO(), BrokenStderr()):
            with self.subTest(stderr=type(stderr).__name__):
                self.launches.clear()
                all_running = threading.Barrier(3, timeout=5)

                def script(proc):
                    if "opp1.dck" in proc.cmd:
                        proc.kill_denied = True
                    if len(proc.timeouts) == 1:
                        all_running.wait()
                    if "me2.dck" in proc.cmd:
                        return "java.lang.RuntimeException: Card Glorpbat not found\n"
                    if proc.kill_denied:
                        proc.kill_tried.wait(5)  # the run's own stop reaches it first, as it usually does
                        return pipes_held(proc)
                    return runs_until_killed(proc, win(1))
                with mock.patch("sys.stderr", stderr), self.assertRaises(sealed_sim.SimError) as cm:
                    self.run_sim([(0, 0), (0, 1), (1, 1)], script, taskkill=ends_tree)
                self.assertIn("Card Glorpbat not found", str(cm.exception))
                stuck = next(p for p in self.launches if "opp1.dck" in p.cmd)
                other = next(p for p in self.launches if "me1.dck" in p.cmd and "opp2.dck" in p.cmd)
                if not isinstance(stderr, BrokenStderr):
                    self.assertEqual(stderr.getvalue(), f"Couldn't stop Forge (process {stuck.pid}); end it yourself.\n")
                self.assertTrue(other.tree_killed.is_set(), "the other running Forge was not ended")
                self.assertFalse(stuck.hung, "a wait without a time limit hung on the Forge that couldn't be stopped")

    def test_a_batch_past_its_deadline_whose_forge_cant_be_stopped_stops_the_run(self):
        # The run isn't stopping, but the OS won't end a batch's Forge after its time limit (taskkill and kill()
        # both denied). Starting the next batch beside it would pile up Forge processes past --workers, so the
        # run stops with an error naming it. Its two waits are bounded, and no log is kept for it.
        self.args.workers = 1  # games=4, batch=2: two batches after the test game

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)
            proc.kill_denied = True
            return pipes_held(proc)
        # The error names the command that resumes: goldfish's own, else sim (re-running all would rebuild).
        for command, resume in ((None, "sim"), ("sim", "sim"), ("all", "sim"), ("goldfish", "goldfish")):
            with self.subTest(command=command):
                self.launches.clear()
                if command:
                    self.args.command = command
                started = time.monotonic()
                with jumping_clock(), mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                        self.assertRaises(sealed_sim.SimError) as cm:
                    self.run_sim([(0, 0)], script, taskkill=ends_tree)
                self.assertLess(time.monotonic() - started, 2)
                self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 2],
                                 "a batch started beside the stuck Forge")
                stuck = self.launches[1]
                self.assertIn(f"Forge (process {stuck.pid})", str(cm.exception))
                self.assertIn(f"run {resume} again to resume", str(cm.exception))
                # kill_tree names it once on stderr; the error says why the run stopped and how to resume.
                self.assertEqual(err.getvalue(), f"Couldn't stop Forge (process {stuck.pid}); end it yourself.\n")
                self.assertFalse(stuck.hung)
                self.assertEqual(stuck.timeouts[-1], sealed_sim._DRAIN_SECS)
                self.assertEqual(self.logs(), ["probe_m1_o1.log"])

    def test_a_test_game_error_only_on_stderr_reaches_the_message(self):
        def script(proc):
            if not proc.killed.is_set():
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])  # hangs until its deadline
            return "", "java.lang.RuntimeException: Card Glorpbat not found\n"
        with jumping_clock(), self.assertRaises(sealed_sim.SimError) as cm:
            self.run_sim([(0, 0)], script)
        self.assertIn("Card Glorpbat not found", str(cm.exception))

    def test_a_failed_test_game_ends_the_test_game_still_running(self):
        slow_started = threading.Event()

        def script(proc):
            if "opp1.dck" in proc.cmd:
                slow_started.set()
                return runs_until_killed(proc, win(1))
            slow_started.wait(5)
            return "java.lang.RuntimeException: Card Glorpbat not found\n"
        with self.assertRaises(sealed_sim.SimError):
            self.run_sim([(0, 0), (0, 1)], script)
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 1], "a full batch started")
        slow = [p for p in self.launches if "opp1.dck" in p.cmd]
        self.assertTrue(slow[0].tree_killed.is_set(), "the other test game's Forge was not ended")

    def test_ctrl_c_mid_run_exits_130_and_a_rerun_plays_only_the_unfinished_batch(self):
        self.write("plan.json", json.dumps({"mine": self.plan["mine"][:1], "theirs": self.plan["theirs"][:1]}))
        first_log = self.dir / "logs" / "m1_o1_b001.log"

        def script(proc):
            if forge_games(proc.cmd) == 1 or first_deck(proc.cmd) == "me1.dck":
                return game_results(forge_games(proc.cmd))  # the test game and batch 1 finish
            if len(proc.timeouts) == 1:  # batch 2 is running: Ctrl+C once batch 1's log is written
                for _ in range(500):
                    if first_log.exists():
                        break
                    time.sleep(0.01)
                _thread.interrupt_main()
            return runs_until_killed(proc, game_results(2))
        with fake_forge(script, self.launches), mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit) as cm:
            sealed_sim.cmd_sim(self.args)
        self.assertEqual(cm.exception.code, 130)
        self.assertEqual(err.getvalue(), "Stopped. Finished batches are kept; run sim again to resume.\n")
        batch2 = [p for p in self.launches if forge_games(p.cmd) == 2 and first_deck(p.cmd) == "opp1.dck"]
        self.assertTrue(batch2[0].tree_killed.is_set(), "the running Forge was not ended")
        self.assertEqual(self.logs(), ["m1_o1_b001.log", "probe_m1_o1.log"])
        self.assertFalse((self.dir / "results.txt").exists())

        # Running sim again reuses batch 1's log and plays only batch 2 (after the test game).
        self.launches.clear()
        with fake_forge(lambda proc: game_results(forge_games(proc.cmd)), self.launches), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            sealed_sim.cmd_sim(self.args)
        self.assertEqual([(forge_games(p.cmd), first_deck(p.cmd)) for p in self.launches],
                         [(1, "me1.dck"), (2, "opp1.dck")])
        self.assertIn("(from earlier run)", out.getvalue())
        self.assertTrue((self.dir / "results.txt").exists())

    def test_progress_is_reported_for_every_batch(self):
        pairs = [(0, 0), (1, 0)]
        logs = ("m1_o1_b001.log", "m1_o1_b002.log", "m2_o1_b001.log", "m2_o1_b002.log")
        for cached in (False, True):  # the second run reuses every batch log
            with self.subTest(cached=cached):
                self.progress.clear()
                stats = self.run_sim(pairs)
                self.assertEqual(sorted(done for done, *_ in self.progress), [2, 4, 6, 8])
                self.assertEqual({(total, job["log"].name, was_cached)
                                  for _, total, job, was_cached, _ in self.progress},
                                 {(8, name, cached) for name in logs})
                # The fake Forge always lets seat 1 win, and seats alternate between batches. It logs no
                # first player, so its games count in the totals but not on the play or on the draw.
                self.assertEqual(stats, {pair: {"me": 2, "opp": 2, "draws": 0, "missing": 0,
                                                "on_play_wins": 0, "on_play_games": 0,
                                                "on_draw_wins": 0, "on_draw_games": 0,
                                                "tally": {(None, True, None): 2, (None, False, None): 2}}
                                         for pair in pairs})
        self.assertEqual([forge_games(p.cmd) for p in self.launches].count(1), 4, "one test game per pair per run")
        self.assertEqual(self.logs(), sorted(logs + ("probe_m1_o1.log", "probe_m2_o1.log")))

    def test_on_the_play_and_on_the_draw_come_from_each_games_first_player(self):
        self.args.games, self.args.batch = 10, 5
        samples = {"me1.dck": fixture("sim_green_vs_red.txt"),     # batch 1: my deck in seat 1
                   "opp1.dck": fixture("sim_green_vs_green.txt")}  # batch 2: my deck in seat 2

        def script(proc):
            return win(1) if forge_games(proc.cmd) == 1 else samples[first_deck(proc.cmd)]
        stats = self.run_sim([(0, 0)], script)
        # Batch 1: on the play in game 1 (won), on the draw in games 2-5 (won all four).
        # Batch 2: on the play in games 3 and 5 (won both), on the draw in games 1, 2 and 4 (won game 1).
        # The tally keeps each game as (side, won, rounds), for the goldfish report.
        self.assertEqual(stats, {(0, 0): {"me": 8, "opp": 2, "draws": 0, "missing": 0,
                                          "on_play_wins": 3, "on_play_games": 3,
                                          "on_draw_wins": 5, "on_draw_games": 7,
                                          "tally": {("on_play", True, 11): 1, ("on_play", True, 34): 2,
                                                    ("on_draw", True, 8): 1, ("on_draw", True, 9): 1,
                                                    ("on_draw", True, 11): 2, ("on_draw", True, 18): 1,
                                                    ("on_draw", False, 34): 2}}})

    def test_a_draw_counts_on_neither_side_and_a_one_sided_matchup_falls_back_to_all_games(self):
        self.plan = {"mine": self.plan["mine"][:1], "theirs": self.plan["theirs"][:1]}
        self.args.games = self.args.batch = 2  # one batch, my deck in seat 1
        output = ("Turn: Turn 1 (Ai(1)-Me1)\nGame Outcome: Turn 7\n" + win(1, seat=1)  # I play first and win
                  + "Turn: Turn 1 (Ai(2)-Opp1)\nGame Outcome: Turn 9\n" + draw(2))    # they play first: a draw
        stats = self.run_sim([(0, 0)], lambda proc: win(1) if forge_games(proc.cmd) == 1 else output)
        # The tally keeps the draw, on its side, as a game not won.
        self.assertEqual(stats, {(0, 0): {"me": 1, "opp": 0, "draws": 1, "missing": 0,
                                          "on_play_wins": 1, "on_play_games": 1,
                                          "on_draw_wins": 0, "on_draw_games": 0,
                                          "tally": {("on_play", True, 7): 1, ("on_draw", False, 9): 1}}})
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.report(self.plan, stats, self.dir)
        text = (self.dir / "results.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(text[4], f"  vs {'Opp1 WU':<32} 100.0%  (21%-100%, 1 games)  all games (play/draw blend n/a)"
                                  "  [1 draws]")
        with open(self.dir / "results.csv", newline="", encoding="utf-8") as fh:
            row = next(csv.DictReader(fh))
        self.assertEqual([row[c] for c in ("draws", "on_play_wins", "on_play_games", "on_draw_games",
                                           "blend_win_pct", "blend_ci_low", "blend_ci_high")],
                         ["1", "1", "1", "0", "", "", ""])

    def test_a_failed_test_game_on_the_second_pair_stops_the_run(self):
        self.args.workers = 1

        def script(proc):
            if "opp2.dck" in proc.cmd:
                return "java.lang.RuntimeException: Card Glorpbat not found\n"
            return game_results(forge_games(proc.cmd))
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.run_sim([(0, 0), (0, 1)], script)
        message = str(cm.exception)
        self.assertTrue(message.startswith("Test game Me1 RG vs Opp2 BR: Forge did not report a game result. "
                                           "End of its output:\n\n"), message)
        self.assertIn("Card Glorpbat not found", message)
        # A card Forge doesn't know no longer fails the test game: Forge plays it as a card that does nothing.
        self.assertTrue(message.endswith("\n\nCheck the Forge path and that Java 17+ is installed."), message)
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 1], "a full batch started")
        self.assertEqual(self.logs(), ["probe_m1_o1.log", "probe_m1_o2.log"])

    def test_a_card_forge_doesnt_know_in_a_test_game_stops_the_run_before_the_first_batch(self):
        cases = {  # Forge's output (stdout, stderr), and the cards named
            "one card on stderr": ((win(1), unsupported("Gornn")), '"Gornn"'),
            "two cards, each named once": ((win(1), unsupported("Gornn") + unsupported("Borborygmos, Enraged")
                                            + unsupported("Gornn")), '"Gornn", "Borborygmos, Enraged"'),
            "on stdout": ((unsupported("Gornn") + win(1), ""), '"Gornn"'),
            "a name never runs past its line": ((win(1), 'An unsupported card was requested: "Cut off\n'
                                                 'java.lang.Error: "x"\n' + unsupported("Gornn")), '"Gornn"'),
        }
        for name, (output, named) in cases.items():
            with self.subTest(name):
                self.launches.clear()
                with self.assertRaises(sealed_sim.SimError) as cm:
                    self.run_sim([(0, 0)], lambda proc: output)
                self.assertEqual(str(cm.exception), "Forge doesn't know these cards, so it would play them as cards "
                                                    f"that do nothing: {named}. Check their spelling in the pool "
                                                    "file and the deck, or update Forge.")
                self.assertEqual([forge_games(p.cmd) for p in self.launches], [1], "a full batch started")

    def test_the_cards_forge_doesnt_know_are_named_from_every_test_game(self):
        def script(proc):
            return win(1), unsupported("Gornn" if "opp1.dck" in proc.cmd else "Blorp")
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.run_sim([(0, 0), (0, 1)], script)
        message = str(cm.exception)
        self.assertEqual((message.count('"Gornn"'), message.count('"Blorp"')), (1, 1), message)
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 1], "a full batch started")

    UNKNOWN_GORNN = ("\n\nForge doesn't know these cards, so it would play them as cards that do nothing: \"Gornn\". "
                     "Check their spelling in the pool file and the deck, or update Forge.")

    def test_a_test_game_with_no_result_also_names_its_cards_forge_doesnt_know(self):
        # The error after the warning is long, so the end of Forge's output shown no longer has the warning.
        error = "java.lang.NullPointerException\n" + "".join(f"\tat forge.Step{k}\n" for k in range(500))
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.run_sim([(0, 0)], lambda proc: ("", unsupported("Gornn") + error))
        message = str(cm.exception)
        self.assertTrue(message.startswith("Test game Me1 RG vs Opp1 WU: Forge did not report a game result."), message)
        self.assertTrue(message.endswith("\n\nCheck the Forge path and that Java 17+ is installed." + self.UNKNOWN_GORNN),
                        message[-400:])
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1], "a full batch started")

    def test_a_test_game_with_no_result_names_the_cards_earlier_test_games_found(self):
        self.args.workers = 1

        def script(proc):
            if "opp1.dck" in proc.cmd:
                return win(1), unsupported("Gornn")
            time.sleep(0.2)  # so the run reads the first test game's result before this one's
            return "java.lang.RuntimeException: Card Glorpbat not found\n"
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.run_sim([(0, 0), (0, 1)], script)
        message = str(cm.exception)
        self.assertTrue(message.startswith("Test game Me1 RG vs Opp2 BR: Forge did not report a game result."), message)
        self.assertTrue(message.endswith(self.UNKNOWN_GORNN), message)
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 1], "a full batch started")

    def test_a_batch_whose_log_names_a_card_forge_doesnt_know_plays_again(self):
        # As after Forge is replaced at the same path: the test game passes and the fingerprints still match.
        self.run_sim([(0, 0)])  # a clean test game, then two batches of 2
        log = self.dir / "logs" / "m1_o1_b002.log"
        log.write_text(log.read_text(encoding="utf-8") + unsupported("Gornn"), encoding="utf-8")  # in its stderr
        self.launches.clear()
        self.assertEqual(set(self.run_sim([(0, 0)])), {(0, 0)})
        # The test game, then only that batch (its seats swapped): the clean one is reused.
        self.assertEqual([(forge_games(p.cmd), first_deck(p.cmd)) for p in self.launches],
                         [(1, "me1.dck"), (2, "opp1.dck")])

    def test_a_test_game_without_unknown_cards_goes_on_to_the_batches(self):
        script = lambda proc: (game_results(forge_games(proc.cmd)), "Upcoming set XYZ\n")  # noqa: E731
        self.assertEqual(set(self.run_sim([(0, 0)], script)), {(0, 0)})
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 2, 2])

    def test_no_java_on_the_path_is_a_plain_error_and_finished_batches_stay(self):
        (self.dir / "logs").mkdir()
        finished = self.write("logs/m1_o1_b001.log", "a finished batch")

        def no_file(cmd, **kwargs):
            raise FileNotFoundError(2, "The system cannot find the file specified")
        with mock.patch.object(sealed_sim.subprocess, "Popen", no_file), \
                mock.patch("sys.stdout", new_callable=io.StringIO), self.assertRaises(sealed_sim.SimError) as cm:
            sealed_sim.run_sim(self.plan, [(0, 0)], self.args)
        self.assertEqual(str(cm.exception), "Java wasn't found. Forge needs Java 17 or newer, installed and on the PATH.")
        self.assertEqual(finished.read_text(encoding="utf-8"), "a finished batch")
        # Only a missing java is Java's fault: a Forge started on its own (forge.exe) still raises as before.
        self.args.forge = str(self.write("forge.exe", ""))
        with mock.patch.object(sealed_sim.subprocess, "Popen", no_file), \
                mock.patch("sys.stdout", new_callable=io.StringIO), self.assertRaises(FileNotFoundError):
            sealed_sim.run_sim(self.plan, [(0, 0)], self.args)


class CmdSimTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.plan = {"mine": [{"label": "Me1", "file": "me1.dck"}, {"label": "Me2", "file": "me2.dck"}],
                     "theirs": [{"label": "Opp1", "file": "opp1.dck"}, {"label": "Opp2", "file": "opp2.dck"}]}
        self.write("plan.json", json.dumps(self.plan))
        self.args = argparse.Namespace(out=str(self.dir))

    def test_runs_every_pair_prints_progress_and_reports(self):
        def fake_run_sim(plan, pairs, args, progress=None, cancel=None):
            self.pairs = pairs
            progress(2, 8, {}, True, 90)
            return {"stats": 1}
        with mock.patch.object(sealed_sim, "run_sim", fake_run_sim), \
                mock.patch.object(sealed_sim, "report") as report, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            sealed_sim.cmd_sim(self.args)
        self.assertEqual(self.pairs, [(0, 0), (0, 1), (1, 0), (1, 1)])
        self.assertEqual(out.getvalue(), "  2/8 games done (from earlier run), about 2 min left\n")
        report.assert_called_once_with(self.plan, {"stats": 1}, self.dir)

    def test_ctrl_c_prints_stopped_and_exits_130_without_a_report(self):
        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt
        with mock.patch.object(sealed_sim, "run_sim", interrupted), \
                mock.patch.object(sealed_sim, "report") as report, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                self.assertRaises(SystemExit) as cm:
            sealed_sim.cmd_sim(self.args)
        self.assertEqual(cm.exception.code, 130)
        self.assertEqual(err.getvalue(), "Stopped. Finished batches are kept; run sim again to resume.\n")
        report.assert_not_called()

    def test_a_damaged_plan_json_is_a_plain_message_for_sim_and_goldfish(self):
        plan = self.write("plan.json", json.dumps(self.plan)[:30])
        for command in ("sim", "goldfish"):
            with self.subTest(command):
                argv = ["sealed_sim.py", command, "--forge", str(self.dir / "forge.jar"), "--out", str(self.dir)]
                with mock.patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as cm:
                    sealed_sim.main()
                message = cm.exception.code  # a message: exit code 1
                self.assertTrue(message.startswith(f"{plan} is damaged (") and
                                message.endswith("); run build (or import) again."), message)
                self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["plan.json"])

    def test_a_plan_without_decks_to_play_is_a_plain_message_and_the_old_reports_stay(self):
        old = {name: f"old {name}".encode() for name in ("results.txt", "results.csv", "goldfish.txt", "goldfish.csv",
                                                         "forge.jar")}  # with a jar, no pairs would reach the reports
        for name, data in old.items():
            (self.dir / name).write_bytes(data)
        me, opp = {"label": "Me1", "file": "me1.dck"}, {"label": "Opp1", "file": "opp1.dck", "likelihood": 1}
        plans = {"sim": [{"mine": [], "theirs": []}, {}, [], {"mine": [me]}, {"mine": [me], "theirs": []},
                         {"mine": [None], "theirs": [opp]}, {"mine": [{"label": "Me1"}], "theirs": [opp]},
                         {"mine": [me], "theirs": [dict(opp, likelihood="60%")]},
                         {"mine": [me], "theirs": [dict(opp, likelihood=10 ** 400)]},  # too large for a float
                         {"mine": [me], "theirs": [dict(opp, likelihood=float("nan"))]}],
                 "goldfish": [{"mine": [], "theirs": [opp]}, {}, {"theirs": [opp]}, {"mine": [None]},
                              {"mine": [{"file": "me1.dck"}]}, {"mine": me}]}
        for command, damaged in plans.items():
            for plan in damaged:
                with self.subTest(command=command, plan=plan):
                    path = self.write("plan.json", json.dumps(plan))
                    argv = ["sealed_sim.py", command, "--forge", str(self.dir / "forge.jar"), "--out", str(self.dir)]
                    with mock.patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as cm:
                        sealed_sim.main()  # Forge can't start: setUpModule refuses it
                    self.assertEqual(cm.exception.code, f"{path} is damaged (its decks are missing or incomplete); "
                                                        "run build (or import) again.")
                    self.assertEqual({name: (self.dir / name).read_bytes() for name in old}, old)
                    self.assertEqual(sorted(p.name for p in self.dir.iterdir()), sorted([*old, "plan.json"]))

    def test_goldfish_needs_only_my_decks(self):
        for theirs in ({}, {"theirs": [{"label": "Opp1", "file": "opp1.dck", "likelihood": float("nan")}]}):
            with self.subTest(theirs=theirs):
                self.write("plan.json", json.dumps({"mine": self.plan["mine"], **theirs}))
                with mock.patch.object(sealed_sim, "run_sim", return_value={}) as run_sim, \
                        mock.patch.object(sealed_sim, "goldfish_report") as goldfish_report:
                    sealed_sim.cmd_goldfish(self.args)
                self.assertEqual(run_sim.call_args.args[1], [(0, 0), (1, 0)])
                goldfish_report.assert_called_once()


GOLDFISH_COLUMNS = ["my_deck", "side", "games", "wins", "not_won", "median_turns", "q1_turns", "q3_turns",
                    "turn_counts"]


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


class GoldfishTest(TempDirTest):
    """The goldfish command: each of my decks against 40 Plains that do nothing, in Forge."""

    def setUp(self):
        super().setUp()
        (self.dir / "decks").mkdir()
        for name in ("me1.dck", "me2.dck", "opp1.dck"):
            (self.dir / "decks" / name).write_text(f"[metadata]\nName={name}\n[Main]\n40 Forest\n", encoding="utf-8")
        self.write("forge.jar", "")
        self.write("plan.json", json.dumps({
            "mine": [{"label": "Me1 RG", "file": "me1.dck"}, {"label": "Me2 UB", "file": "me2.dck"}],
            "theirs": [{"label": "Opp1 WU", "file": "opp1.dck", "likelihood": 1.0}]}))
        self.launches = []

    def test_cli_plays_each_of_my_decks_against_40_plains_and_reports_turns_to_win(self):
        # Me2's first batch (Me2 in seat 1): on the draw a win on turn 7, a loss (decking) and a draw; then a win
        # with no logged first player, and a fifth game with no result.
        me2 = ("Turn: Turn 1 (Ai(2)-Goldfish)\nGame Outcome: Turn 7\n" + win(1, seat=1)
               + "Turn: Turn 1 (Ai(2)-Goldfish)\nGame Outcome: Turn 30\n" + win(2, seat=2)
               + "Turn: Turn 1 (Ai(2)-Goldfish)\nGame Outcome: Turn 40\n" + draw(3) + win(4, seat=1))
        samples = {"me1.dck": fixture("sim_green_vs_lands.txt"),     # my deck in seat 1
                   "me2.dck": me2,
                   "goldfish.dck": fixture("sim_lands_vs_red.txt")}  # the goldfish in seat 1

        def script(proc):
            return win(1) if forge_games(proc.cmd) == 1 else samples[first_deck(proc.cmd)]
        argv = ["sealed_sim.py", "goldfish", "--forge", str(self.dir / "forge.jar"), "--out", str(self.dir),
                "--games", "10", "--batch", "5", "--workers", "1"]
        with fake_forge(script, self.launches), mock.patch.object(sys, "argv", argv), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            sealed_sim.main()

        self.assertEqual((self.dir / "decks" / "goldfish.dck").read_text(encoding="utf-8"),
                         "[metadata]\nName=Goldfish\n[Main]\n40 Plains\n[Sideboard]\n")
        # Forge still gets a list of arguments, no shell; only my decks and the goldfish play.
        self.assertTrue(all(isinstance(p.cmd, list) and not p.kwargs.get("shell") for p in self.launches))
        played = {tuple(p.cmd[p.cmd.index("-d") + 1:p.cmd.index("-d") + 3]) for p in self.launches}
        self.assertEqual(played, {("me1.dck", "goldfish.dck"), ("goldfish.dck", "me1.dck"),
                                  ("me2.dck", "goldfish.dck"), ("goldfish.dck", "me2.dck")})
        # Its logs are prefixed, so they never overwrite sim's or get reused as them.
        self.assertEqual(sorted(p.name for p in (self.dir / "logs").iterdir()),
                         ["goldfish_m1_o1_b001.log", "goldfish_m1_o1_b002.log", "goldfish_m2_o1_b001.log",
                          "goldfish_m2_o1_b002.log", "goldfish_probe_m1_o1.log", "goldfish_probe_m2_o1.log"])
        self.assertFalse((self.dir / "results.txt").exists())

        # Me1: on the draw in all 5 games of batch 1 (turns 5, 6, 6, 6, 6); in batch 2 on the play in game 1
        # (turn 6), then on the draw (turns 6, 5, 6, 5).
        text = (self.dir / "goldfish.txt").read_text(encoding="utf-8")
        self.assertIn(text, out.getvalue())
        # The number is Forge's round (Game Outcome: Turn N), not a count of my deck's own turns.
        self.assertEqual(text.splitlines()[1], "GOLDFISH: the Forge round in which your deck beat 40 Plains that "
                                               "do nothing (round N is usually your deck's Nth turn)")
        self.assertEqual(text.splitlines()[3:12], [
            "Me1 RG",
            "  on the play: 1 games, 1 won, 0 not won  |  median round 6, middle half 6-6  |  wins by round 6:1",
            "  on the draw: 9 games, 9 won, 0 not won  |  median round 6, middle half 5-6  |  wins by round 5:3 6:6",
            "",
            "Me2 UB",
            "  on the play: 1 games, 1 won, 0 not won  |  median round 6, middle half 6-6  |  wins by round 6:1",
            "  on the draw: 7 games, 5 won, 2 not won  |  median round 6, middle half 5-6  "
            "|  wins by round 5:2 6:2 7:1",
            "  on neither side: 1 games with no logged first player, 1 games with no result",
            "",
        ])
        # The goldfish doesn't always lose (Me2 lost and drew), so the footer doesn't claim it does.
        self.assertEqual(text.splitlines()[12:], [
            "Not won = lost (e.g. ran out of cards) or drawn. Middle half = the middle 50% of the winning rounds.",
            "A deck that wins consistently is usually on the draw after game 1, because Forge has the previous "
            "game's loser play first. --batch 1 starts a new match for each game: that reduces the skew but "
            "doesn't force an even split, and each game then waits about 15 s for Forge to start.",
        ])
        self.assertEqual(read_csv(self.dir / "goldfish.csv"), [
            GOLDFISH_COLUMNS,
            ["Me1 RG", "on_play", "1", "1", "0", "6", "6", "6", "6:1"],
            ["Me1 RG", "on_draw", "9", "9", "0", "6", "5", "6", "5:3 6:6"],
            ["Me2 UB", "on_play", "1", "1", "0", "6", "6", "6", "6:1"],
            ["Me2 UB", "on_draw", "7", "5", "2", "6", "5", "6", "5:2 6:2 7:1"],
        ])

    def test_ctrl_c_exits_130_and_says_to_run_goldfish_again(self):
        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt
        with mock.patch.object(sealed_sim, "run_sim", interrupted), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit) as cm:
            sealed_sim.cmd_goldfish(argparse.Namespace(out=str(self.dir)))
        self.assertEqual(cm.exception.code, 130)
        self.assertEqual(err.getvalue(), "Stopped. Finished batches are kept; run goldfish again to resume.\n")
        self.assertFalse((self.dir / "goldfish.txt").exists())

    def test_no_plan_json_is_a_plain_error(self):
        (self.dir / "plan.json").unlink()
        with self.assertRaises(sealed_sim.SimError) as cm:
            sealed_sim.cmd_goldfish(argparse.Namespace(out=str(self.dir)))
        self.assertEqual(str(cm.exception), f"No {self.dir / 'plan.json'}; run build (or import) first.")


class GoldfishReportTest(TempDirTest):
    def test_quartiles_counts_and_sides_with_no_wins(self):
        plan = {"mine": [{"label": "Me1"}, {"label": "Me2"}, {"label": "Me3"}]}
        stats = {(0, 0): {"missing": 0, "tally": {("on_play", True, 4): 1, ("on_play", True, 5): 1,
                                                  ("on_play", True, 6): 1, ("on_play", True, 8): 1,
                                                  ("on_draw", False, 30): 2}},
                 (1, 0): {"missing": 0, "tally": {("on_draw", True, 7): 1}}}  # Me3: no games at all
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.goldfish_report(plan, stats, self.dir)
        # statistics.quantiles, method="inclusive"; one win gives that turn for all three.
        self.assertEqual(read_csv(self.dir / "goldfish.csv"), [
            GOLDFISH_COLUMNS,
            ["Me1", "on_play", "4", "4", "0", "5.5", "4.75", "6.5", "4:1 5:1 6:1 8:1"],
            ["Me1", "on_draw", "2", "0", "2", "", "", "", ""],
            ["Me2", "on_play", "0", "0", "0", "", "", "", ""],
            ["Me2", "on_draw", "1", "1", "0", "7", "7", "7", "7:1"],
            ["Me3", "on_play", "0", "0", "0", "", "", "", ""],
            ["Me3", "on_draw", "0", "0", "0", "", "", "", ""],
        ])
        text = (self.dir / "goldfish.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("  on the play: 4 games, 4 won, 0 not won  |  median round 5.5, middle half 4.75-6.5  "
                      "|  wins by round 4:1 5:1 6:1 8:1", text)
        self.assertIn("  on the draw: 2 games, 0 won, 2 not won", text)

    def test_a_win_with_no_logged_round_counts_as_a_win_and_is_noted(self):
        # A logged opener and winner but no Game Outcome line: parse_games gives rounds=None.
        plan = {"mine": [{"label": "Me1"}, {"label": "Me2"}]}
        stats = {(0, 0): {"missing": 0, "tally": {("on_draw", True, None): 1, ("on_draw", True, 5): 1}},
                 (1, 0): {"missing": 0, "tally": {("on_play", True, None): 2}}}
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.goldfish_report(plan, stats, self.dir)
        # The CSV keeps its columns: turn_counts can sum to less than wins.
        self.assertEqual(read_csv(self.dir / "goldfish.csv"), [
            GOLDFISH_COLUMNS,
            ["Me1", "on_play", "0", "0", "0", "", "", "", ""],
            ["Me1", "on_draw", "2", "2", "0", "5", "5", "5", "5:1"],
            ["Me2", "on_play", "2", "2", "0", "", "", "", ""],
            ["Me2", "on_draw", "0", "0", "0", "", "", "", ""],
        ])
        text = (self.dir / "goldfish.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("  on the draw: 2 games, 2 won, 0 not won  |  median round 5, middle half 5-5  "
                      "|  wins by round 5:1  |  1 win with no logged round", text)
        self.assertIn("  on the play: 2 games, 2 won, 0 not won  |  2 wins with no logged round", text)


class WilsonTest(unittest.TestCase):
    def test_known_intervals(self):
        self.assertEqual(sealed_sim.wilson(0, 0), (0.0, 0.0))
        lo, hi = sealed_sim.wilson(50, 100)
        self.assertAlmostEqual(lo, 0.40383, places=4)
        self.assertAlmostEqual(hi, 0.59617, places=4)
        lo, hi = sealed_sim.wilson(10, 10)
        self.assertAlmostEqual(lo, 0.72246, places=4)
        self.assertAlmostEqual(hi, 1.0, places=9)


class BlendTest(unittest.TestCase):
    """The 50/50 play/draw win rate, with a 95% range built from both sides' Wilson ranges (MOVER)."""

    def assert_blend(self, counts, expected):
        for got, want in zip(sealed_sim.blend(*counts), expected, strict=True):
            self.assertAlmostEqual(got, want, places=5)

    def test_even_sides(self):
        # Each side's Wilson range is 0.40383-0.59617 (WilsonTest), so the blend's is sqrt(2)/2 as wide.
        self.assert_blend((50, 100, 50, 100), (0.5, 0.431997, 0.568003))

    def test_a_thin_side_widens_the_range_on_its_side(self):
        self.assert_blend((50, 100, 10, 10), (0.75, 0.603135, 0.798085))
        self.assert_blend((50, 100, 1, 1), (0.75, 0.350368, 0.798085))
        self.assert_blend((9, 10, 0, 1), (0.45, 0.297922, 0.848848))

    def test_all_wins_ends_at_1(self):
        self.assert_blend((1, 1, 4, 4), (1.0, 0.533745, 1.0))

    def test_a_side_with_no_decided_games_has_no_blend(self):
        for counts in ((0, 0, 30, 40), (30, 40, 0, 0), (0, 0, 0, 0)):
            with self.subTest(counts):
                self.assertIsNone(sealed_sim.blend(*counts))


class ReportTest(TempDirTest):
    OLD_COLUMNS = ["my_deck", "opponent_deck", "opponent_likelihood", "my_wins", "opp_wins", "draws",
                   "no_result", "win_pct", "ci_low", "ci_high"]
    NEW_COLUMNS = ["on_play_wins", "on_play_games", "on_play_win_pct", "on_play_ci_low", "on_play_ci_high",
                   "on_draw_wins", "on_draw_games", "on_draw_win_pct", "on_draw_ci_low", "on_draw_ci_high",
                   "blend_win_pct", "blend_ci_low", "blend_ci_high"]

    # My deck won 80% on the play and 80% on the draw.
    EIGHTY = {"me": 16, "opp": 4, "draws": 0, "missing": 0, "on_play_wins": 8, "on_play_games": 10,
              "on_draw_wins": 8, "on_draw_games": 10}

    def setUp(self):
        super().setUp()
        self.report([("Opp1 WU", 0.75), ("Opp2 BR", 0.25)], [
            {"me": 60, "opp": 50, "draws": 2, "missing": 1, "on_play_wins": 50, "on_play_games": 100,
             "on_draw_wins": 10, "on_draw_games": 10},
            # One-sided: my deck was never on the play, and 5 games logged no first player.
            {"me": 33, "opp": 12, "draws": 0, "missing": 0, "on_play_wins": 0, "on_play_games": 0,
             "on_draw_wins": 30, "on_draw_games": 40}])

    def report(self, opponents, stats):
        """Report Me1 RG against each (label, likelihood) with its stats; read back the text and CSV."""
        plan = {"mine": [{"label": "Me1 RG"}],
                "theirs": [{"label": label, "likelihood": lk} for label, lk in opponents]}
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.report(plan, {(0, j): s for j, s in enumerate(stats)}, self.dir)
        self.text = (self.dir / "results.txt").read_text(encoding="utf-8").splitlines()
        with open(self.dir / "results.csv", newline="", encoding="utf-8") as fh:
            self.header = next(csv.reader(fh))
            fh.seek(0)
            self.rows = list(csv.DictReader(fh))

    def test_no_decided_games_is_n_a_and_leaves_the_expected_number_n_a(self):
        # Only draws and games with no result: missing evidence must not count as losses.
        nothing = dict(sealed_sim.EMPTY_STATS, draws=3, missing=2)
        self.report([("Opp1 WU", 0.5), ("Opp2 BR", 0.5)], [self.EIGHTY, nothing])
        self.assertEqual(self.text[3:9], [
            "Me1 RG",
            f"  vs {'Opp1 WU':<32}  80.0%  (58%-90%, 20 games)",
            "      on the play 80.0% (49%-94%, 10 games)  |  on the draw 80.0% (49%-94%, 10 games)"
            "  |  all games 80.0%",
            f"  vs {'Opp2 BR':<32}    n/a  (0 decided games)  [3 draws, 2 games with no result]",
            "      on the play n/a (0 games)  |  on the draw n/a (0 games)  |  all games n/a",
            "  => expected vs this opponent (weighted by likelihood): n/a (no decided games vs Opp2 BR)",
        ])
        # The CSV is unchanged: the same columns and the same values as before for 0 decided games.
        self.assertEqual([self.rows[1][c] for c in self.OLD_COLUMNS],
                         ["Me1 RG", "Opp2 BR", "0.5", "0", "0", "3", "2", "0.0", "0.0", "0.0"])
        self.assertEqual([self.rows[1][c] for c in self.NEW_COLUMNS], ["0", "0", "", "", "", "0", "0", "", "", "",
                                                                       "", "", ""])

    def test_a_real_0_win_matchup_counts_and_an_unlikely_deck_with_no_games_does_not(self):
        swept = {"me": 0, "opp": 10, "draws": 0, "missing": 0, "on_play_wins": 0, "on_play_games": 5,
                 "on_draw_wins": 0, "on_draw_games": 5}
        self.report([("Opp1 WU", 0.5), ("Opp2 BR", 0.5), ("Opp3 GW", 0)],
                    [swept, self.EIGHTY, dict(sealed_sim.EMPTY_STATS)])
        self.assertEqual(self.text[4], f"  vs {'Opp1 WU':<32}   0.0%  (0%-31%, 10 games)")
        self.assertEqual(self.text[8], f"  vs {'Opp3 GW':<32}    n/a  (0 decided games)")
        # 0.5 x 0.0% + 0.5 x 80.0%; Opp3 GW has likelihood 0, so its missing games don't matter.
        self.assertEqual(self.text[10], "  => expected vs this opponent (weighted by likelihood): 40.0%")

    def test_the_headline_names_decided_games_with_no_logged_first_player(self):
        # One win on the play and one on the draw, plus 8 losses whose first player wasn't logged.
        self.report([("Opp1 WU", 1)], [{"me": 2, "opp": 8, "draws": 0, "missing": 0, "on_play_wins": 1,
                                        "on_play_games": 1, "on_draw_wins": 1, "on_draw_games": 1}])
        self.assertEqual(self.text[4:7], [
            f"  vs {'Opp1 WU':<32} 100.0%  (44%-100%, 10 games, 8 with no logged first player)",
            "      on the play 100.0% (21%-100%, 1 games)  |  on the draw 100.0% (21%-100%, 1 games)"
            "  |  all games 20.0%",
            "  => expected vs this opponent (weighted by likelihood): 100.0%",
        ])

    def test_text_headline_is_the_blend_with_each_side_and_all_games_below(self):
        self.assertEqual(self.text[1], "RESULTS (your win % per matchup: 50/50 play/draw blend, 95% range, "
                                       "draws excluded)")
        self.assertEqual(self.text[3:9], [
            "Me1 RG",
            f"  vs {'Opp1 WU':<32}  75.0%  (60%-80%, 110 games)  [2 draws, 1 games with no result]",
            "      on the play 50.0% (40%-60%, 100 games)  |  on the draw 100.0% (72%-100%, 10 games)"
            "  |  all games 54.5%",
            # No games on the play: the headline is the all-games number, marked as such.
            f"  vs {'Opp2 BR':<32}  73.3%  (59%-84%, 45 games)  all games (play/draw blend n/a)",
            "      on the play n/a (0 games)  |  on the draw 75.0% (60%-86%, 40 games)  |  all games 73.3%",
            # 0.75 x 75.0% (blend) + 0.25 x 73.3% (all games).
            "  => expected vs this opponent (weighted by likelihood): 74.6%  (all games where the blend is n/a)",
        ])

    def test_csv_keeps_every_column_and_adds_the_split_at_the_end(self):
        self.assertEqual(self.header, self.OLD_COLUMNS + self.NEW_COLUMNS)
        self.assertEqual([[row[c] for c in self.OLD_COLUMNS] for row in self.rows], [
            ["Me1 RG", "Opp1 WU", "0.75", "60", "50", "2", "1", "0.5455", "0.4524", "0.6354"],
            ["Me1 RG", "Opp2 BR", "0.25", "33", "12", "0", "0", "0.7333", "0.5896", "0.8404"],
        ])
        self.assertEqual([[row[c] for c in self.NEW_COLUMNS] for row in self.rows], [
            ["50", "100", "0.5", "0.4038", "0.5962", "10", "10", "1.0", "0.7225", "1.0", "0.75", "0.6031", "0.7981"],
            ["0", "0", "", "", "", "30", "40", "0.75", "0.5981", "0.8581", "", "", ""],
        ])


class WriteDecksTest(TempDirTest):
    def result(self, opp_likelihoods):
        land = [{"count": 38, "name": "Forest"}]
        opp = [{"name": f"Opp Deck {i}", "colors": "WU", "likelihood": lk, "plan": "Fly over.",
                "main": [{"count": 2, "name": "Horta"}] + land}
               for i, lk in enumerate(opp_likelihoods, 1)]
        return {"analysis": "Green is deep.",
                "my_decks": [{"name": "RG Landfall", "colors": "RG", "likelihood": 0,
                              "plan": "Ramp and stomp.", "sideboard_notes": "Bring in Bolt.",
                              "main": [{"count": 2, "name": "Horta"}] + land}],
                "opponent_decks": opp}

    def test_writes_dck_plan_and_summary(self):
        plan = sealed_sim.write_decks(self.result([3, 1]), self.dir)

        dck = (self.dir / "decks" / "me1_RG-Landfall.dck").read_text(encoding="utf-8")
        self.assertEqual(dck, "[metadata]\nName=Me1-RG-Landfall\n[Main]\n2 Horta\n38 Forest\n[Sideboard]\n")
        self.assertTrue((self.dir / "decks" / "opp2_Opp-Deck-2.dck").exists())

        self.assertEqual(plan, json.loads((self.dir / "plan.json").read_text(encoding="utf-8")))
        self.assertEqual(plan["analysis"], "Green is deep.")
        self.assertEqual(plan["mine"], [{"label": "Me1 RG Landfall", "file": "me1_RG-Landfall.dck",
                                         "likelihood": 0, "colors": "RG", "plan": "Ramp and stomp.",
                                         "sideboard_notes": "Bring in Bolt."}])
        self.assertEqual([o["sideboard_notes"] for o in plan["theirs"]], ["", ""])  # Claude may leave them out
        self.assertEqual([(o["label"], o["file"], o["likelihood"]) for o in plan["theirs"]], [
            ("Opp1 Opp Deck 1", "opp1_Opp-Deck-1.dck", 0.75),
            ("Opp2 Opp Deck 2", "opp2_Opp-Deck-2.dck", 0.25),
        ])

        summary = (self.dir / "decks.md").read_text(encoding="utf-8")
        for line in ("# Deck plan", "## Me1 RG Landfall (RG)", "    2 Horta",
                     "Sideboard: Bring in Bolt.", "## Opp1 Opp Deck 1 (WU) - likelihood 75%"):
            self.assertIn(line, summary.splitlines())

    def test_zero_likelihoods_split_evenly(self):
        plan = sealed_sim.write_decks(self.result([0, 0]), self.dir)
        self.assertEqual([o["likelihood"] for o in plan["theirs"]], [0.5, 0.5])


if __name__ == "__main__":
    unittest.main()
