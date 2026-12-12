"""ITN on what Whisper 3370h actually wrote in the layer C smoke (job 49473485) and on the edge cases around it."""
import unittest

from gencat.voz.itn import to_digits


class ItnTests(unittest.TestCase):
    def check(self, heard, want):
        self.assertEqual(to_digits(heard), want)

    def test_digits_said_one_by_one(self):
        self.check("El meu telèfon és el sis tres cinc nou sis set cinc quatre vuit.",
                   "El meu telèfon és el 635967548.")
        self.check("És el sis tres cinc, nou sis, sis cinc, quatre vuit.", "És el 635966548.")

    def test_dni_with_letter(self):
        self.check("El meu DNI és el cinc set tres set zero set cinc zero ics.", "El meu DNI és el 57370750X.")
        self.check("El DNI és u dos tres quatre cinc sis set vuit zeta.", "El DNI és 12345678Z.")
        self.check("NIE ics u dos tres quatre cinc sis set ela.", "NIE X1234567L.")

    def test_composed_numbers(self):
        self.check("La meva data de naixement és el dinou de març de mil nou-cents noranta.",
                   "La meva data de naixement és el 19 de març de 1990.")
        self.check("Viu al carrer de la Font, número cent vint-i-set.", "Viu al carrer de la Font, número 127.")
        self.check("Som quatre a casa i cobrem mil dos-cents euros.", "Som 4 a casa i cobrem 1200 euros.")
        self.check("Tengo treinta y cinco años.", "Tengo 35 años.")
        self.check("Nací en dos mil uno.", "Nací en 2001.")

    def test_phone_said_in_groups(self):  # layer B, 3370h at 8 kHz
        self.check("El meu telèfon és el sis-cents sis, zero dos, seixanta-tres, onze.", "El meu telèfon és el 606026311.")
        self.check("És el sis-cents dinou vint-i-nou zero tres vuitanta-cinc.", "És el 619290385.")

    def test_mostly_single_digits(self):
        self.check("El meu NIF és el sis tres cinc sis sis set tres setze.", "El meu NIF és el 635667316.")

    def test_hyphen_joined_spelling(self):  # layer C, test-g-12: the agent read this back to the citizen as is
        self.check("En comptes d'això és Y-quatre-tres-tres-u-tres-cinc-vuit-N.", "En comptes d'això és Y4331358N.")
        self.check("Vint-i-set anys.", "27 anys.")  # a compound number keeps its hyphens

    def test_conjunction_after_dni_is_not_its_letter(self):
        self.check("El DNI u dos tres quatre cinc sis set vuit i el telèfon.", "El DNI 12345678 i el telèfon.")
        self.check("El DNI u dos tres quatre cinc sis set vuit y el teléfono.", "El DNI 12345678 y el teléfono.")

    def test_words_that_are_not_numbers(self):
        for text in ("Un moment, si us plau.", "Tinc un cotxe nou.", "Quiero una cita.", "Set de dies? No ho sé.",
                     "Deu ser això."):
            self.check(text, text)

    def test_and_between_two_small_numbers_is_not_composed(self):
        self.check("Tinc dos fills i tres nets.", "Tinc 2 fills i 3 nets.")

    def test_phone_number_is_not_given_a_letter(self):
        self.check("És el sis tres cinc nou sis set cinc quatre vuit de Sabadell.", "És el 635967548 de Sabadell.")


if __name__ == "__main__":
    unittest.main()
