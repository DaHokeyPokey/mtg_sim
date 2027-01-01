"""The Claude API key from File > Settings. Without PySide6, so plain Python can test it, and chats.py with it.

On Windows, Credential Manager saves it: a generic credential of this user, kept on this PC. Elsewhere, and whenever the
store fails, the app keeps it in memory until it closes. It never goes into the app's settings, a file, a log or
os.environ: only the app's calls to Claude get it, so Forge and the update installer can't inherit it.
"""
import ctypes
import os
import sys

from sealed_sim import SimError

entered = ""  # the key from Settings that the app uses: saved, or for this session only. "" if there is none
saved = ""  # what the store has, as far as the app knows: the next start uses it. The chat takes it out of its text too
note = ""  # what Settings says when the store failed, "" if it didn't


class NoStore:
    """A system without a store that the app can use."""

    def read(self):
        return ""

    def write(self, key):
        raise OSError("this system has no key store that the app can use")

    def delete(self):
        pass


if sys.platform == "win32":
    from ctypes import wintypes

    GENERIC, LOCAL_MACHINE, NOT_FOUND = 1, 2, 1168  # CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE, ERROR_NOT_FOUND
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    class Credential(ctypes.Structure):
        """Windows' CREDENTIALW."""
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                    ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
                    ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

    class CredentialManager:
        """The key as a generic credential of this user, kept on this PC: it isn't roamed to the user's other PCs."""
        TARGET = "Sealed deck sim: Claude API key"  # its name in Credential Manager

        def read(self):
            found = ctypes.POINTER(Credential)()
            if not advapi32.CredReadW(self.TARGET, GENERIC, 0, ctypes.byref(found)):
                return "" if ctypes.get_last_error() == NOT_FOUND else self.fail()
            try:
                # Not a key if it isn't UTF-8: the engine's check then refuses it with a plain message.
                return ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize).decode(
                    errors="replace")
            finally:
                advapi32.CredFree(found)

        def write(self, key):
            blob = key.encode()
            credential = Credential(Type=GENERIC, TargetName=self.TARGET, Persist=LOCAL_MACHINE,
                                    CredentialBlobSize=len(blob), CredentialBlob=ctypes.create_string_buffer(blob))
            if not advapi32.CredWriteW(ctypes.byref(credential), 0):
                self.fail()

        def delete(self):
            if not advapi32.CredDeleteW(self.TARGET, GENERIC, 0) and ctypes.get_last_error() != NOT_FOUND:
                self.fail()

        def fail(self):
            code = ctypes.get_last_error()  # Windows' text for it never has the key
            raise OSError(f"Credential Manager gave error {code} ({ctypes.FormatError(code).strip().rstrip('.')})")

    store = CredentialManager()
else:
    store = NoStore()


def key():
    """The key for the app's calls to Claude: ANTHROPIC_API_KEY if it's set, else the one from Settings, else ""."""
    return os.environ.get("ANTHROPIC_API_KEY") or entered


def status():
    """What Settings says about the key. Never the key itself."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "ANTHROPIC_API_KEY is set, so the app uses that key, not one saved here."
    return note or ("A key is saved." if entered else "No key is saved.")


def load():
    """Read the saved key, when the app starts. Also with ANTHROPIC_API_KEY set: that key is the one used, but the chat
    must still take the saved one out of its text. So with ANTHROPIC_API_KEY set, a store's read must never ask for a
    password: it may skip a locked store then. Credential Manager never asks. If the store can't be read, status()
    says why."""
    global entered, saved, note
    try:
        entered = saved = store.read()
    except OSError as error:
        note = f"The saved key couldn't be read: {error}."


def save(new):
    """Use a typed or pasted key from now on, and save it. SimError if it can't be a key: then nothing changes. SimError
    too if the store can't save it: then the app uses it until it closes."""
    global entered, saved, note
    new = new.strip()
    if not new:
        raise SimError("Paste the key first.")
    if not (new.isascii() and new.isprintable()):  # the engine's check in call_claude
        raise SimError("The key contains a line break or another character that can't be in a key. "
                       "Copy the key again and paste it without extra characters.")
    entered, note = new, ""
    try:
        store.write(new)
    except OSError as error:
        note = "A key is in use until you close the app. It isn't saved."
        used = "The app uses it only until you close it."
        if os.environ.get("ANTHROPIC_API_KEY"):
            used = "ANTHROPIC_API_KEY is set, so the app uses that key, not this one."
        raise SimError(f"The key couldn't be saved: {error}. {used}")
    saved = new


def remove():
    """Delete the saved key, and stop using the one from Settings. SimError if the store can't: then nothing changes."""
    global entered, saved, note
    try:
        store.delete()
    except OSError as error:
        raise SimError(f"The key couldn't be removed: {error}.")
    entered, saved, note = "", "", ""
