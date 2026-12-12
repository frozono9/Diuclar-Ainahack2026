"""Keypad policy: when to offer it, and what the keys become. Agent sentences are from layer C (job 49474034)."""
import unittest

from gencat.voz.teclat import compose, dni_letter, keys_for, offer


class OfferTests(unittest.TestCase):
    def test_agent_asks_for_the_dni(self):
        self.assertEqual(offer("Perfecte, Miguel. Ara necessito el teu DNI o NIE.")[0], "dni")
        self.assertEqual(offer("Ara necessito el teu codi postal.")[0], "cp")
        self.assertEqual(offer("Molt bé. Em pots dir el teu DNI?")[0], "dni")

    def test_a_list_of_fields_offers_it_too(self):  # dev layer C: forms start with the whole list
        self.assertEqual(offer("Necessito el teu nom, cognoms, DNI i telèfon.")[0], "dni")
        self.assertEqual(offer("Per a la sol·licitud em caldrà: nom, DNI o NIE, adreça amb codi postal i l'IBAN.")[0], "dni")

    def test_typed_in_a_turn(self):
        from gencat.voz.teclat import typed_in
        got, rest = typed_in("Em dic Carlos. El meu DNI és 41236879H i visc al 08911.")
        self.assertEqual(got, [("dni", "41236879#"), ("cp", "08911#")])
        self.assertNotIn("41236879", rest)

    def test_idcat_mobil_is_not_a_phone(self):  # a real test call: the keypad line came out of nowhere
        self.assertIsNone(offer("Per internet, necessites un certificat digital o l'idCAT Mòbil. Quines dades necessites?"))
        self.assertEqual(offer("Em pots dir el teu mòbil?")[0], "tel")

    def test_not_a_request(self):
        self.assertIsNone(offer("Et resumeixo: DNI 12345678Z, codi postal 08001. Ho confirmes?"))
        self.assertIsNone(offer("El DNI ha de ser vigent."))
        self.assertIsNone(offer(""))


class ComposeTests(unittest.TestCase):
    def test_dni_letter_is_the_check(self):
        self.assertEqual(dni_letter("12345678"), "Z")
        self.assertEqual(compose("dni", "57370750#"), f"El meu DNI és 57370750{dni_letter('57370750')} (ho he teclejat).")

    def test_nie(self):
        # X1234567L: the check uses 0 for X
        self.assertEqual(compose("dni", "*01234567#"), "El meu NIE és X1234567L (ho he teclejat).")

    def test_postal_code_and_bad_lengths(self):
        self.assertEqual(compose("cp", "08911#"), "El meu codi postal és 08911 (ho he teclejat).")
        self.assertIsNone(compose("cp", "8911#"))
        self.assertIsNone(compose("dni", "1234567#"))


class HarnessKeysTests(unittest.TestCase):
    def test_keys_from_what_the_citizen_says(self):
        self.assertEqual(keys_for("dni", "El meu DNI és 57370750X."), ("57370750#", "El meu DNI és ."))
        self.assertEqual(keys_for("dni", "És el X1234567L.")[0], "*01234567#")
        self.assertEqual(keys_for("dni", "El meu DNI és el 229 692 69C.")[0], "22969269#")
        self.assertEqual(keys_for("cp", "Visc a Badalona, al 08911.")[0], "08911#")
        self.assertIsNone(keys_for("dni", "No el tinc a mà."))
        self.assertEqual(keys_for("iban", "És l'ES91 2100 0418 4502 0005 1332.")[0], "9121000418450200051332#")

    def test_iban_and_guessing_the_field(self):
        from gencat.voz.teclat import guess_field
        self.assertEqual(offer("Ara necessito l'IBAN del compte on vols cobrar.")[0], "iban")
        self.assertEqual(compose("iban", "9121000418450200051332#"), "El meu IBAN és ES9121000418450200051332 (ho he teclejat).")
        self.assertEqual([guess_field(k) for k in ("12345678#", "*01234567#", "08911#", "1" * 22, "641266004#", "123#")],
                         ["dni", "dni", "cp", "iban", "tel", None])

    def test_phone_and_bare_dni(self):  # dev layer C with the keypad: dev-g-04, dev-g-09 (phone), dev-g-06 (no letter)
        from gencat.voz.teclat import typed_in
        self.assertEqual(keys_for("tel", "El meu telèfon és 641 26 60 04.")[0], "641266004#")
        self.assertEqual(compose("tel", "641266004#"), "El meu telèfon és 641266004 (ho he teclejat).")
        self.assertEqual(keys_for("dni", "DNI: 71834047")[0], "71834047#")
        self.assertEqual(keys_for("dni", "Truca al 641 266 004 o al meu DNI 71834047.")[0], "71834047#")
        got, _ = typed_in("El DNI és 71834047 i el telèfon 641 26 60 04, al 43003.")
        self.assertEqual(sorted(f for f, _ in got), ["cp", "dni", "tel"])


if __name__ == "__main__":
    unittest.main()


class PhoneLineKeypadTests(unittest.TestCase):
    """The layer C phone line with the keypad: the typed value bypasses TTS and ASR, the rest goes through them."""

    def line(self, heard):
        import asyncio

        import numpy as np

        from eval.bench.voz_channel import PhoneLine

        class Voice:
            def say(self, text, speaker=None):
                self.last = text
                return np.zeros(8000, dtype=np.float32)

        pl = object.__new__(PhoneLine)
        pl.language, pl.itn, pl.asr_lock, pl.pool = "ca", True, asyncio.Lock(), asyncio.Queue()
        pl.voice = Voice()
        pl.pool.put_nowait(pl.voice)
        pl.asr = lambda audio, generate_kwargs, **kw: {"text": heard}
        return pl

    def hear(self, pl, text, keypad):
        import asyncio
        return asyncio.run(pl.hear(text, {"id": "dev-g-01", "idioma": "ca"}, 1, keypad=keypad))

    def test_typed_dni_reaches_the_agent_intact(self):
        pl = self.line("D'acord, aquí el tens")
        heard, info = self.hear(pl, "D'acord, aquí el tens: 57370750X.", True)
        self.assertEqual(info["teclat"], ["57370750#"])
        self.assertTrue(heard.endswith("El meu DNI és 57370750X (ho he teclejat)."), heard)
        self.assertNotIn("57370750", pl.voice.last)  # the number was typed, not said

    def test_without_the_value_it_is_all_spoken(self):
        pl = self.line("Un moment que el busco.")
        heard, info = self.hear(pl, "Un moment que el busco.", True)
        self.assertNotIn("teclat", info)
        self.assertEqual(heard, "Un moment que el busco.")
