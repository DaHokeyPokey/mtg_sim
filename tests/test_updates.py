"""desktop/updates.py (#85): the check for a newer release on GitHub, the download and its checksum, and how the
installer or the .deb is handed over. Offline: a fake network answers for GitHub, under the app's own opener, so its
redirects are handled as they would be. It runs without PySide6."""
import email.message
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
import urllib.request
import urllib.response
from pathlib import Path, PurePosixPath
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import updates  # noqa: E402
from sealed_sim import SimError  # noqa: E402

APP_VERSION = updates.app_version  # the real ones: the tests put fakes in their place
REAL_OPENER = updates.OPENER
REDIRECTED = "GitHub sent the app on to an address that isn't https, so the app stopped there."

LATEST = "https://api.github.com/repos/DaHokeyPokey/mtg_sim/releases/latest"
RELEASES = "https://api.github.com/repos/DaHokeyPokey/mtg_sim/releases?per_page=30"  # for Get nightly builds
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


def nightly_base(version):
    return f"https://github.com/DaHokeyPokey/mtg_sim/releases/download/v{version}/"


def nightly(version):
    """A nightly pre-release as GitHub lists it, with its installer, .deb and SHA256SUMS."""
    names = f"mtg-sim-{version}-setup.exe", f"mtg-sim_{version}_amd64.deb", "SHA256SUMS"
    return {**answer(f"v{version}", names, nightly_base(version),
                     f"https://github.com/DaHokeyPokey/mtg_sim/releases/tag/v{version}"), "prerelease": True}


class GitHub(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """Stands in for the network, in place of urllib's own HTTP and HTTPS handlers. It answers by URL from
    self.answers and keeps every request: bytes or a file is the answer, an int that HTTP error, (code, url) a redirect
    to url, and an exception is raised. It never opens an http URL."""

    def __init__(self, **answers):
        super().__init__()
        self.answers = {LATEST: json.dumps(answer()).encode(), BASE + "SHA256SUMS": sums(),
                        **{BASE + name: data for name, data in FILES.items()}, **answers}
        self.requests = []

    def http_open(self, request):
        raise AssertionError(f"the app opened an http URL: {request.full_url}")

    def https_open(self, request):
        assert request.timeout == updates.TIMEOUT, "every request has the app's timeout"
        self.requests.append(request)
        served, code, headers = self.answers[request.full_url], 200, email.message.Message()
        if isinstance(served, BaseException):
            raise served
        if isinstance(served, int):
            served, code = b"", served
        elif isinstance(served, tuple):
            (code, headers["Location"]), served = served, b""
        response = urllib.response.addinfourl(served if isinstance(served, io.IOBase) else io.BytesIO(served),
                                              headers, request.full_url, code)
        response.msg = "fake"
        return response

    def urls(self):
        return [request.full_url for request in self.requests]


class UpdatesTest(unittest.TestCase):
    def setUp(self):
        self.github = GitHub()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        for patch in (mock.patch.object(updates, "OPENER", urllib.request.build_opener(updates.HttpsRedirects,
                                                                                       self.github)),
                      mock.patch("urllib.request.urlopen", side_effect=AssertionError("the app's opener, not urlopen")),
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

    def assert_nothing_kept(self):
        self.assertEqual(list(self.temp.iterdir()), [])  # the new folder went, with whatever it held

    def assert_nothing_about_the_user(self, request):
        """Only what urllib itself sends: no token, no sign-in, no other header."""
        self.assertEqual(sorted(dict(request.header_items())), ["Host", "User-agent"])
        self.assertTrue(request.get_header("User-agent").startswith("Python-urllib/"))
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertFalse(FAKE_KEY in repr(vars(request)), "the API key is in a request")


class VersionTest(UpdatesTest):
    def test_the_app_knows_its_version_from_pyproject_toml(self):
        with open(ROOT / "pyproject.toml", "rb") as file:
            self.assertEqual(APP_VERSION(), tomllib.load(file)["project"]["version"])

    def test_a_version_that_is_not_three_or_four_numbers_is_refused_and_named(self):
        path = self.temp / "pyproject.toml"
        with mock.patch.object(updates, "PYPROJECT", path), mock.patch.object(updates, "app_version", APP_VERSION):
            for version in "0.10.0", "0.1.0.7":  # a release, and a nightly build: release.yml adds run_number
                path.write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
                self.assertEqual(updates.app_version(), version)
            for toml, found in (('"1.x.3"', "'1.x.3'"), ('"1.2"', "'1.2'"), ('"1.2.3.4.5"', "'1.2.3.4.5'"),
                                ('"1.2.3."', "'1.2.3.'"), ('"1.2.3.x"', "'1.2.3.x'"), ('""', "''"), ("1", "1")):
                with self.subTest(version=toml):
                    path.write_text(f"[project]\nversion = {toml}\n", encoding="utf-8")
                    message = (f"The app's version in {path} is {found}, not three or four numbers (X.Y.Z or "
                               "X.Y.Z.N), so the app can't compare it with GitHub's releases.")
                    for work in updates.app_version, updates.check:  # what Check for updates shows
                        with self.assertRaises(SimError) as refused:
                            work()
                        self.assertEqual(str(refused.exception), message)
            self.assertEqual(self.github.urls(), [], "the check asks GitHub nothing with such a version")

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
                                 ("1.2.3", "v1.2.10", True), ("2.0.0", "v1.99.99", False), ("0.1.0", "v1.0.0", True),
                                 # a nightly is X.Y.Z.N: after X.Y.Z, before the next release
                                 ("0.1.0", "v0.1.0.7", True), ("0.1.0.7", "v0.1.0", False),
                                 ("0.1.0.7", "v0.1.0.7", False), ("0.1.0.7", "v0.1.0.10", True),
                                 ("0.1.0.10", "v0.1.0.9", False), ("0.1.0.7", "v0.1.1", True),
                                 ("0.1.1", "v0.1.0.99", False), ("0.1.1", "v0.1.1.1", True)):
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
        self.assert_nothing_about_the_user(request)

    def test_a_tag_that_is_not_vX_Y_Z_or_vX_Y_Z_N_fails_the_check(self):
        for tag in ("0.2.0", "v0.2", "v0.2.0.1.1", "v0.2.0.", "v0.2.0-beta", "V0.2.0", "v0.2.0 ", "nightly", "",
                    "v٠.2.0", "v0.2.0.٧", 20, None):
            with self.subTest(tag=tag):
                self.serve_answer(tag=tag)
                self.assert_refused("isn't named like a version (vX.Y.Z or vX.Y.Z.N)", updates.check)

    def test_a_nightly_tag_is_a_version_too(self):
        self.serve_answer(tag="v0.1.0.7", names=())
        self.assertEqual(updates.check()[1].version, "0.1.0.7")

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


class NightlyTest(UpdatesTest):
    """With Get nightly builds ticked, the check reads GitHub's list of recent releases and takes the newest version,
    nightly pre-releases included. Unticked, it reads only the latest release, which is never a nightly."""

    def serve_list(self, *releases):
        self.serve(**{RELEASES: json.dumps(releases).encode()})

    def test_up_to_date_with_the_release_a_newer_nightly_is_offered_only_when_ticked(self):
        self.serve_answer(tag="v0.1.0")  # the latest release is the app's own version
        self.serve_list(nightly("0.1.0.7"), answer(tag="v0.1.0"))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": FAKE_KEY, "GITHUB_TOKEN": "ghp_fake"}):
            self.assertEqual(updates.check(False), ("0.1.0", None))
            self.assertEqual(self.github.urls(), [LATEST])
            self.github.requests.clear()
            current, release = updates.check(True)
        self.assertEqual(current, "0.1.0")
        base = nightly_base("0.1.0.7")
        self.assertEqual(release, updates.Release("0.1.0.7", "https://github.com/DaHokeyPokey/mtg_sim/releases/tag/v0.1.0.7",
                                                   "mtg-sim-0.1.0.7-setup.exe", base + "mtg-sim-0.1.0.7-setup.exe",
                                                   base + "SHA256SUMS"))
        self.assertEqual(self.github.urls(), [RELEASES])  # once, and not the latest release as well
        [request] = self.github.requests
        self.assert_nothing_about_the_user(request)

    def test_the_newest_version_wins_whatever_the_order_of_the_list(self):
        for listed, newest in (((nightly("0.1.0.9"), answer(tag="v0.1.1"), nightly("0.1.0.10"), answer(tag="v0.1.0")),
                                "0.1.1"),
                               ((nightly("0.1.0.9"), nightly("0.1.1.12"), answer(tag="v0.1.1"), nightly("0.1.0.10")),
                                "0.1.1.12"),
                               ((nightly("0.1.0.9"), nightly("0.1.0.10"), nightly("0.1.0.8")), "0.1.0.10")):  # 10 after 9
            with self.subTest(newest):
                self.serve_list(*listed)
                self.assertEqual(updates.check(True)[1].version, newest)

    def test_drafts_and_tags_that_are_not_versions_are_skipped(self):
        skipped = {**nightly("0.3.0.1"), "draft": True}, {**answer(tag="nightly"), "prerelease": True}, \
            answer(tag="v0.4"), answer(tag=None), answer(tag="v0.5.0.1.1")
        self.serve_list(*skipped, nightly("0.1.0.7"))
        self.assertEqual(updates.check(True)[1].version, "0.1.0.7")
        for listed in skipped, ():
            with self.subTest(listed=listed):
                self.serve_list(*listed)
                self.assertEqual(updates.check(True), ("0.1.0", None))

    def test_the_app_on_a_nightly_is_offered_the_release_after_it_and_not_an_older_one(self):
        updates.app_version.return_value = "0.1.0.7"
        self.serve_list(nightly("0.1.0.7"), nightly("0.1.0.6"), answer(tag="v0.1.0"))
        self.assertEqual(updates.check(True), ("0.1.0.7", None))
        self.serve_answer(tag="v0.1.0")
        self.assertEqual(updates.check(False), ("0.1.0.7", None))
        self.serve_list(answer(tag="v0.1.1"), nightly("0.1.0.9"))
        self.assertEqual(updates.check(True)[1].version, "0.1.1")
        self.serve_answer(tag="v0.1.1")
        self.assertEqual(updates.check(False)[1].version, "0.1.1")

    def test_a_list_the_app_does_not_expect_fails_the_check(self):
        for served in (b"<html>rate limited</html>", b"{}", json.dumps(answer()).encode(), b'"v0.2.0"', b"[1]",
                       b'[["v0.2.0"]]', json.dumps([{"tag_name": "v0.2.0"}]).encode(),  # no draft
                       json.dumps([nightly("0.2.0.1"), {"draft": False}]).encode(),  # no tag
                       json.dumps([{**nightly("0.2.0.1"), "assets": None}]).encode(),
                       json.dumps([{**nightly("0.2.0.1"), "html_url": "http://github.com/x"}]).encode()):
            with self.subTest(served=served):
                self.serve(**{RELEASES: served})
                self.assert_refused("GitHub's answer wasn't what the app expected", updates.check, True)

    def test_a_nightlys_download_is_checked_against_its_sha256sums_like_a_releases(self):
        files = {"mtg-sim-0.1.0.7-setup.exe": b"MZ a fake nightly installer",
                 "mtg-sim_0.1.0.7_amd64.deb": b"!<arch> a fake nightly .deb"}
        base = nightly_base("0.1.0.7")
        self.serve_list(nightly("0.1.0.7"))
        self.serve(**{base + "SHA256SUMS": sums(files), **{base + name: data for name, data in files.items()}})
        for name, machine, file in ("Windows", "AMD64", "mtg-sim-0.1.0.7-setup.exe"), \
                                   ("Linux", "x86_64", "mtg-sim_0.1.0.7_amd64.deb"):
            with self.subTest(name), self.system(name, machine):
                _, release = updates.check(True)
                self.assertEqual(release.file, file)
                self.assertEqual(updates.download(release).read_bytes(), files[file])
        self.serve(**{base + "mtg-sim-0.1.0.7-setup.exe": b"MZ a broken download"})
        self.assert_refused("doesn't match its checksum", updates.download, updates.check(True)[1])
        self.assertEqual(updates.apt_command(PurePosixPath("/tmp/x/mtg-sim_0.1.0.7_amd64.deb")),
                         "sudo apt install /tmp/x/mtg-sim_0.1.0.7_amd64.deb")


class DownloadTest(UpdatesTest):
    def release(self, **changes):
        _, release = updates.check()
        self.github.requests.clear()
        return updates.Release(**{**vars(release), **changes})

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
                    self.assert_nothing_about_the_user(request)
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
        class CutOff(io.BytesIO):
            def read(self, size=-1):
                if self.tell():
                    raise TimeoutError("timed out")
                return super().read(4)
        self.serve(**{BASE + EXE: CutOff(FILES[EXE])})
        self.assert_refused("Couldn't reach GitHub (timed out)", updates.download, self.release())
        self.assert_nothing_kept()

    def test_github_errors_during_the_download_are_plain_messages(self):
        for url in BASE + "SHA256SUMS", BASE + EXE:
            with self.subTest(url):
                self.serve(**{url: urllib.error.HTTPError(url, 404, "Not Found", {}, None)})
                self.assert_refused("GitHub answered with error 404", updates.download, self.release())
                self.assert_nothing_kept()
                self.github.answers.update(GitHub().answers)



class RedirectTest(UpdatesTest):
    def test_the_apps_opener_checks_every_redirect_and_adds_no_header(self):
        redirects = [type(handler) for handler in REAL_OPENER.handlers
                     if isinstance(handler, urllib.request.HTTPRedirectHandler)]
        self.assertEqual(redirects, [updates.HttpsRedirects])
        self.assertEqual([name for name, _ in REAL_OPENER.addheaders], ["User-agent"])

    def test_redirects_to_https_are_followed(self):
        moved, cdn = "https://api.github.com/repositories/1/releases/latest", "https://release-assets.example/setup"
        self.serve(**{LATEST: (301, moved), moved: json.dumps(answer()).encode(), BASE + EXE: (302, cdn),
                      cdn: FILES[EXE]})
        _, release = updates.check()
        self.assertEqual(updates.download(release).read_bytes(), FILES[EXE])
        self.assertEqual(self.github.urls(), [LATEST, moved, BASE + "SHA256SUMS", BASE + EXE, cdn])
        for request in self.github.requests:
            self.assert_nothing_about_the_user(request)

    def test_a_redirect_to_http_is_refused_at_every_hop(self):
        hop, back = "http://release-assets.example/hop", "https://release-assets.example/back"
        _, release = updates.check()
        for url in LATEST, BASE + "SHA256SUMS", BASE + EXE:
            work = updates.check if url == LATEST else lambda: updates.download(release)
            for name, chain in (("https, http", {url: (302, hop)}),
                                ("https, http, https", {url: (302, hop), hop: (302, back), back: FILES[EXE]}),
                                ("https, https, http", {url: (302, back), back: (307, hop)})):
                with self.subTest(url, chain=name):
                    self.github.answers.update(GitHub().answers, **chain)
                    self.github.requests.clear()
                    self.assert_refused(REDIRECTED, work)  # GitHub.http_open fails the test if hop is opened
                    self.assertNotIn(hop, self.github.urls())
                    self.assert_nothing_kept()
        updates.subprocess.Popen.assert_not_called()


class HandOverTest(UpdatesTest):
    def test_the_installer_starts_with_list_args_no_shell_and_without_the_api_key(self):
        updates.subprocess.Popen.side_effect = None
        path = self.temp / "mtg-sim-update-x" / EXE
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": FAKE_KEY, "MTG_SIM_TEST_HARMLESS": "kept"}):
            updates.start_installer(path)
            # No values in the messages: the environment can hold other secrets.
            self.assertTrue(os.environ.get("ANTHROPIC_API_KEY") == FAKE_KEY, "the app's own key changed")
            self.assertEqual(os.environ.get("MTG_SIM_TEST_HARMLESS"), "kept")
            [call] = updates.subprocess.Popen.call_args_list
            self.assertEqual(call.args, ([str(path)],))
            self.assertEqual(sorted(call.kwargs), ["env"])  # no shell
            env = call.kwargs["env"]
            self.assertFalse("ANTHROPIC_API_KEY" in env, "the installer gets the API key")
            self.assertEqual(env.get("MTG_SIM_TEST_HARMLESS"), "kept")
            rest = {name: value for name, value in os.environ.items() if name != "ANTHROPIC_API_KEY"}
            self.assertTrue(env == rest, "the installer doesn't get the rest of the environment as it is")

    def test_ubuntu_gets_the_apt_command_for_the_downloaded_file(self):
        self.assertEqual(updates.apt_command(PurePosixPath(f"/tmp/mtg-sim-update-ab_c/{DEB}")),
                         f"sudo apt install /tmp/mtg-sim-update-ab_c/{DEB}")
        self.assertEqual(updates.apt_command(PurePosixPath(f"/home/me/my temp/mtg-sim-update-x/{DEB}")),
                         f"sudo apt install '/home/me/my temp/mtg-sim-update-x/{DEB}'")


if __name__ == "__main__":
    unittest.main()
