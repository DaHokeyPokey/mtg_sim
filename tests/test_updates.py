"""desktop/updates.py (#85): the check for a newer release on GitHub, the download and its checksum, and how the
installer or the .deb is handed over. Offline: a fake urlopen answers for GitHub. It runs without PySide6."""
import hashlib
import io
import json
import os
import socket
import sys
import tempfile
import tomllib
import unittest
import urllib.error
from pathlib import Path, PurePosixPath
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import updates  # noqa: E402
from sealed_sim import SimError  # noqa: E402

APP_VERSION = updates.app_version  # the real one: the tests put a fake in its place

LATEST = "https://api.github.com/repos/DaHokeyPokey/mtg_sim/releases/latest"
NOTES = "https://github.com/DaHokeyPokey/mtg_sim/releases/tag/v0.2.0"
BASE = "https://github.com/DaHokeyPokey/mtg_sim/releases/download/v0.2.0/"
EXE, DEB = "mtg-sim-0.2.0-setup.exe", "mtg-sim_0.2.0_amd64.deb"
FILES = {EXE: b"MZ a fake installer", DEB: b"!<arch> a fake .deb"}
FAKE_KEY = "sk-ant-fake-key-for-tests"


def sums(files=FILES):
    """SHA256SUMS as sha256sum writes it: the hash, two spaces, the file name."""
    return "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items()).encode()


def answer(tag="v0.2.0", names=(EXE, DEB, "SHA256SUMS"), base=BASE, notes=NOTES):
    """GitHub's answer for the latest release, with what the app reads of it."""
    return {"tag_name": tag, "html_url": notes, "name": tag, "draft": False, "prerelease": False,
            "assets": [{"name": name, "browser_download_url": base + name, "size": 1} for name in names]}


class Response(io.BytesIO):
    def __init__(self, data, url):
        super().__init__(data)
        self.url = url  # where the answer came from, after any redirect


class GitHub:
    """Stands in for urllib.request.urlopen. It answers by URL from self.answers and keeps every request."""

    def __init__(self, **answers):
        self.answers = {LATEST: json.dumps(answer()).encode(), BASE + "SHA256SUMS": sums(),
                        **{BASE + name: data for name, data in FILES.items()}, **answers}
        self.requests = []

    def __call__(self, request, timeout=None):
        assert timeout, "every request has a timeout"
        self.requests.append(request)
        url = getattr(request, "full_url", request)
        served = self.answers[url]
        if isinstance(served, BaseException):
            raise served
        return served if isinstance(served, io.IOBase) else Response(served, url)

    def urls(self):
        return [getattr(request, "full_url", request) for request in self.requests]


class UpdatesTest(unittest.TestCase):
    def setUp(self):
        self.github = GitHub()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        for patch in (mock.patch("urllib.request.urlopen", self.github),
                      mock.patch.object(updates.subprocess, "Popen", side_effect=AssertionError("nothing may run")),
                      mock.patch.object(tempfile, "tempdir", str(self.temp)),  # where a new temporary folder goes
                      mock.patch.object(updates, "app_version", return_value="0.1.0"),
                      self.system("Windows", "AMD64")):
            patch.start()
            self.addCleanup(patch.stop)

    def system(self, name, machine):
        return mock.patch.multiple(updates.platform, system=mock.Mock(return_value=name),
                                   machine=mock.Mock(return_value=machine))

    def serve(self, **answers):
        self.github.answers.update(answers)

    def serve_answer(self, **fields):
        self.serve(**{LATEST: json.dumps(answer(**fields)).encode()})

    def assert_refused(self, words, work, *args):
        with self.assertRaises(SimError) as refused:
            work(*args)
        self.assertIn(words, str(refused.exception))
        return str(refused.exception)


class VersionTest(UpdatesTest):
    def test_the_app_knows_its_version_from_pyproject_toml(self):
        with open(ROOT / "pyproject.toml", "rb") as file:
            self.assertEqual(APP_VERSION(), tomllib.load(file)["project"]["version"])

    def test_the_built_app_has_pyproject_toml_where_the_app_reads_it(self):
        # look.py finds the fonts next to it, in desktop/fonts, in the repo and in the built app alike. So the top
        # of the built app, where the spec puts pyproject.toml, is desktop/'s parent, as the repo root is.
        spec = (ROOT / "packaging" / "mtg_sim.spec").read_text(encoding="utf-8")
        self.assertIn('(str(ROOT / "pyproject.toml"), ".")', spec)
        self.assertEqual(updates.PYPROJECT, Path(updates.__file__).parent.parent / "pyproject.toml")
        self.assertEqual(updates.PYPROJECT.resolve(), ROOT / "pyproject.toml")

    def test_versions_are_compared_as_numbers(self):
        for mine, tag, newer in (("0.1.0", "v0.1.0", False), ("0.1.0", "v0.0.9", False), ("0.1.0", "v0.1.1", True),
                                 ("0.1.0", "v0.2.0", True), ("0.9.0", "v0.10.0", True), ("0.10.0", "v0.9.9", False),
                                 ("1.2.3", "v1.2.10", True), ("2.0.0", "v1.99.99", False), ("0.1.0", "v1.0.0", True)):
            with self.subTest(mine=mine, tag=tag):
                updates.app_version.return_value = mine
                self.serve_answer(tag=tag, names=())
                current, release = updates.check()
                self.assertEqual(current, mine)
                self.assertEqual(release and release.version, tag[1:] if newer else None)


class CheckTest(UpdatesTest):
    def test_no_release_newer_than_the_app_means_up_to_date(self):
        self.serve_answer(tag="v0.1.0")
        self.assertEqual(updates.check(), ("0.1.0", None))

    def test_a_newer_release_has_its_version_its_notes_and_the_download_for_windows(self):
        _, release = updates.check()
        self.assertEqual(release, updates.Release("0.2.0", NOTES, EXE, BASE + EXE, BASE + "SHA256SUMS"))

    def test_64_bit_linux_gets_the_deb(self):
        with self.system("Linux", "x86_64"):
            _, release = updates.check()
        self.assertEqual((release.file, release.url), (DEB, BASE + DEB))

    def test_a_system_without_a_release_file_gets_no_download(self):
        for name, machine in ("Darwin", "arm64"), ("Linux", "aarch64"), ("FreeBSD", "amd64"):
            with self.subTest(name), self.system(name, machine):
                _, release = updates.check()
                self.assertEqual((release.version, release.notes, release.file, release.url), ("0.2.0", NOTES, None, None))

    def test_the_download_is_the_asset_with_exactly_that_name(self):
        near = [f"{EXE}.sig", f" {EXE}", EXE.upper(), "mtg-sim-0.2.0-setup.zip", "mtg-sim-0.1.0-setup.exe", DEB]
        self.serve_answer(names=near)
        _, release = updates.check()
        self.assertEqual((release.file, release.url, release.sums), (None, None, None))
        self.serve_answer(names=[*near, EXE])
        self.assertEqual(updates.check()[1].url, BASE + EXE)

    def test_the_check_asks_github_once_with_no_token_and_nothing_about_the_user(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": FAKE_KEY, "GITHUB_TOKEN": "ghp_fake"}):
            updates.check()
        self.assertEqual(self.github.urls(), [LATEST])
        [request] = self.github.requests
        self.assertEqual(request.headers, {})  # only what urllib itself sends
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertNotIn(FAKE_KEY, repr(vars(request)))

    def test_a_tag_that_is_not_vX_Y_Z_fails_the_check(self):
        for tag in ("0.2.0", "v0.2", "v0.2.0.1", "v0.2.0-beta", "V0.2.0", "v0.2.0 ", "nightly", "", "v٠.2.0", 20, None):
            with self.subTest(tag=tag):
                self.serve_answer(tag=tag)
                self.assert_refused("isn't named like a version (vX.Y.Z)", updates.check)

    def test_network_and_github_errors_are_plain_messages(self):
        for served, words in (
                (urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")),
                 "Couldn't reach GitHub ([Errno 11001] getaddrinfo failed). Check your connection and try again."),
                (TimeoutError("timed out"), "Couldn't reach GitHub (timed out). Check your connection and try again."),
                (ConnectionResetError(104, "Connection reset by peer"), "Couldn't reach GitHub ("),
                (urllib.error.HTTPError(LATEST, 404, "Not Found", {}, None),
                 "GitHub answered with error 404: not found. The repository may be private or gone."),
                (urllib.error.HTTPError(LATEST, 403, "rate limit exceeded", {}, None),
                 "GitHub answered with error 403. Try again later."),
                (urllib.error.HTTPError(LATEST, 500, "Server Error", {}, None), "GitHub answered with error 500.")):
            with self.subTest(served=served):
                self.serve(**{LATEST: served})
                message = self.assert_refused(words, updates.check)
                self.assertNotIn("Traceback", message)

    def test_an_answer_the_app_does_not_expect_fails_the_check(self):
        strange = "GitHub's answer wasn't what the app expected"
        for served in (b"<html>rate limited</html>", b"\xff\xfe", b"[]", b'"v0.2.0"', b"{}",
                       json.dumps({"tag_name": "v0.2.0", "html_url": NOTES}).encode(),
                       json.dumps({**answer(), "assets": "mtg-sim-0.2.0-setup.exe"}).encode(),
                       json.dumps({**answer(), "assets": [EXE]}).encode(),
                       json.dumps({**answer(), "assets": [{"name": EXE}]}).encode(),
                       json.dumps({**answer(), "assets": [{"name": ["x"], "browser_download_url": BASE}]}).encode(),
                       json.dumps(answer(notes="http://github.com/DaHokeyPokey/mtg_sim/releases/tag/v0.2.0")).encode(),
                       json.dumps({**answer(), "html_url": None}).encode(),
                       json.dumps(answer(base="http://github.com/DaHokeyPokey/mtg_sim/releases/download/v0.2.0/")).encode(),
                       json.dumps(answer(base="file:///C:/Windows/")).encode()):
            with self.subTest(served=served):
                self.serve(**{LATEST: served})
                self.assert_refused(strange, updates.check)

    def test_a_sha256sums_that_is_not_https_fails_the_check(self):
        listed = answer()
        listed["assets"][-1]["browser_download_url"] = "http://example.com/SHA256SUMS"
        self.serve(**{LATEST: json.dumps(listed).encode()})
        self.assert_refused("GitHub's answer wasn't what the app expected", updates.check)


class DownloadTest(UpdatesTest):
    def release(self, **changes):
        _, release = updates.check()
        self.github.requests.clear()
        return updates.Release(**{**vars(release), **changes})

    def assert_nothing_kept(self):
        self.assertEqual(list(self.temp.iterdir()), [])  # the new folder went, with whatever it held

    def test_a_download_that_matches_sha256sums_is_kept_in_a_new_temporary_folder(self):
        for name, machine, file in ("Windows", "AMD64", EXE), ("Linux", "x86_64", DEB):
            with self.subTest(name), self.system(name, machine):
                path = updates.download(self.release())
                self.assertEqual(path.name, file)
                self.assertEqual(path.read_bytes(), FILES[file])
                self.assertEqual(path.parent.parent, self.temp)
                self.assertEqual(list(path.parent.iterdir()), [path])
                self.assertEqual(self.github.urls(), [BASE + "SHA256SUMS", BASE + file])
                for request in self.github.requests:
                    self.assertEqual(getattr(request, "headers", {}), {})
        self.assertEqual(len(list(self.temp.iterdir())), 2)  # a new folder each time

    def test_a_checksum_mismatch_is_refused_the_file_deleted_and_nothing_run(self):
        self.serve(**{BASE + EXE: b"MZ a broken download"})
        message = self.assert_refused("doesn't match its checksum", updates.download, self.release())
        self.assertIn("deleted", message)
        self.assert_nothing_kept()
        updates.subprocess.Popen.assert_not_called()

    def test_sha256sums_lines_as_sha256sum_writes_them(self):
        good = hashlib.sha256(FILES[EXE]).hexdigest()
        other = hashlib.sha256(b"something else").hexdigest()
        for served in (f"{good}  {EXE}\n", f"{good} *{EXE}\n", f"{good}  {EXE}", f"{other}  {DEB}\n{good}  {EXE}\n"):
            with self.subTest(served=served):
                self.serve(**{BASE + "SHA256SUMS": served.encode()})
                self.assertEqual(updates.download(self.release()).read_bytes(), FILES[EXE])

    def test_sha256sums_is_parsed_strictly(self):
        good = hashlib.sha256(FILES[EXE]).hexdigest()
        other = hashlib.sha256(b"something else").hexdigest()
        for served, words in (
                (f"{other}  {DEB}\n".encode(), f"has no line for {EXE}"),
                (f"{good}  {EXE}\n{good}  {EXE}\n".encode(), f"has no line for {EXE}"),  # one line, not two
                (f"{good}  {EXE}.old\n".encode(), f"has no line for {EXE}"),
                (f"{good}  {EXE}\r\n".encode(), f"has no line for {EXE}"),
                (b"", "isn't in sha256sum's format"),
                (b"\n", "isn't in sha256sum's format"),
                (f"{good} {EXE}\n".encode(), "isn't in sha256sum's format"),
                (f"{good.upper()}  {EXE}\n".encode(), "isn't in sha256sum's format"),
                (f"{good[:-1]}  {EXE}\n".encode(), "isn't in sha256sum's format"),
                (f"{good}  {EXE}\n\n".encode(), "isn't in sha256sum's format"),
                (f"{good}  {EXE}\nnot a line\n".encode(), "isn't in sha256sum's format"),
                (f"SHA256 ({EXE}) = {good}\n".encode(), "isn't in sha256sum's format"),
                (f"{good}  {EXE}é\n".encode(), "isn't in sha256sum's format")):
            with self.subTest(served=served):
                self.serve(**{BASE + "SHA256SUMS": served})
                message = self.assert_refused(words, updates.download, self.release())
                self.assertIn("Nothing was installed", message)
                self.assertEqual(self.github.urls()[-1], BASE + "SHA256SUMS")  # the file isn't even downloaded
                self.assert_nothing_kept()
        updates.subprocess.Popen.assert_not_called()

    def test_a_release_without_sha256sums_is_refused_before_anything_is_downloaded(self):
        self.serve_answer(names=(EXE, DEB))
        self.assert_refused("has no SHA256SUMS", updates.download, self.release())
        self.assertEqual(self.github.urls(), [])
        self.assert_nothing_kept()

    def test_a_download_that_fails_partway_is_deleted(self):
        class CutOff(Response):
            def read(self, size=-1):
                if self.tell():
                    raise TimeoutError("timed out")
                return super().read(4)
        self.serve(**{BASE + EXE: CutOff(FILES[EXE], BASE + EXE)})
        self.assert_refused("Couldn't reach GitHub (timed out)", updates.download, self.release())
        self.assert_nothing_kept()

    def test_github_errors_during_the_download_are_plain_messages(self):
        for url in BASE + "SHA256SUMS", BASE + EXE:
            with self.subTest(url):
                self.serve(**{url: urllib.error.HTTPError(url, 404, "Not Found", {}, None)})
                self.assert_refused("GitHub answered with error 404", updates.download, self.release())
                self.assert_nothing_kept()
                self.github.answers.update(GitHub().answers)

    def test_a_redirect_away_from_https_is_refused(self):
        for url in BASE + "SHA256SUMS", BASE + EXE:
            with self.subTest(url):
                self.serve(**{url: Response(self.github.answers[url], url.replace("https:", "http:"))})
                self.assert_refused("GitHub's answer wasn't what the app expected", updates.download, self.release())
                self.assert_nothing_kept()
                self.github.answers.update(GitHub().answers)


class HandOverTest(UpdatesTest):
    def test_the_installer_starts_with_list_args_and_no_shell(self):
        updates.subprocess.Popen.side_effect = None
        path = self.temp / "mtg-sim-update-x" / EXE
        updates.start_installer(path)
        updates.subprocess.Popen.assert_called_once_with([str(path)])

    def test_ubuntu_gets_the_apt_command_for_the_downloaded_file(self):
        self.assertEqual(updates.apt_command(PurePosixPath(f"/tmp/mtg-sim-update-ab_c/{DEB}")),
                         f"sudo apt install /tmp/mtg-sim-update-ab_c/{DEB}")
        self.assertEqual(updates.apt_command(PurePosixPath(f"/home/me/my temp/mtg-sim-update-x/{DEB}")),
                         f"sudo apt install '/home/me/my temp/mtg-sim-update-x/{DEB}'")


if __name__ == "__main__":
    unittest.main()
