"""The broker scrubs with a fixed hold-back, so the length of what it passes on says nothing about the secret."""
import unittest

import helpers  # noqa: F401
from ftask_vault import vault

KEY = "test-key-0123456789abcdef"
TOKEN = "read-token-0123456789abcdef"


class FixedHoldScrubberTest(unittest.TestCase):
    """The broker's scrubber must not tell, by the length of what it passes on, whether the end of a read is a start of
    the secret (an echoing endpoint would give the key away a character at a time)."""

    def test_frame_lengths_do_not_depend_on_a_guess(self):
        from ftask_vault import vault
        value = "fal-key-AbCdEfGh0123456789-xyz"
        lens = {}
        for guess in ("f", "q", "fal-key-AbC", "fal-key-AbX"):
            s = vault.Scrubber({"n": value}, fixed_hold=True)
            chunk = b"p" * (65536 - len(guess)) + guess.encode()
            lens[guess] = len(s.feed(chunk))
        self.assertEqual(len(set(lens.values())), 1, lens)

    def test_fixed_hold_still_hides_every_form_across_any_cut(self):
        from ftask_vault import vault
        import base64
        value = "fal-key-AbCdEfGh0123456789-xyz"
        for form in (value.encode(), base64.b64encode(value.encode()), value.encode().hex().encode()):
            text = b"head " + form + b" mid " + form + b" tail"
            for cut in range(1, len(text)):
                for step in (1, 7, cut):
                    s = vault.Scrubber({"n": value}, fixed_hold=True)
                    out = s.feed(text[:cut])
                    rest = text[cut:]
                    for i in range(0, len(rest), step):
                        out += s.feed(rest[i:i + step])
                    out += s.end()
                    self.assertNotIn(form, out)
                    self.assertEqual(out, b"head [secret n] mid [secret n] tail")


if __name__ == "__main__":
    unittest.main()
