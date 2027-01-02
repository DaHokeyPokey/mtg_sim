"""Check for updates (#85): ask GitHub for the latest release, download its file for this system and check it against
the release's SHA256SUMS. Only a click on Help > Check for updates does any of this: the app never checks by itself.

Standard library only and no Qt, so tests/test_updates.py runs without PySide6. The requests carry nothing about the
user: no token, no sign-in and never the API key. The checksum catches a broken download, not a release that was
changed on GitHub: the same trust as downloading the file by hand."""
import contextlib
import hashlib
import http.client
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import sealed_sim
from sealed_sim import SimError

LATEST = "https://api.github.com/repos/DaHokeyPokey/mtg_sim/releases/latest"  # never a pre-release, so never a nightly
# For Get nightly builds: the newest releases, pre-releases included. release.yml keeps only the newest 10 nightlies.
RELEASES = "https://api.github.com/repos/DaHokeyPokey/mtg_sim/releases?per_page=30"
# The repo root, or the top of the built app: packaging/mtg_sim.spec puts pyproject.toml there, next to desktop/.
PYPROJECT = Path(__file__).parent.parent / "pyproject.toml"
TIMEOUT = 30  # seconds to connect, and for each read of an answer or a download
TAG = re.compile(r"v([0-9]+(?:\.[0-9]+){2,3})")  # vX.Y.Z, or a nightly's vX.Y.Z.N; the version is the group
SUMS = "SHA256SUMS"
SUM_LINE = re.compile(r"([0-9a-f]{64}) [ *](.+)")  # sha256sum's format: the hash, then a space and " " or "*"
STRANGE = "GitHub's answer wasn't what the app expected, so it can't tell whether there's a newer version."


@dataclass(frozen=True)
class Release:
    """A release newer than the app: its version, its release notes page, and its file for this system (file is the
    name, url where it is) with the url of its SHA256SUMS. file and url are None when it has no file for this system,
    sums when it has no SHA256SUMS."""
    version: str
    notes: str
    file: str | None
    url: str | None
    sums: str | None


def app_version():
    """The app's version from pyproject.toml. Raises SimError when it isn't X.Y.Z, or a nightly build's X.Y.Z.N."""
    with open(PYPROJECT, "rb") as file:
        version = tomllib.load(file)["project"]["version"]
    if not (isinstance(version, str) and TAG.fullmatch(f"v{version}")):
        raise SimError(f"The app's version in {PYPROJECT} is {version!r}, not three or four numbers (X.Y.Z or "
                       "X.Y.Z.N), so the app can't compare it with GitHub's releases.")
    return version


def numbers(version):
    """A version as numbers to compare: X.Y.Z < X.Y.Z.N < the next X.Y.Z, as in dpkg and Inno Setup."""
    return tuple(map(int, version.split(".")))


def newest(releases):
    """The release with the newest version in GitHub's list, pre-releases included, or None. Drafts and releases not
    named like a version are skipped."""
    if not isinstance(releases, list):
        raise TypeError("not a list of releases")
    found = []
    for release in releases:
        tag, draft = release["tag_name"], release["draft"]
        match = TAG.fullmatch(tag) if isinstance(tag, str) else None
        if match and not draft:
            found.append((numbers(match[1]), release))
    return max(found, key=lambda pair: pair[0], default=(None, None))[1]


def asset_name(version):
    """The name of the release's file for this system, or None if it has none."""
    if platform.system() == "Windows":  # the x64 installer runs on Windows on Arm too
        return f"mtg-sim-{version}-setup.exe"
    if platform.system() == "Linux" and platform.machine() == "x86_64":
        return f"mtg-sim_{version}_amd64.deb"
    return None


@contextlib.contextmanager
def github_errors():
    """Network and HTTP errors as a plain message for the user."""
    try:
        yield
    except urllib.error.HTTPError as err:
        err.close()  # it holds the connection
        why = ": not found. The repository may be private or gone." if err.code == 404 else ". Try again later."
        raise SimError(f"GitHub answered with error {err.code}{why}") from None
    except (OSError, http.client.HTTPException) as err:  # no network, DNS, a timeout, a dropped or cut-off answer
        reason, _ = sealed_sim.net_error(err)
        raise SimError(f"Couldn't reach GitHub ({reason}). Check your connection and try again.") from None


def https(url):
    return isinstance(url, str) and url.startswith("https://")


class HttpsRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to an https URL, at every hop, so no answer comes through an http one."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not https(newurl):
            fp.close()
            raise SimError("GitHub sent the app on to an address that isn't https, so the app stopped there.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = urllib.request.build_opener(HttpsRedirects)  # in place of urlopen's, which follows a redirect to http too


def check(nightly=False):
    """Ask GitHub for the latest release, or with nightly (Get nightly builds) for the newest of its recent releases,
    nightly pre-releases included. Returns the app's version and the release, or None for the release when it isn't
    newer than the app. Raises SimError when the check fails."""
    current = app_version()
    try:
        answer = json.loads(b"".join(chunks(RELEASES if nightly else LATEST)))
    except ValueError:  # not JSON, or not UTF-8
        raise SimError(STRANGE) from None
    try:
        if nightly and not (answer := newest(answer)):
            return current, None
        tag = answer["tag_name"]
        match = TAG.fullmatch(tag) if isinstance(tag, str) else None
        if not match:
            raise SimError("GitHub's latest release isn't named like a version (vX.Y.Z or vX.Y.Z.N), so the app can't "
                           "compare it with its own.")
        if numbers(match[1]) <= numbers(current):
            return current, None
        notes, urls = answer["html_url"], {asset["name"]: asset["browser_download_url"] for asset in answer["assets"]}
    except (KeyError, TypeError):  # not the shape GitHub's answers have
        raise SimError(STRANGE) from None
    file = asset_name(tag[1:])
    url, sums = urls.get(file), urls.get(SUMS)
    if not https(notes) or any(link is not None and not https(link) for link in (url, sums)):
        raise SimError(STRANGE)
    return current, Release(tag[1:], notes, file if url else None, url, sums)


def chunks(url):
    """The answer at an https URL, a piece at a time. It comes only through https URLs, whatever the redirects."""
    with github_errors(), OPENER.open(url, timeout=TIMEOUT) as response:
        while chunk := response.read(1 << 20):
            yield chunk


def checksum(sums, name):
    """The SHA-256 that a SHA256SUMS file gives for the file name. Every line must be in sha256sum's format, and
    exactly one must be for name."""
    try:
        lines = sums.decode("ascii").removesuffix("\n").split("\n")
    except UnicodeDecodeError:
        lines = [""]
    matches = [SUM_LINE.fullmatch(line) for line in lines]
    if not all(matches):
        raise SimError(f"The release's {SUMS} isn't in sha256sum's format, so the app can't check the download. "
                       "Nothing was installed.")
    found = [match[1] for match in matches if match[2] == name]
    if len(found) != 1:
        raise SimError(f"The release's {SUMS} has no line for {name}, or more than one, so the app can't check the "
                       "download. Nothing was installed.")
    return found[0]


def download(release):
    """Download the release's file for this system into a new temporary folder and check it against the release's
    SHA256SUMS. Returns its path. A file that doesn't match is deleted, with its folder, and nothing runs."""
    if not release.sums:
        raise SimError(f"The release has no {SUMS}, so the app can't check a download. Nothing was downloaded.")
    # shortcut: SHA256SUMS, like the check's answer, is read whole; GitHub's are a few KB. Cap them if that changes.
    expected = checksum(b"".join(chunks(release.sums)), release.file)
    folder = Path(tempfile.mkdtemp(prefix="mtg-sim-update-"))
    path = folder / release.file  # our own name for it, not one from the answer
    digest = hashlib.sha256()
    try:
        with open(path, "xb") as file:
            for chunk in chunks(release.url):
                digest.update(chunk)
                file.write(chunk)
        if digest.hexdigest() != expected:
            raise SimError(f"The download of {release.file} doesn't match its checksum in the release's {SUMS}, so "
                           "it was deleted. Nothing was installed. Try again later.")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return path


def start_installer(path):
    """Start the downloaded Windows installer, with list args and never a shell, and without the API key: a copy of
    the app's environment less ANTHROPIC_API_KEY, so the app keeps its own."""
    env = os.environ.copy()
    env.pop("ANTHROPIC_API_KEY", None)
    subprocess.Popen([str(path)], env=env)


def apt_command(path):
    """The command that installs the downloaded .deb, for the user to run: the app never asks for admin rights."""
    return f"sudo apt install {shlex.quote(str(path))}"
