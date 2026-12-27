"""What the board signs and sends to tell a phone without an app (ftask/push.py): the signature, who may be sent to, and the message."""
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401
from ftask import push

# RFC 6979, appendix A.2.5: the key, its public point, and for two texts the number used once and the signature (SHA-256)
KEY = "C9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721"
POINT = ("60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6", "7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299")
GIVEN = {b"sample": ("A6E3C57DD01ABE90086538398355DD4C3B17AA873382B0F24D6129493D8AAD60",
                     "EFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716", "F7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8"),
         b"test": ("D16B6AE827F17175E040871A1C7EC3500192C4C92677336EC2537ACAEE0008E0",
                   "F1ABB023518351CD71D881567B1EA663ED3EFCF6C5132B354F28D3B0B7D38367", "019F4113742A2B14BD25926B49C649155F267E60D3814B4C0CC84250E46F0083")}


def key_of(hexed) -> str:
    return push.b64(bytes.fromhex(hexed))


class SignatureTests(unittest.TestCase):
    def test_the_public_half_and_the_signatures_are_the_ones_the_standard_gives(self):
        key = key_of(KEY)
        shown = push.unb64(push.public(key))
        self.assertEqual((shown[:1], shown[1:33].hex().upper(), shown[33:].hex().upper()), (b"\x04", *POINT))
        for text, (once, r, s) in GIVEN.items():
            self.assertEqual("%064X" % push._once(int(KEY, 16), hashlib.sha256(text).digest()), once)
            signature = push.sign(key, text)
            self.assertEqual((signature[:32].hex().upper(), signature[32:].hex().upper()), (r, s))
            self.assertEqual(push.sign(key, text), signature)           # the same text, the same signature: nothing is left to chance

    def test_a_signature_holds_for_its_text_and_its_key_only(self):
        key, other = push.new_key(), push.new_key()
        signature = push.sign(key, b"one line")
        self.assertTrue(push.verify(push.public(key), b"one line", signature))
        self.assertFalse(push.verify(push.public(key), b"one line.", signature))
        self.assertFalse(push.verify(push.public(other), b"one line", signature))
        self.assertFalse(push.verify(push.public(key), b"one line", signature[:-1] + bytes([signature[-1] ^ 1])))
        self.assertFalse(push.verify(push.public(key), b"one line", bytes(64)))
        self.assertFalse(push.verify(push.public(key), b"one line", signature[:63]))
        self.assertFalse(push.verify(push.b64(b"\x04" + bytes(64)), b"one line", signature))       # a point that is not on the curve
        self.assertFalse(push.verify("not a key", b"one line", signature))

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL is not installed")
    def test_openssl_takes_the_signature(self):
        def number(b):
            b = b.lstrip(b"\x00") or b"\x00"
            b = b"\x00" + b if b[0] & 0x80 else b
            return b"\x02" + bytes([len(b)]) + b
        for n in range(6):
            key, text = push.new_key(), b"line %d" % n
            signature = push.sign(key, text)
            body = number(signature[:32]) + number(signature[32:])
            with tempfile.TemporaryDirectory() as d:
                d = Path(d)
                # the public half as OpenSSL reads one: the standard start for a P-256 key, then the point
                (d / "key").write_bytes(bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200") + push.unb64(push.public(key)))
                (d / "sig").write_bytes(b"\x30" + bytes([len(body)]) + body)
                (d / "text").write_bytes(text)
                r = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(d / "key"), "-keyform", "DER", "-signature", str(d / "sig"), str(d / "text")],
                                   capture_output=True, text=True, timeout=30)
                self.assertIn("Verified OK", r.stdout, r.stderr)

    def test_keys_differ_and_only_a_key_is_taken_for_one(self):
        keys = {push.new_key() for _ in range(20)}
        self.assertEqual(len(keys), 20)
        for key in keys:
            self.assertTrue(push.sound(key))
            self.assertRegex(key, r"^[-_A-Za-z0-9]{43}$")
            self.assertEqual(len(push.unb64(push.public(key))), 65)
        too_big = push.b64(push._N.to_bytes(32, "big"))
        for bad in (None, 7, "", "short", "A" * 43, too_big, "=" * 43, "A" * 44, {"key": 1}, key_of(KEY) + "A"):
            self.assertFalse(push.sound(bad), bad)
            with self.assertRaises(ValueError):
                push.sign(bad, b"x")

    def test_text_that_is_not_base64url_is_not_read(self):
        self.assertEqual(push.unb64(push.b64(b"\x00\xff\x10 any bytes")), b"\x00\xff\x10 any bytes")
        for bad in ("a+b/", "ab=d", "a", "a b", None, b"abcd"):
            with self.assertRaises(ValueError):
                push.unb64(bad)


class WhereToTests(unittest.TestCase):
    def test_only_the_browser_makers_alert_services(self):
        for good, host in (("https://fcm.googleapis.com/fcm/send/abc:DEF-_1", "fcm.googleapis.com"),
                           ("https://fcm.googleapis.com/wp/abc", "fcm.googleapis.com"),
                           ("https://updates.push.services.mozilla.com/wpush/v2/gAAAA", "updates.push.services.mozilla.com"),
                           ("https://web.push.apple.com/QGk3", "web.push.apple.com"),
                           ("https://wns2-db5p.notify.windows.com/w/?token=BQYAAAC%2f", "wns2-db5p.notify.windows.com")):
            self.assertEqual(push.service(good), host)
        for bad in ("http://fcm.googleapis.com/fcm/send/abc",                    # not https
                    "https://fcm.googleapis.com.evil.example/x", "https://evil.example/fcm.googleapis.com", "https://notfcm.googleapis.com/x",
                    "https://evilpush.apple.com/x", "https://notify.windows.com/x",
                    "https://user@fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x", "https://fcm.googleapis.com@127.0.0.1/x",
                    "https://127.0.0.1/x", "https://localhost/x", "https://[::1]/x", "https://[x", "https://FCM.googleapis.com/x",
                    "https://fcm.googleapis.com/x#part", "https://fcm.googleapis.com/a b", "https://fcm.googleapis.com/\n", "file:///etc/passwd",
                    "https://fcm.googleapis.com/" + "a" * 1500, "", None, 7, ["https://fcm.googleapis.com/x"]):
            self.assertIsNone(push.service(bad), bad)

    def test_what_says_who_sends_is_for_one_service_and_a_day_at_most(self):
        key = push.new_key()
        said = push.authorization(key, "fcm.googleapis.com", 1_800_000_000)
        self.assertRegex(said, r"^vapid t=[-_A-Za-z0-9]+\.[-_A-Za-z0-9]+\.[-_A-Za-z0-9]{86}, k=[-_A-Za-z0-9]{87}$")
        token, shown = said[len("vapid t="):].split(", k=")
        head, claims, signature = token.split(".")
        self.assertEqual(json.loads(push.unb64(head)), {"typ": "JWT", "alg": "ES256"})
        self.assertEqual(json.loads(push.unb64(claims)), {"aud": "https://fcm.googleapis.com", "exp": 1_800_000_000 + push.SIGNED_FOR, "sub": push.ABOUT})
        self.assertLessEqual(push.SIGNED_FOR, 86400)
        self.assertEqual(shown, push.public(key))
        self.assertTrue(push.verify(shown, (head + "." + claims).encode(), push.unb64(signature)))
        self.assertNotIn(key, said)

    def test_the_message_is_empty(self):
        req = push.request("https://fcm.googleapis.com/fcm/send/abc", "vapid t=x, k=y")
        self.assertEqual((req.get_method(), req.data, req.full_url), ("POST", b"", "https://fcm.googleapis.com/fcm/send/abc"))
        sent = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual({k: sent[k] for k in ("authorization", "ttl", "urgency", "topic", "content-length")},
                         {"authorization": "vapid t=x, k=y", "ttl": "86400", "urgency": "high", "topic": "ftask", "content-length": "0"})
        self.assertTrue(sent["user-agent"].startswith("ftask/"))


if __name__ == "__main__":
    unittest.main()
