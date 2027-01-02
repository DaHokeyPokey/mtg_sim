"""The keyring on Linux: the app's QtDBus calls to the Secret Service. They skip without PySide6.

They run on Windows too, with keystore loaded as Linux loads it, except the two classes that need libdbus: those run
only on Linux, where they must never skip. No test opens the real session bus or keyring: each one gives the app a fake
connection, or a private one to a QDBusServer in this process, and QDBusConnection.sessionBus refuses.
"""
import importlib.util
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # before any Qt import: no test may open a real window

try:
    from PySide6 import QtCore, QtDBus
    from PySide6.QtWidgets import QApplication
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":  # a broken install must fail, not skip
        raise
    raise unittest.SkipTest("PySide6 isn't installed")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sealed_sim import SimError  # noqa: E402

FAKE_KEY = "sk-ant-fake-key-for-tests"
SERVICE, PROMPT = "org.freedesktop.Secret.Service", "org.freedesktop.Secret.Prompt"
PROMPT_PATH = "/org/freedesktop/secrets/prompt/u1"
UNREACHABLE = "the keyring can't be reached"
# Off Linux, Qt's D-Bus arguments stay empty. On Linux these tests must run, and fail rather than skip.
LIBDBUS = "Qt can build and read D-Bus arguments only with libdbus, which it has on Linux"


def load_as_on_linux():
    """A copy of keystore as Linux loads it. This system's keystore stays as it is."""
    spec = importlib.util.spec_from_file_location("keystore_on_linux", ROOT / "desktop" / "keystore.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "platform", "linux"):
        spec.loader.exec_module(module)
    return module


def setUpModule():
    global app, linux  # Qt needs the one QApplication to stay alive
    app = QApplication.instance() or QApplication([])
    refuse = mock.patch.object(QtDBus.QDBusConnection, "sessionBus",
                               side_effect=AssertionError("tests must fake the session bus"))
    refuse.start()
    unittest.addModuleCleanup(refuse.stop)
    linux = load_as_on_linux()  # loading it never opens the bus: sessionBus refuses


def reply(message, *values):
    """The reply to message, with values. createReply([...]) would send the list as one value."""
    answer = message.createReply()
    answer.setArguments(list(values))
    return answer


class FakeBus:
    """A QDBusConnection to a fake session bus. answer(message) is each call's reply. After a prompt's Prompt call,
    Completed comes with dismissed, or never if that's None."""

    def __init__(self):
        self.answer = reply
        self.calls, self.matches, self.dismissed, self.connects = [], [], False, True

    def call(self, message, mode, timeout):
        self.calls.append((message.service(), message.path(), message.interface(), message.member(),
                           message.arguments(), mode, timeout))
        if message.member() == "Prompt":
            self.assertEqual([match[1:4] for match in self.matches], [(message.path(), PROMPT, "Completed")])
            if self.dismissed is not None:
                QtCore.QTimer.singleShot(10, lambda: self.complete(message.path()))
        return self.answer(message)

    def connect(self, *match):
        if self.connects:
            self.matches.append(match)
        return self.connects

    def disconnect(self, *match):
        self.matches.remove(match)
        return True

    def complete(self, path):
        for service, matched, interface, name, receiver, slot in self.matches:
            self.assertEqual((service, slot), ("org.freedesktop.secrets", "1completed(QDBusMessage)"))
            self.assertNotEqual(receiver.metaObject().indexOfMethod(slot[1:]), -1)  # QtDBus finds the slot by it
            signal = QtDBus.QDBusMessage.createSignal(matched, interface, name)
            signal.setArguments([self.dismissed, QtDBus.QDBusVariant("")])
            receiver.completed(signal)


class SessionBusTest(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus()
        self.bus.assertEqual, self.bus.assertNotEqual = self.assertEqual, self.assertNotEqual
        self.session_bus = linux.SessionBus(lambda: self.bus)

    def members(self):
        return [call[3] for call in self.bus.calls]

    def test_each_call_goes_to_the_secret_service_and_waits_5_s_at_most(self):
        self.bus.answer = lambda message: reply(
            message, QtDBus.QDBusVariant(""), QtDBus.QDBusObjectPath("/org/freedesktop/secrets/session/s1"))
        self.assertEqual(self.session_bus.call("/org/freedesktop/secrets", SERVICE, "OpenSession", "plain", ""),
                         ["", "/org/freedesktop/secrets/session/s1"])
        [(service, path, interface, method, (algorithm, value), mode, timeout)] = self.bus.calls
        self.assertEqual((service, path, interface, method, algorithm, value.variant(), mode, timeout),
                         ("org.freedesktop.secrets", "/org/freedesktop/secrets", SERVICE, "OpenSession", "plain", "",
                          QtDBus.QDBus.CallMode.Block, 5000))
        self.bus.answer = lambda message: reply(message, [QtDBus.QDBusObjectPath("/a")], QtDBus.QDBusObjectPath("/"))
        self.assertEqual(self.session_bus.call("/org/freedesktop/secrets", SERVICE, "Unlock", ["/a"]), [["/a"], "/"])
        self.bus.answer = lambda message: reply(message, QtCore.QByteArray(b"sk-ant-x"))
        self.assertEqual(self.session_bus.call("/i", "org.freedesktop.Secret.Item", "GetSecret", "/s"),
                         [b"sk-ant-x"])
        [session] = self.bus.calls[-1][4]
        self.assertEqual(session.path(), "/s")  # an object path, not a string

    def test_an_error_or_no_session_bus_is_a_keyring_that_cant_be_reached(self):
        for name in ("org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NoReply",
                     "org.freedesktop.Secret.Error.IsLocked"):
            with self.subTest(name=name):
                self.bus.answer = lambda message: message.createErrorReply(name, f"not passed on: {FAKE_KEY}")
                with self.assertRaises(OSError) as raised:
                    self.session_bus.call("/org/freedesktop/secrets", SERVICE, "Unlock", ["/a"])
                self.assertEqual(str(raised.exception), UNREACHABLE)
        # A named connection that doesn't exist: Qt's own "not connected", and no bus is opened.
        no_bus = linux.SessionBus(lambda: QtDBus.QDBusConnection("mtg-sim-tests-no-such-bus"))
        with self.assertRaises(OSError) as raised:
            no_bus.call("/org/freedesktop/secrets", SERVICE, "Unlock", ["/a"])
        self.assertEqual(str(raised.exception), UNREACHABLE)

    def test_a_prompt_is_shown_once_and_its_answer_waited_for(self):
        for dismissed in False, True:
            with self.subTest(dismissed=dismissed):
                self.bus.dismissed, self.bus.calls = dismissed, []
                self.assertEqual(self.session_bus.prompt(PROMPT_PATH), not dismissed)
                [(_, path, interface, method, arguments, _, _)] = self.bus.calls
                self.assertEqual((path, interface, method, arguments), (PROMPT_PATH, PROMPT, "Prompt", [""]))
                self.assertEqual(self.bus.matches, [])  # no longer connected

    def test_a_prompt_with_no_answer_is_dismissed_after_60_s(self):
        self.assertEqual(linux.SessionBus.PROMPT_WAIT, 60_000)
        self.bus.dismissed = None  # never answered
        with mock.patch.object(linux.SessionBus, "PROMPT_WAIT", 50):
            self.assertFalse(self.session_bus.prompt(PROMPT_PATH))
        self.assertEqual(self.members(), ["Prompt", "Dismiss"])
        self.assertEqual(self.bus.matches, [])

    def test_a_prompt_whose_answer_cant_be_heard_is_never_shown(self):
        self.bus.connects = False
        self.assertFalse(self.session_bus.prompt(PROMPT_PATH))
        self.assertEqual(self.members(), [])

    def test_ubuntu_keeps_it_in_the_keyring(self):
        self.assertIsInstance(linux.store, linux.SecretService)
        self.assertIsInstance(linux.store.bus, linux.SessionBus)

    def test_no_keyring_or_a_dismissed_prompt_leaves_a_plain_message_and_a_key_for_this_session_only(self):
        for p in (mock.patch.object(linux, "store", linux.SecretService(self.session_bus)),
                  mock.patch.object(linux, "entered", ""), mock.patch.object(linux, "saved", ""),
                  mock.patch.object(linux, "note", ""), mock.patch.dict(os.environ)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("ANTHROPIC_API_KEY", None)
        no_keyring = lambda message: message.createErrorReply(  # noqa: E731
            "org.freedesktop.DBus.Error.ServiceUnknown", "The name is not activatable")
        locked = lambda message: reply(  # noqa: E731
            message, *([[], QtDBus.QDBusObjectPath(PROMPT_PATH)] if message.member() == "Unlock" else []))
        self.bus.dismissed = True
        for answer in no_keyring, locked:
            with self.subTest(answer=answer):
                self.bus.answer, self.bus.calls = answer, []
                with self.assertRaises(SimError) as raised:
                    linux.save(FAKE_KEY)
                self.assertEqual(str(raised.exception), "The key couldn't be saved: the keyring can't be reached. "
                                                        "The app uses it only until you close it.")
                self.assertEqual((linux.key(), linux.status()),
                                 (FAKE_KEY, "A key is in use until you close the app. It isn't saved."))
        self.assertEqual(self.members(), ["Unlock", "Prompt"])  # asked once, and nothing after it's dismissed


@unittest.skipUnless(sys.platform.startswith("linux"), LIBDBUS)
class ArgumentTypesTest(unittest.TestCase):
    """The D-Bus type of each argument, as the Secret Service's methods take them."""

    def test_a_value_the_app_writes_into_an_argument_has_its_own_d_bus_type(self):
        # Each value as the app's dbus() writes it, with append(), one at a time and outside any container. It runs
        # first (by name), so that if a write goes wrong this says which one, before a wrong type inside a{ss} can
        # stop the process: libdbus aborts on that.
        for value, kind in ("text/plain", "s"), (QtDBus.QDBusObjectPath("/s"), "o"), (QtCore.QByteArray(b"k"), "ay"):
            with self.subTest(kind=kind):
                argument = QtDBus.QDBusArgument()
                linux.append(argument, value)
                self.assertEqual(argument.currentSignature(), kind)

    def test_each_argument_has_the_type_the_secret_service_takes(self):
        bus = FakeBus()
        session_bus = linux.SessionBus(lambda: bus)
        properties = {"org.freedesktop.Secret.Item.Label": "Sealed deck sim: Claude API key",
                      "org.freedesktop.Secret.Item.Attributes": {"application": "mtg_sim"}}
        for call, types in (
                (("/s", SERVICE, "OpenSession", "plain", ""), ["s", "v"]),
                (("/s", SERVICE, "Unlock", ["/a", "/b"]), ["ao"]),
                (("/c", "org.freedesktop.Secret.Collection", "SearchItems", {"application": "mtg_sim"}), ["a{ss}"]),
                (("/i", "org.freedesktop.Secret.Item", "GetSecret", "/s"), ["o"]),
                (("/c", "org.freedesktop.Secret.Collection", "CreateItem", properties,
                  ("/s", b"", FAKE_KEY.encode(), "text/plain"), True), ["a{sv}", "(oayays)", "b"])):
            with self.subTest(method=call[2]):
                session_bus.call(*call)
                arguments = bus.calls[-1][4]
                self.assertEqual([signature(argument) for argument in arguments], types)
        [created, _, _] = bus.calls[-1][4]
        self.assertEqual(signature(created["org.freedesktop.Secret.Item.Attributes"]), "a{ss}")


class Receiver(QtCore.QObject):
    """Keeps each D-Bus message that comes to its slot."""

    def __init__(self):
        super().__init__()
        self.messages = []

    @QtCore.Slot(QtDBus.QDBusMessage)
    def got(self, message):
        self.messages.append(message)


def wait_until(done, what):
    """Let Qt work until done() is true: 5 s at most."""
    deadline = time.monotonic() + 5
    while not done():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after 5 s waiting for {what}")
        QtCore.QCoreApplication.processEvents()
        time.sleep(0.01)


@unittest.skipUnless(sys.platform.startswith("linux"), LIBDBUS)
class IncomingValuesTest(unittest.TestCase):
    """The Secret Service's replies as Qt hands them back: values that came over D-Bus. They come over a private
    connection in this process, to a QDBusServer on a socket of its own: no bus daemon and no keyring. They come as a
    signal's values, which Qt reads from the message just as it reads a reply's."""
    PATH, INTERFACE = "/mtg_sim/tests", "org.mtg_sim.Tests"

    def setUp(self):
        self.server, self.ends, self.receiver = QtDBus.QDBusServer(), [], Receiver()
        self.assertTrue(self.server.isConnected(),
                        f"the QDBusServer isn't listening: {self.server.lastError().message()}")
        self.server.newConnection.connect(self.ends.append)  # the server's end of each connection to it
        client = QtDBus.QDBusConnection.connectToPeer(self.server.address(), "mtg-sim-tests-peer")
        self.addCleanup(QtDBus.QDBusConnection.disconnectFromPeer, "mtg-sim-tests-peer")
        self.assertTrue(client.isConnected(), f"no connection to the QDBusServer: {client.lastError().message()}")
        wait_until(lambda: self.ends, "the server's end of the connection")
        self.addCleanup(lambda: [QtDBus.QDBusConnection.disconnectFromPeer(end.name()) for end in self.ends])
        self.assertTrue(client.connect("", self.PATH, self.INTERFACE, "Values", self.receiver,
                                       QtCore.SLOT("got(QDBusMessage)")), "the signal's slot wasn't connected")

    def carried(self, *values):
        """values, sent over D-Bus and read back by Qt."""
        signal = QtDBus.QDBusMessage.createSignal(self.PATH, self.INTERFACE, "Values")
        signal.setArguments(list(values))
        self.assertTrue(self.ends[0].send(signal), f"the signal wasn't sent: {self.ends[0].lastError().message()}")
        wait_until(lambda: self.receiver.messages, "the signal to come back")
        return self.receiver.messages.pop().arguments()

    def test_a_read_takes_apart_the_replies_qt_hands_back(self):
        item, session = "/org/freedesktop/secrets/collection/login/1", "/org/freedesktop/secrets/session/s1"
        secret = (session, b"", FAKE_KEY.encode(), "text/plain")
        # python() reads these: an array of paths and a structure, as QDBusArguments to read, not Python values
        [paths], [structure] = self.carried(linux.dbus("ao", [item])), self.carried(linux.dbus("(oayays)", secret))
        kinds = QtDBus.QDBusArgument.ElementType
        self.assertEqual((type(paths), paths.currentType(), type(structure), structure.currentType()),
                         (QtDBus.QDBusArgument, kinds.ArrayType, QtDBus.QDBusArgument, kinds.StructureType))
        # Each as python() takes it apart, so a failure here names the value. Later, SecretService would only say
        # that the keyring can't be reached.
        self.assertEqual((linux.python(paths), linux.python(structure)), ([item], secret))
        opened = self.carried(QtDBus.QDBusVariant(""), QtDBus.QDBusObjectPath(session))
        self.assertEqual([linux.python(value) for value in opened], ["", session])
        replies = {"SearchItems": lambda: [linux.dbus("ao", [item])],
                   "Unlock": lambda: [linux.dbus("ao", [item]), QtDBus.QDBusObjectPath("/")],
                   "OpenSession": lambda: [QtDBus.QDBusVariant(""), QtDBus.QDBusObjectPath(session)],
                   "GetSecret": lambda: [linux.dbus("(oayays)", secret)],
                   "Close": lambda: []}
        bus = FakeBus()
        bus.answer = lambda message: reply(message, *self.carried(*replies[message.member()]()))
        self.assertEqual(linux.SecretService(linux.SessionBus(lambda: bus)).read(), FAKE_KEY)
        self.assertEqual([call[1:4] for call in bus.calls],
                         [(linux.SecretService.DEFAULT, "org.freedesktop.Secret.Collection", "SearchItems"),
                          ("/org/freedesktop/secrets", "org.freedesktop.Secret.Service", "Unlock"),
                          ("/org/freedesktop/secrets", "org.freedesktop.Secret.Service", "OpenSession"),
                          (item, "org.freedesktop.Secret.Item", "GetSecret"),
                          (session, "org.freedesktop.Secret.Session", "Close")])


def signature(argument):
    if isinstance(argument, QtDBus.QDBusArgument):
        return argument.currentSignature()
    return {str: "s", bool: "b", dict: "a{sv}", QtDBus.QDBusVariant: "v", QtDBus.QDBusObjectPath: "o"}[type(argument)]


if __name__ == "__main__":
    unittest.main()
