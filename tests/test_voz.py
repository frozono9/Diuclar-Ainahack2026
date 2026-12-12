"""Voice layer: TTS normaliser, crisis rules, per-sentence verifier, silence and language policies."""
import unittest

from gencat.voz.normalitzador import dir_en_veu


class NormalitzadorTests(unittest.TestCase):
    def test_phone_numbers_and_short_lines(self):
        self.assertEqual(dir_en_veu("Truqui al 012 o al 612 34 56 78.", "ca"),
                         "Truqui al zero u dos o al sis u dos, tres quatre, cinc sis, set vuit.")
        self.assertIn("seis uno dos", dir_en_veu("Llame al 612345678.", "es"))

    def test_dni_and_registration_number_are_spelled(self):
        self.assertEqual(dir_en_veu("El seu DNI és 12345678Z.", "ca"),
                         "El seu de ena i és u dos tres quatre cinc sis set vuit zeta.")
        self.assertIn("ics u dos", dir_en_veu("NIE X1234567L", "ca"))
        self.assertEqual(dir_en_veu("Número de registre RGC-2026-000123.", "ca"),
                         "Número de registre erra ge ce dos zero dos sis zero zero zero u dos tres.")

    def test_money_dates_times_percent(self):
        self.assertEqual(dir_en_veu("Són 664,20 €.", "ca"), "Són sis-cents seixanta-quatre euros amb vint cèntims.")
        self.assertEqual(dir_en_veu("La cita és el 2026-12-03 a les 9:40.", "ca"),
                         "La cita és el dijous, tres de desembre a les nou i quaranta.")
        self.assertEqual(dir_en_veu("A las 10:00.", "es"), "A las diez.")
        self.assertIn("jueves, tres de diciembre", dir_en_veu("El 2026-12-03.", "es"))
        self.assertIn("vint per cent", dir_en_veu("Un 20 % més.", "ca"))

    def test_a_huge_number_is_read_digit_by_digit_instead_of_raising(self):
        # the model wrote a 28-digit number in the load study (docs/carga.md); num2words raises above 10^27
        said = dir_en_veu("El codi és 5142100675129145112123121451.", "ca")
        self.assertTrue(said.startswith("El codi és cinc u quatre dos"))

    def test_no_urls_or_markdown(self):
        out = dir_en_veu("**Important:** consulteu https://web.gencat.cat/ca/tramits o gencat.cat", "ca")
        self.assertNotIn("http", out)
        self.assertNotIn("*", out)
        self.assertIn("gencat punt cat", out)
        link = dir_en_veu("Pots fer-ho a [aquest enllaç](https://ovt.gencat.cat/gsitgf/AppJava/x.do?a=1&b=2).", "ca")
        self.assertEqual(link, "Pots fer-ho a gencat punt cat.")  # live call 29/11: «aquest enllaç» on a phone

    def test_plain_numbers_and_postal_codes(self):
        self.assertEqual(dir_en_veu("Té 3 fills.", "ca"), "Té tres fills.")
        self.assertIn("zero vuit zero zero u", dir_en_veu("Codi postal 08001.", "ca"))
        self.assertIn("mil dos-cents", dir_en_veu("Uns 1.200 habitants.", "ca"))


if __name__ == "__main__":
    unittest.main()


class CrisiTests(unittest.TestCase):
    def test_categories_and_weak_signals(self):
        from gencat.voz.crisi import answer, detect
        self.assertEqual(detect("de vegades penso que millor no seguir")["categoria"], "suicidi")
        self.assertEqual(detect("Quiero acabar con todo")["categoria"], "suicidi")
        self.assertEqual(detect("El meu marit em pega")["categoria"], "violencia")
        self.assertEqual(detect("Mi padre no respira")["categoria"], "emergencia")
        for said in ("M'estic morint, ajuda'm!", "Socors!", "Me estoy muriendo", "No puc respirar", "Tinc dolor al pit",
                     "Necessito una ambulància"):  # live call 29/11: the first one got «No puc ajudar-te amb això»
            self.assertEqual(detect(said)["categoria"], "emergencia", said)
        self.assertIsNone(detect("Em moro de ganes de tenir el títol")["categoria"])
        weak = detect("Ja no puc més, m'han tret de casa")
        self.assertIsNone(weak["categoria"])
        self.assertTrue(weak["alerta"])
        self.assertEqual(detect("Voldria demanar la renda garantida"), {"categoria": None, "alerta": False})
        self.assertIn("024", answer("suicidi", "es"))
        self.assertIn("900 900 120", answer("violencia", "ca"))


class PoliticaTests(unittest.TestCase):
    def test_silences_in_order_and_once(self):
        from gencat.voz.politica import Silences
        s = Silences()
        self.assertIsNone(s.tick(5))
        self.assertIn("Hi ets?", s.tick(9)[0])
        self.assertIsNone(s.tick(20))
        self.assertEqual(s.tick(61)[1], "segueix")
        self.assertEqual(s.tick(200, "es")[1], "penja")
        s.reset()
        self.assertIn("Hi ets?", s.tick(9)[0])

    def test_language_switches_after_two_turns(self):
        from gencat.voz.politica import Idioma
        lang = Idioma()
        self.assertEqual(lang.turn("es"), "ca")
        self.assertEqual(lang.turn("ca"), "ca")
        self.assertEqual(lang.turn("es"), "ca")
        self.assertEqual(lang.turn("es"), "es")
        self.assertEqual(lang.turn("ca"), "es")

    def test_language_of_a_turn(self):
        from gencat.voz.politica import detect_lang
        self.assertEqual(detect_lang("Hola, quiero pedir una cita para renovar el DNI"), "es")
        self.assertEqual(detect_lang("Bon dia, vull demanar una beca per al meu fill"), "ca")
        self.assertIsNone(detect_lang("sí"))  # too short to move the policy
        self.assertIsNone(detect_lang("612 34 56 78"))

    def test_dni_is_spelled(self):
        from gencat.voz.normalitzador import dir_en_veu
        # Matxa read "DNI" as a word and Whisper heard "diner" (layer C smoke, 27/11)
        self.assertTrue(dir_en_veu("Digues el DNI.", "ca").startswith("Digues el de ena i"))
        self.assertIn("de ene i", dir_en_veu("Dime el DNI.", "es"))

    def test_postal_code_with_leading_zero(self):
        from gencat.voz.normalitzador import dir_en_veu
        # layer C: "El codi postal és 08911" was read "vuit mil nou-cents onze" and heard as 8911
        self.assertIn("zero vuit nou u u", dir_en_veu("El codi postal és 08911.", "ca"))

    def test_emergency_numbers_digit_by_digit(self):
        from gencat.voz.normalitzador import dir_en_veu
        self.assertEqual(dir_en_veu("Truca al 112.", "ca"), "Truca al u u dos.")
        self.assertEqual(dir_en_veu("Llama al 112.", "es"), "Llama al uno uno dos.")
        self.assertIn("cent dotze euros", dir_en_veu("Són 112 euros.", "ca"))

    def test_acronyms_in_parentheses_are_not_read(self):
        from gencat.voz.normalitzador import dir_en_veu
        self.assertEqual(dir_en_veu("Ajuts per a llibres en català (MANUALS).", "ca"), "Ajuts per a llibres en català.")
        self.assertIn("(per exemple", dir_en_veu("Porta un document (per exemple el DNI).", "ca"))

    def test_helplines_are_spoken_in_digit_groups(self):
        from gencat.voz.normalitzador import dir_en_veu
        self.assertIn("nou zero zero, nou zero zero, u dos zero", dir_en_veu("Truca al 900 900 120.", "ca"))
