"""Recognize direct requests for a person before sending a phone turn to the model."""
import re

from gencat.text import fold


PERSON = r"(?:una? )?(?:persona|huma(?:na|no)?|operador[ae]?|agent[e]?|algu|alguien)"
REQUEST = re.compile(
    r"^(?:(?:si us plau|por favor|doncs|pues|si) )*"
    r"(?:(?:vull|voldria|necessito|prefereixo|m agradaria|m estimo mes|quiero|quisiera|necesito|prefiero|me gustaria) "
    r"(?:(?:parlar|hablar) (?:amb|con) |que (?:em|me) (?:passis|passi|pases|pase) (?:amb|con|a) )|"
    r"(?:(?:em|me) (?:pots|pot|podries|podria|puedes|puede|podrias) )?"
    r"(?:passa m|passar me|passar|passa|passi|pasa(?:me)?|pase(?:me)?|pasar(?:me)?|"
    r"transferir(?:me)?|transfereix(?: me)?|transfier(?:e|a)(?:me)?) (?:amb |con |a )?|"
    r"(?:puc|puedo|podria) (?:parlar|hablar) (?:amb|con) )" + PERSON + r"\b"
)


def asks_for_operator(text):
    phrase = " ".join(re.findall(r"\w+", fold(text)))
    return bool(REQUEST.match(phrase) or re.fullmatch(PERSON + r"(?: si us plau| por favor)?", phrase))
