"""The API key from File > Settings and where the app keeps it. Plain Python, without PySide6.

No test uses the real Credential Manager or keyring: each one fakes the store, advapi32 under Credential Manager, or
the session bus under the keyring. test_desktop_keyring.py has the keyring's QtDBus calls.
"""
import ctypes
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import keystore  # noqa: E402
from sealed_sim import SimError  # noqa: E402

STORE = keystore.store  # the one this system has, before a test fakes it
FAKE_KEY = "sk-ant-fake-key-for-tests"
ENV_KEY = "sk-ant-fake-key-from-the-environment"
NOT_FOUND, ACCESS_DENIED = 1168, 5
DEFAULT = "/org/freedesktop/secrets/aliases/default"  # the default keyring
UNREACHABLE = "the keyring can't be reached"


def load_as_on_linux():
    """A copy of keystore as Linux loads it. This system's keystore stays as it is."""
    spec = importlib.util.spec_from_file_location("keystore_on_linux", ROOT / "desktop" / "keystore.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "platform", "linux"):
        spec.loader.exec_module(module)
    return module


def setUpModule():
    # No test may use the system's key store: a test that needs one fakes it.
    for call in "read", "write", "delete":
        refuse = mock.patch.object(keystore.store, call, side_effect=AssertionError("tests must fake the key store"))
        refuse.start()
        unittest.addModuleCleanup(refuse.stop)


class FakeStore:
    """The system's store, in memory. error, if set, is what each of its calls raises."""

    def __init__(self):
        self.saved, self.error = "", None

    def read(self):
        self.fail()
        return self.saved

    def write(self, key):
        self.fail()
        self.saved = key

    def delete(self):
        self.fail()
        self.saved = ""

    def fail(self):
        if self.error:
            raise self.error


class KeyTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        for p in (mock.patch.object(keystore, "store", self.store), mock.patch.object(keystore, "entered", ""),
                  mock.patch.object(keystore, "saved", ""), mock.patch.object(keystore, "note", ""),
                  mock.patch.dict(os.environ)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("ANTHROPIC_API_KEY", None)

    def restart(self):
        keystore.entered, keystore.saved, keystore.note = "", "", ""
        keystore.load()

    def save(self, key):
        """What went wrong, or ""."""
        try:
            keystore.save(key)
        except SimError as error:
            return str(error)
        return ""

    def test_without_a_key_there_is_none(self):
        self.restart()
        self.assertEqual((keystore.key(), keystore.status()), ("", "No key is saved."))

    def test_a_saved_key_is_used_and_survives_a_restart(self):
        self.assertEqual(self.save(f"  {FAKE_KEY} \n"), "")  # a paste can bring spaces and a line break around it
        self.assertEqual((keystore.key(), self.store.saved), (FAKE_KEY, FAKE_KEY))
        self.restart()
        self.assertEqual((keystore.key(), keystore.status()), (FAKE_KEY, "A key is saved."))

    def test_remove_deletes_the_saved_key(self):
        self.save(FAKE_KEY)
        keystore.remove()
        self.assertEqual((keystore.key(), self.store.saved, keystore.status()), ("", "", "No key is saved."))
        self.restart()
        self.assertEqual(keystore.key(), "")

    def test_a_remove_that_fails_says_so_and_the_key_stays(self):
        self.save(FAKE_KEY)
        self.store.error = OSError("the keyring is locked")
        with self.assertRaises(SimError) as raised:
            keystore.remove()
        self.assertEqual(str(raised.exception), "The key couldn't be removed: the keyring is locked.")
        self.assertEqual((keystore.key(), keystore.status()), (FAKE_KEY, "A key is saved."))

    def test_the_environments_key_wins_and_settings_says_so(self):
        self.save(FAKE_KEY)
        os.environ["ANTHROPIC_API_KEY"] = ENV_KEY
        self.assertEqual(keystore.key(), ENV_KEY)
        self.assertEqual(keystore.status(), "ANTHROPIC_API_KEY is set, so the app uses that key, not one saved here.")
        os.environ["ANTHROPIC_API_KEY"] = ""  # set but empty is not set, as before
        self.assertEqual(keystore.key(), FAKE_KEY)

    def test_with_the_environments_key_the_saved_one_is_read_too_but_not_used(self):
        self.store.saved = FAKE_KEY
        os.environ["ANTHROPIC_API_KEY"] = ENV_KEY
        self.restart()
        self.assertEqual((keystore.key(), keystore.entered), (ENV_KEY, FAKE_KEY))  # the chat takes both out of its text
        self.assertEqual(keystore.status(), "ANTHROPIC_API_KEY is set, so the app uses that key, not one saved here.")

    def test_what_cant_be_a_key_is_refused_and_nothing_changes(self):
        self.save(FAKE_KEY)
        refused = ("The key contains a line break or another character that can't be in a key. Copy the key again and "
                   "paste it without extra characters.")
        for typed, problem in (("", "Paste the key first."), ("  \n", "Paste the key first."),
                               *((bad, refused) for bad in ("sk-ant-a\nb", "sk-ant-\tb", "sk-ant-é", "sk-ant-\x00",
                                                            "sk-ant-\u200b"))):
            with self.subTest(typed=typed):
                self.assertEqual(self.save(typed), problem)
                self.assertEqual((keystore.key(), self.store.saved, keystore.status()),
                                 (FAKE_KEY, FAKE_KEY, "A key is saved."))

    def test_a_store_that_cant_save_it_keeps_the_key_for_this_session_only(self):
        self.store.error = OSError("the keyring is locked")
        self.assertEqual(self.save(FAKE_KEY), "The key couldn't be saved: the keyring is locked. The app uses it only "
                                              "until you close it.")
        self.assertEqual(keystore.key(), FAKE_KEY)
        self.assertEqual(keystore.status(), "A key is in use until you close the app. It isn't saved.")
        self.store.error = None
        self.assertEqual(self.save(FAKE_KEY), "")  # it works again
        self.assertEqual((self.store.saved, keystore.status()), (FAKE_KEY, "A key is saved."))

    def test_a_store_that_cant_save_it_says_so_when_the_environments_key_is_the_one_used(self):
        os.environ["ANTHROPIC_API_KEY"] = ENV_KEY
        self.store.error = OSError("the keyring is locked")
        for store, why in ((self.store, "the keyring is locked"),
                           (keystore.NoStore(), "this system has no key store that the app can use")):
            keystore.store = store
            self.assertEqual(self.save(FAKE_KEY), f"The key couldn't be saved: {why}. ANTHROPIC_API_KEY is set, so the "
                                                  "app uses that key, not this one.")
            self.assertEqual(keystore.key(), ENV_KEY)

    def test_a_failed_replacement_keeps_the_saved_key_known_and_remove_forgets_it(self):
        self.store.saved = FAKE_KEY
        self.restart()
        self.store.error = OSError("the keyring is locked")  # before it changes anything
        self.save("sk-ant-fake-new-key")
        # The store still has the old key, so the chat must take it out too: the next start uses it.
        self.assertEqual((keystore.key(), keystore.saved, self.store.saved),
                         ("sk-ant-fake-new-key", FAKE_KEY, FAKE_KEY))
        self.store.error = None
        self.save("sk-ant-fake-new-key")
        self.assertEqual((keystore.saved, self.store.saved), ("sk-ant-fake-new-key", "sk-ant-fake-new-key"))
        keystore.remove()
        self.assertEqual((keystore.key(), keystore.saved, self.store.saved), ("", "", ""))

    def test_a_store_that_cant_be_read_with_the_environments_key_set_leaves_that_key_in_use(self):
        os.environ["ANTHROPIC_API_KEY"] = ENV_KEY
        self.store.saved, self.store.error = FAKE_KEY, OSError("the keyring is locked")
        self.restart()
        self.assertEqual(keystore.key(), ENV_KEY)
        self.assertEqual(keystore.status(), "ANTHROPIC_API_KEY is set, so the app uses that key, not one saved here.")

    def test_a_store_that_cant_be_read_at_the_start_says_so(self):
        self.store.saved, self.store.error = FAKE_KEY, OSError("the keyring is locked")
        self.restart()
        self.assertEqual((keystore.key(), keystore.status()),
                         ("", "The saved key couldn't be read: the keyring is locked."))

    def test_the_key_never_goes_into_the_environment_or_a_message(self):
        self.save(FAKE_KEY)
        self.restart()
        self.store.error = OSError("the keyring is locked")
        self.save(FAKE_KEY)
        self.assertNotIn(FAKE_KEY, [*os.environ.values(), keystore.status()])  # Forge and the installer get os.environ

    def test_a_system_without_a_store_keeps_the_key_for_this_session_only(self):
        keystore.store = keystore.NoStore()
        self.restart()
        self.assertEqual(self.save(FAKE_KEY), "The key couldn't be saved: this system has no key store that the app "
                                              "can use. The app uses it only until you close it.")
        self.assertEqual(keystore.key(), FAKE_KEY)
        keystore.remove()
        self.assertEqual(keystore.key(), "")

    def test_windows_keeps_it_in_credential_manager_and_linux_in_the_keyring(self):
        kind = keystore.NoStore
        if sys.platform == "win32":
            kind = keystore.CredentialManager
        elif sys.platform.startswith("linux") and importlib.util.find_spec("PySide6"):
            kind = keystore.SecretService
        self.assertIsInstance(STORE, kind)

    def test_linux_without_pyside6_keeps_the_key_for_this_session_only(self):
        def failing(error):
            def importing(name, *args, **kwargs):
                if name == "PySide6":
                    raise error
                return real_import(name, *args, **kwargs)
            return mock.patch("builtins.__import__", importing)

        real_import = __import__
        with failing(ModuleNotFoundError("No module named 'PySide6'", name="PySide6")):  # as in plain Python
            linux = load_as_on_linux()
        self.assertIsInstance(linux.store, linux.NoStore)
        for broken in (ModuleNotFoundError("No module named 'PySide6.QtDBus'", name="PySide6.QtDBus"),
                       ImportError("libQt6DBus.so.6: cannot open shared object file", name="PySide6.QtDBus")):
            with self.subTest(broken=broken), failing(broken), self.assertRaises(ImportError) as raised:
                load_as_on_linux()  # a broken install must fail
            self.assertIs(raised.exception, broken)


class FakeKeyring:
    """The Secret Service, in memory, as SecretService's bus gives it: each call by path, interface, method and
    arguments, and the prompts. locked: the keyring is locked until a prompt unlocks it. answer: whether the user goes
    through with a prompt. item_prompt: CreateItem asks too. error: what each call raises. replies: a method's
    successful reply, instead of what the method does."""
    INTERFACES = {"OpenSession": "Service", "Unlock": "Service", "SearchItems": "Collection", "CreateItem": "Collection",
                  "GetSecret": "Item", "Delete": "Item", "Close": "Session"}

    def __init__(self):
        self.items, self.sessions = {}, set()  # item path: (collection, label, attributes, secret, content type)
        self.locked, self.answer, self.item_prompt, self.error, self.replies = False, True, False, None, {}
        self.opened, self.prompts = 0, []

    def call(self, path, interface, method, *args):
        if self.error:
            raise self.error
        assert interface == "org.freedesktop.Secret." + self.INTERFACES[method], (interface, method)
        if method in self.replies:
            return self.replies[method]
        return getattr(self, method)(path, *args)

    def prompt(self, path):
        self.prompts.append(path)
        if self.answer and path == "/prompt/unlock":
            self.locked = False
        return self.answer

    def refuse_if_locked(self):
        if self.locked:
            raise OSError(UNREACHABLE)  # as SessionBus gives the keyring's IsLocked error

    def OpenSession(self, path, algorithm, value):
        assert (path, algorithm, value) == ("/org/freedesktop/secrets", "plain", ""), (path, algorithm, value)
        self.opened += 1
        session = f"/org/freedesktop/secrets/session/s{self.opened}"
        self.sessions.add(session)
        return ["", session]

    def Close(self, session):
        self.sessions.remove(session)
        return []

    def Unlock(self, path, paths):
        assert path == "/org/freedesktop/secrets" and paths, (path, paths)
        return [[], "/prompt/unlock"] if self.locked else [paths, "/"]

    def SearchItems(self, path, attributes):
        assert path == DEFAULT, path
        return [[item for item, (_, _, found, *_) in self.items.items() if found == attributes]]

    def GetSecret(self, item, session):
        self.refuse_if_locked()
        assert session in self.sessions, session
        *_, secret, content_type = self.items[item]
        return [(session, b"", secret, content_type)]

    def CreateItem(self, path, properties, secret, replace):
        self.refuse_if_locked()
        session, parameters, value, content_type = secret
        assert (session in self.sessions, parameters, replace) == (True, b"", True), (session, parameters, replace)
        attributes = properties["org.freedesktop.Secret.Item.Attributes"]
        for item, (_, _, found, *_) in list(self.items.items()):
            if found == attributes:  # replace: the old item goes
                del self.items[item]
        item = f"/org/freedesktop/secrets/collection/login/{self.opened}"
        self.items[item] = (path, properties["org.freedesktop.Secret.Item.Label"], attributes, value, content_type)
        return [item, "/prompt/create" if self.item_prompt else "/"]

    def Delete(self, item):
        self.refuse_if_locked()
        del self.items[item]
        return ["/"]


class SecretServiceTest(unittest.TestCase):
    """The app's Secret Service calls, to a fake keyring: the real keyring and session bus are never used."""

    def setUp(self):
        self.keyring = FakeKeyring()
        self.store = keystore.SecretService(self.keyring)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("ANTHROPIC_API_KEY", None)

    def saved(self):
        return [(collection, label, attributes, secret.decode(), kind)
                for collection, label, attributes, secret, kind in self.keyring.items.values()]

    def failure(self, call):
        with self.assertRaises(OSError) as raised:
            call()
        return str(raised.exception)

    def test_the_key_is_an_item_of_the_default_keyring(self):
        self.store.write(FAKE_KEY)
        self.assertEqual(self.saved(), [(DEFAULT, "Sealed deck sim: Claude API key",
                                         {"application": "mtg_sim", "account": "claude-api-key"}, FAKE_KEY,
                                         "text/plain")])
        self.assertEqual(self.store.read(), FAKE_KEY)
        self.store.write("sk-ant-new")  # replaces it
        self.assertEqual(([item[3] for item in self.saved()], self.store.read()), (["sk-ant-new"], "sk-ant-new"))
        self.store.delete()
        self.assertEqual((self.keyring.items, self.store.read()), ({}, ""))
        self.assertEqual((self.keyring.sessions, self.keyring.prompts), (set(), []))  # each closed, nothing asked

    def test_no_saved_key_is_no_key_and_nothing_to_remove(self):
        self.assertEqual(self.store.read(), "")
        self.store.delete()
        self.assertEqual((self.keyring.opened, self.keyring.prompts), (0, []))

    def test_a_locked_keyring_asks_once_to_unlock_it(self):
        self.store.write(FAKE_KEY)
        for call, result in ((self.store.read, FAKE_KEY), (lambda: self.store.write("sk-ant-new"), None),
                             (self.store.delete, None)):
            with self.subTest(call=call):
                self.keyring.locked, self.keyring.prompts = True, []
                self.assertEqual(call(), result)
                self.assertEqual((self.keyring.prompts, self.keyring.locked), (["/prompt/unlock"], False))
        self.assertEqual(self.keyring.items, {})

    def test_a_dismissed_prompt_is_a_keyring_that_cant_be_reached(self):
        self.store.write(FAKE_KEY)
        self.keyring.locked, self.keyring.answer = True, False
        for call in (self.store.read, lambda: self.store.write("sk-ant-new"), self.store.delete):
            with self.subTest(call=call):
                self.keyring.prompts = []
                self.assertEqual(self.failure(call), UNREACHABLE)
                self.assertEqual(self.keyring.prompts, ["/prompt/unlock"])  # once: no retry
        self.assertEqual([item[3] for item in self.saved()], [FAKE_KEY])
        self.assertEqual(self.keyring.sessions, set())

    def test_with_the_environments_key_set_a_locked_keyring_is_never_asked(self):
        self.store.write(FAKE_KEY)
        self.keyring.locked = True
        os.environ["ANTHROPIC_API_KEY"] = ENV_KEY  # load() must never ask for a password then
        self.assertEqual((self.store.read(), self.keyring.prompts), ("", []))

    def test_at_most_one_prompt_per_operation(self):
        self.keyring.locked = self.keyring.item_prompt = True  # a keyring that asks again to create the item
        self.assertEqual(self.failure(lambda: self.store.write(FAKE_KEY)), UNREACHABLE)
        self.assertEqual(self.keyring.prompts, ["/prompt/unlock"])
        self.keyring.prompts = []
        self.store.write(FAKE_KEY)  # unlocked now, so the item's is its one prompt
        self.assertEqual(self.keyring.prompts, ["/prompt/create"])
        self.keyring.answer = False
        self.assertEqual(self.failure(lambda: self.store.write(FAKE_KEY)), UNREACHABLE)

    def use_in_keystore(self):
        for p in (mock.patch.object(keystore, "store", self.store), mock.patch.object(keystore, "entered", ""),
                  mock.patch.object(keystore, "saved", ""), mock.patch.object(keystore, "note", "")):
            p.start()
            self.addCleanup(p.stop)

    def test_a_reply_that_isnt_a_secret_at_the_start_is_a_plain_status_not_a_crash(self):
        self.use_in_keystore()
        self.store.write(FAKE_KEY)
        for secret in [], [b"sk-ant-bare-bytes"], [("/s", b"", "sk-ant-not-bytes", "text/plain")], [(b"",)]:
            with self.subTest(secret=secret):
                self.keyring.replies = {"GetSecret": secret}
                keystore.note = ""
                keystore.load()  # before the window shows: anything but OSError would stop the app
                self.assertEqual((keystore.key(), keystore.status(), self.keyring.sessions),
                                 ("", "The saved key couldn't be read: the keyring can't be reached.", set()))

    def test_a_reply_of_the_wrong_shape_is_a_keyring_that_cant_be_reached(self):
        read, write = self.store.read, lambda: self.store.write(FAKE_KEY)
        for method, reply, call in (
                ("SearchItems", [], read), ("SearchItems", ["/item"], read), ("SearchItems", [["/item", 5]], read),
                ("Unlock", [[]], write), ("Unlock", [["/c"], 5], write), ("Unlock", [{}, "/"], write),
                ("OpenSession", [""], read), ("OpenSession", ["", 5], read),
                ("CreateItem", ["/item"], write), ("CreateItem", ["/item", None], write),
                ("Delete", [b"/"], self.store.delete), ("Delete", [], self.store.delete)):
            with self.subTest(method=method, reply=reply):
                self.keyring.replies = {}
                self.store.write(FAKE_KEY)
                self.keyring.replies = {method: reply}
                self.assertEqual(self.failure(call), UNREACHABLE)
                self.assertEqual(self.keyring.sessions, set())

    def test_a_keyring_that_cant_be_reached_leaves_a_plain_message_and_a_key_for_this_session_only(self):
        self.use_in_keystore()
        self.keyring.locked, self.keyring.answer = True, False
        with self.assertRaises(SimError) as raised:
            keystore.save(FAKE_KEY)
        self.assertEqual(str(raised.exception), "The key couldn't be saved: the keyring can't be reached. The app "
                                                "uses it only until you close it.")
        self.assertEqual((keystore.key(), keystore.status()),
                         (FAKE_KEY, "A key is in use until you close the app. It isn't saved."))
        self.keyring.error = OSError(UNREACHABLE)
        keystore.load()
        self.assertEqual(keystore.status(), "The saved key couldn't be read: the keyring can't be reached.")


class FakeAdvapi32:
    """advapi32's Cred*W functions over a dict, called with the ctypes arguments that the app passes."""

    def __init__(self):
        self.credentials, self.error, self.freed = {}, 0, 0

    def failed(self, code):
        ctypes.set_last_error(code)
        return 0

    def CredWriteW(self, credential, flags):
        credential = credential._obj
        if self.error:
            return self.failed(self.error)
        blob = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        self.credentials[credential.TargetName, credential.Type] = (blob, credential.Persist, flags)
        return 1

    def CredReadW(self, target, kind, flags, found):
        if self.error or (target, kind) not in self.credentials:
            return self.failed(self.error or NOT_FOUND)
        blob, persist, _ = self.credentials[target, kind]
        self.found = keystore.Credential(Type=kind, TargetName=target, CredentialBlobSize=len(blob), Persist=persist,
                                         CredentialBlob=ctypes.create_string_buffer(blob, len(blob)))
        found._obj.contents = self.found
        return 1

    def CredFree(self, pointer):
        self.assertEqual(ctypes.addressof(pointer.contents), ctypes.addressof(self.found))
        self.freed += 1

    def CredDeleteW(self, target, kind, flags):
        if self.error or (target, kind) not in self.credentials:
            return self.failed(self.error or NOT_FOUND)
        del self.credentials[target, kind]
        return 1


@unittest.skipUnless(sys.platform == "win32", "Credential Manager is only on Windows")
class CredentialManagerTest(unittest.TestCase):
    """The app's ctypes calls, to a fake advapi32: the real Credential Manager is never used."""

    def setUp(self):
        self.dll = FakeAdvapi32()
        self.dll.assertEqual = self.assertEqual
        p = mock.patch.object(keystore, "advapi32", self.dll)
        p.start()
        self.addCleanup(p.stop)
        self.store = keystore.CredentialManager()

    def test_the_key_is_a_generic_credential_of_this_user_kept_on_this_pc(self):
        self.store.write(FAKE_KEY)
        # CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE: not roamed to the user's other PCs
        self.assertEqual(self.dll.credentials, {("Sealed deck sim: Claude API key", 1): (FAKE_KEY.encode(), 2, 0)})
        self.assertEqual((self.store.read(), self.dll.freed), (FAKE_KEY, 1))
        self.store.write("sk-ant-new")  # replaces it
        self.assertEqual(self.store.read(), "sk-ant-new")
        self.store.delete()
        self.assertEqual((self.dll.credentials, self.store.read()), ({}, ""))

    def test_no_saved_key_is_no_key_and_nothing_to_remove(self):
        self.assertEqual(self.store.read(), "")
        self.store.delete()
        self.assertEqual(self.dll.freed, 0)

    def test_an_error_is_a_plain_message_without_the_key(self):
        self.store.write(FAKE_KEY)
        self.dll.error = ACCESS_DENIED
        for call in (self.store.read, lambda: self.store.write(FAKE_KEY), self.store.delete):
            with self.subTest(call=call), self.assertRaises(OSError) as raised:
                call()
            self.assertRegex(str(raised.exception), r"^Credential Manager gave error 5 \(\S.*[^.]\)$")  # Windows' text
            self.assertNotIn(FAKE_KEY, str(raised.exception))
        self.dll.error = NOT_FOUND
        with self.assertRaises(OSError):  # a write must never fail quietly
            self.store.write(FAKE_KEY)


if __name__ == "__main__":
    unittest.main()
