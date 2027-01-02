"""The Claude API key from File > Settings. Without PySide6, so plain Python can test it, and chats.py with it.

On Windows, Credential Manager saves it: a generic credential of this user, kept on this PC. On Linux, the user's
keyring does, through the Secret Service (on Ubuntu, GNOME Keyring), which needs PySide6's QtDBus. Elsewhere, and
whenever the store fails, the app keeps it in memory until it closes. It never goes into the app's settings, a file, a
log or os.environ: only the app's calls to Claude get it, so Forge and the update installer can't inherit it.
"""
import contextlib
import ctypes
import os
import sys

from sealed_sim import SimError

entered = ""  # the key from Settings that the app uses: saved, or for this session only. "" if there is none
saved = ""  # what the store has, as far as the app knows: the next start uses it. The chat takes it out of its text too
note = ""  # what Settings says when the store failed, "" if it didn't

LABEL = "Sealed deck sim: Claude API key"  # the key's name in Credential Manager and in the keyring
UNREACHABLE = "the keyring can't be reached"  # each Secret Service failure. D-Bus's own text stays out of it


class NoStore:
    """A system without a store that the app can use."""

    def read(self):
        return ""

    def write(self, key):
        raise OSError("this system has no key store that the app can use")

    def delete(self):
        pass


def fits(value, shape):
    """Whether value has shape: a type, [type] for a list of that, or a tuple of shapes, one for each item."""
    if isinstance(shape, list):
        return isinstance(value, list) and all(fits(item, shape[0]) for item in value)
    if isinstance(shape, tuple):
        return isinstance(value, tuple) and len(value) == len(shape) and all(map(fits, value, shape))
    return isinstance(value, shape)


class SecretService:
    """The key as an item of the user's default keyring, through the Secret Service, which encrypts it at rest. It
    comes in a plain session: only over the user's own session bus. bus makes the calls, SessionBus or a fake in the
    tests, and raises OSError(UNREACHABLE) for any failure. An operation asks at most once, to unlock the keyring."""
    SERVICE = "/org/freedesktop/secrets"
    DEFAULT = "/org/freedesktop/secrets/aliases/default"  # the default keyring
    ATTRIBUTES = {"application": "mtg_sim", "account": "claude-api-key"}  # how the app finds its item
    # Each reply's values, as SessionBus gives them: a type, [type] for a list of them, or a tuple of those. An object
    # path is a str, and object anything the app doesn't use.
    REPLIES = {"SearchItems": ([str],), "Unlock": ([str], str), "OpenSession": (object, str),
               "GetSecret": ((object, object, bytes, object),), "CreateItem": (str, str), "Delete": (str,), "Close": ()}

    def __init__(self, bus):
        self.bus = bus

    def call(self, path, interface, method, *args):
        """bus's reply, checked against REPLIES. OSError(UNREACHABLE) if it isn't what the Secret Service sends."""
        values = self.bus.call(path, interface, method, *args)
        if not fits(tuple(values), self.REPLIES[method]):
            raise OSError(UNREACHABLE)  # the reply stays out of it: it could be the secret
        return values

    def read(self):
        self.asked = False
        items = self.find()
        if not items:
            return ""
        if not self.unlock(items, ask=not os.environ.get("ANTHROPIC_API_KEY")):
            return ""  # locked, and load() must never ask for a password with ANTHROPIC_API_KEY set
        session = self.open()
        try:
            secret = self.call(items[0], "org.freedesktop.Secret.Item", "GetSecret", session)[0]
        finally:
            self.close(session)
        return secret[2].decode(errors="replace")  # as with Credential Manager, the engine's check refuses a non-key

    def write(self, key):
        self.asked = False
        self.unlock([self.DEFAULT])
        session = self.open()
        try:
            properties = {"org.freedesktop.Secret.Item.Label": LABEL,
                          "org.freedesktop.Secret.Item.Attributes": self.ATTRIBUTES}
            secret = (session, b"", key.encode(), "text/plain")
            _, prompt = self.call(self.DEFAULT, "org.freedesktop.Secret.Collection", "CreateItem", properties,
                                      secret, True)  # True: it replaces the app's item
            self.settle(prompt)
        finally:
            self.close(session)

    def delete(self):
        self.asked = False
        items = self.find()
        if items:
            self.unlock(items)
        for item in items:
            self.settle(self.call(item, "org.freedesktop.Secret.Item", "Delete")[0])

    def find(self):
        """The app's items in the default keyring: one, or none."""
        return self.call(self.DEFAULT, "org.freedesktop.Secret.Collection", "SearchItems", self.ATTRIBUTES)[0]

    def unlock(self, paths, ask=True):
        """Unlock paths, asking if they're locked. False if they're locked and ask is False: then nothing is asked."""
        prompt = self.call(self.SERVICE, "org.freedesktop.Secret.Service", "Unlock", paths)[1]
        if prompt != "/" and not ask:
            return False
        self.settle(prompt)
        return True

    def settle(self, prompt):
        """Show prompt, unless it's "/": none. A dismissed one fails, and so does a second one in an operation."""
        if prompt == "/":
            return
        if self.asked:
            raise OSError(UNREACHABLE)
        self.asked = True
        if not self.bus.prompt(prompt):
            raise OSError(UNREACHABLE)

    def open(self):
        return self.call(self.SERVICE, "org.freedesktop.Secret.Service", "OpenSession", "plain", "")[1]

    def close(self, session):
        with contextlib.suppress(OSError):  # the keyring drops it with the app's connection anyway
            self.call(session, "org.freedesktop.Secret.Session", "Close")


QtDBus = None
if sys.platform.startswith("linux"):
    try:
        from PySide6 import QtCore, QtDBus  # at module level, so PyInstaller bundles QtDBus
    except ModuleNotFoundError as error:
        if error.name != "PySide6":  # a broken install must fail
            raise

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
        TARGET = LABEL  # its name in Credential Manager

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
elif QtDBus:
    def append(argument, value):
        """Write value into argument as its own D-Bus type: a str as s, a QDBusObjectPath as o, a QByteArray as ay.
        Not with <<: PySide6 writes a str there as a list of strings, and a QByteArray as a list of Python objects."""
        argument.appendVariant(value)

    def dbus(kind, value):
        """value as the D-Bus type kind, for SessionBus.TYPES. A str (s) and a bool (b) go as they are."""
        argument = QtDBus.QDBusArgument()
        if kind == "o":
            return QtDBus.QDBusObjectPath(value)
        if kind == "v":
            return QtDBus.QDBusVariant(value)
        if kind == "a{sv}":  # Qt sends a dict as a{sv}. A dict in it, the attributes, is a{ss}
            return {name: dbus("a{ss}", item) if isinstance(item, dict) else item for name, item in value.items()}
        if kind == "ao":
            paths = [QtDBus.QDBusObjectPath(path) for path in value]  # making one registers the type for beginArray
            argument.beginArray(QtCore.QMetaType.fromName(b"QDBusObjectPath"))
            for path in paths:
                append(argument, path)
            argument.endArray()
        elif kind == "a{ss}":
            argument.beginMap(QtCore.QMetaType.Type.QString, QtCore.QMetaType.Type.QString)
            for name, text in value.items():
                argument.beginMapEntry()
                append(argument, name)
                append(argument, text)
                argument.endMapEntry()
            argument.endMap()
        elif kind == "(oayays)":
            session, parameters, secret, content_type = value
            argument.beginStructure()
            for item in (QtDBus.QDBusObjectPath(session), QtCore.QByteArray(parameters), QtCore.QByteArray(secret),
                         content_type):  # QByteArray, since Qt can't send Python's bytes
                append(argument, item)
            argument.endStructure()
        else:
            return value
        return argument

    def python(value):
        """A reply's value as plain Python: an object path as a str, an array as a list, a structure as a tuple."""
        if isinstance(value, QtDBus.QDBusObjectPath):
            return value.path()
        if isinstance(value, QtDBus.QDBusVariant):
            return python(value.variant())
        if isinstance(value, QtCore.QByteArray):
            return value.data()
        if isinstance(value, list):
            return [python(item) for item in value]
        if not isinstance(value, QtDBus.QDBusArgument):
            return value
        items = []
        if value.currentType() == QtDBus.QDBusArgument.ElementType.ArrayType:
            value.beginArray()
            while not value.atEnd():
                items.append(python(value.asVariant()))
            value.endArray()
            return items
        value.beginStructure()
        while not value.atEnd():
            items.append(python(value.asVariant()))
        value.endStructure()
        return tuple(items)

    class Waiter(QtCore.QObject):
        """Waits for a prompt's Completed signal. The window keeps painting, and the user's clicks and keys wait."""

        def __init__(self):
            super().__init__()
            self.loop, self.dismissed = QtCore.QEventLoop(self), None  # dismissed is None until it's completed

        def wait(self, ms):
            timer = QtCore.QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self.loop.quit)
            timer.start(ms)
            if self.dismissed is None:
                self.loop.exec(QtCore.QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

        @QtCore.Slot(QtDBus.QDBusMessage)
        def completed(self, message):
            self.dismissed = bool(message.arguments()[0])
            self.loop.quit()

    class SessionBus:
        """SecretService's calls, over the user's session bus. Each waits 5 s at most, and a prompt 60 s."""
        TYPES = {"OpenSession": ("s", "v"), "Unlock": ("ao",), "SearchItems": ("a{ss}",), "GetSecret": ("o",),
                 "CreateItem": ("a{sv}", "(oayays)", "b"), "Prompt": ("s",)}  # the others take nothing
        CALL_WAIT, PROMPT_WAIT = 5_000, 60_000  # ms

        def __init__(self, connection=lambda: QtDBus.QDBusConnection.sessionBus()):
            self.connection = connection  # at each call, so loading the app never opens the bus

        def call(self, path, interface, method, *args):
            """The reply's values, as plain Python."""
            connection = self.connection()
            message = QtDBus.QDBusMessage.createMethodCall("org.freedesktop.secrets", path, interface, method)
            message.setArguments([dbus(kind, arg) for kind, arg in zip(self.TYPES.get(method, ()), args, strict=True)])
            reply = connection.call(message, QtDBus.QDBus.CallMode.Block, self.CALL_WAIT)
            if reply.type() != QtDBus.QDBusMessage.MessageType.ReplyMessage:
                raise OSError(UNREACHABLE)  # also with no keyring or no session bus
            return [python(value) for value in reply.arguments()]

        def prompt(self, path):
            """Show the prompt at path and wait for it: True if the user went through with it. After 60 s without an
            answer it's dismissed."""
            waiter, connection = Waiter(), self.connection()
            completed = ("org.freedesktop.secrets", path, "org.freedesktop.Secret.Prompt", "Completed", waiter,
                         QtCore.SLOT("completed(QDBusMessage)"))
            if not connection.connect(*completed):  # before it shows, so its answer can't be missed
                return False
            try:
                self.call(path, "org.freedesktop.Secret.Prompt", "Prompt", "")  # "": no parent window
                waiter.wait(self.PROMPT_WAIT)
            finally:
                connection.disconnect(*completed)
            if waiter.dismissed is None:
                self.call(path, "org.freedesktop.Secret.Prompt", "Dismiss")
            return waiter.dismissed is False

    store = SecretService(SessionBus())
else:
    store = NoStore()  # also plain Python on Linux, as the engine tests run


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
