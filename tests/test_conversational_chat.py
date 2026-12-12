import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gencat.engine import Engine, Session

SHOP = {"id": "21227", "kind": "tramit", "modalitats": [], "termini": {},
        "titol": "Reforma d’establiments", "que_es": "", "a_qui": ""}
PAGE = {"id": "WEB1", "kind": "pagina", "modalitats": [], "titol": "Ajuts a la rehabilitació",
        "url": "https://habitatge.gencat.cat/ca/ajuts/ajuts-rehabilitacio/", "que_es": "Obres en habitatges."}


class FakeModel:
    def __init__(self, outcome):
        self.outcome = outcome
        self.prompt = ""

    def stream(self, messages, schema, **kwargs):
        self.prompt = messages[-1]["content"]
        yield json.dumps(self.outcome)


def engine_for_test(planner, answer):
    return Engine(
        retriever=SimpleNamespace(by_id={"21227": SHOP}, search=lambda query, k: [{"id": "21227"}]),
        planner=planner, llm=answer,
    )


class ConversationalRetrievalTest(unittest.TestCase):
    def test_explicit_correction_requeries_without_rejected_record(self):
        planner = FakeModel({"query": "ajuts rehabilitació habitatge particular", "relacio": "corregeix"})
        model = FakeModel({"accio": "preguntar", "fitxa": "T1", "modalitat": "cap",
                           "pas": "informacio", "resposta": "En quin municipi és l’habitatge?"})
        engine = engine_for_test(planner, model)
        session = Session(active="21227", history=[("user", "demanar una subvencio per reformar una casa")])
        streamed = []
        with patch.object(engine, "_official_pages", return_value={"WEB1": PAGE}):
            answer = engine.turn(session, "no es un establiment, es per un particular", streamed.append)
        self.assertEqual(answer["candidates"], ["WEB1"])
        self.assertNotIn(SHOP["titol"], model.prompt)
        self.assertIn("ajuts rehabilitació habitatge particular", model.prompt)
        self.assertEqual(streamed, ["En quin municipi és l’habitatge?"])
        self.assertIsNone(answer["card"])
        self.assertIsNone(session.active)

    def test_official_page_can_be_selected_without_an_application_button(self):
        planner = FakeModel({"query": "guia oficial", "relacio": "nova"})
        model = FakeModel({"accio": "respondre", "fitxa": "T2", "modalitat": "cap",
                           "pas": "informacio", "resposta": "Pots consultar la guia oficial."})
        engine = engine_for_test(planner, model)
        with patch.object(engine, "_official_pages", return_value={"WEB1": PAGE}):
            answer = engine.turn(Session(), "On és la guia?")
        self.assertEqual(answer["card"]["url"], PAGE["url"])
        self.assertNotIn("url_tramitar", answer["card"])

    def test_answer_to_pending_question_can_return_general_guidance(self):
        planner = FakeModel({"query": "renovar carnet de biblioteca", "relacio": "continua"})

        page = {**PAGE, "titol": "Carnet de biblioteca",
                "url": "https://biblioteques.gencat.cat/ca/biblioteques/Demaneu-el-carnet-de-BibliotequesCat"}
        model = FakeModel({"accio": "preguntar", "fitxa": "cap", "pas": "informacio",
                           "resposta": "Quin document vols renovar?"})
        engine = engine_for_test(planner, model)
        session = Session(history=[("user", "Com el renovo?")], pending_question="Quin document vols renovar?")
        with patch.object(engine, "_official_pages", side_effect=[{}, {"WEB1": page}]):
            answer = engine.turn(session, "El carnet de biblioteca")
        self.assertEqual(answer["card"]["url"], page["url"])
        self.assertNotIn("url_tramitar", answer["card"])
        self.assertNotIn("012", answer["text"])
        self.assertEqual(session.pending_question, "Quin document vols renovar?")

    def test_clarification_does_not_commit_a_provisional_record(self):
        engine = engine_for_test(FakeModel({}), FakeModel({}))
        session = Session(active="21227")
        decision = {"accio": "preguntar", "fitxa": "T1", "pas": "informacio", "resposta": "Quina obra vols fer?"}
        answer = engine._resolve(session, "Ajut per reformar", decision, ["21227"], ["T1"])
        self.assertIsNone(answer["card"])
        self.assertEqual(answer["chips"], [])
        self.assertIsNone(session.active)
