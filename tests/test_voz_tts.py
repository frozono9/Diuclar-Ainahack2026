"""The call's TTS without a GPU: OmniVoice with a fake model, the cache of fixed lines, the TTS server and its client."""
import asyncio
import hashlib
import json
import os
import socket
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import httpx
import numpy as np

from gencat.voz import frases, tts
from gencat.voz.normalitzador import dir_en_veu


class FakeOmniModel:
    """OmniVoice's surface: create_voice_clone_prompt once, generate(text or [texts]) → list of float arrays.
    Each sentence lasts 0.01 s per character, so tests can tell sentences apart by length."""
    sampling_rate = 24000

    def __init__(self, delay=0.0):
        self.prompts, self.calls, self.delay = [], [], delay

    def create_voice_clone_prompt(self, ref_audio, ref_text):
        self.prompts.append((ref_audio, ref_text))
        return {"prompt": ref_text}

    def generate(self, text, voice_clone_prompt=None, language=None, **kw):
        texts = text if isinstance(text, list) else [text]
        self.calls.append({"texts": texts, "prompt": voice_clone_prompt, "language": language, **kw})
        time.sleep(self.delay)
        return [np.full(int(self.sampling_rate * 0.01 * len(t)), 0.25, dtype=np.float32) for t in texts]


class FakeVoice:
    """A gencat.voz.tts voice: 0.01 s of audio per character at `sample_rate`, recording what it was asked."""

    def __init__(self, sample_rate=24000, fail=False, batch=False):
        self.sample_rate, self.fail, self.said = sample_rate, fail, []
        if batch:
            self.say_pcm16_batch = self._batch

    def say_pcm16(self, text, language=None):
        if self.fail:
            raise ConnectionError("down")
        self.said.append((text, language))
        return b"\x01\x00" * int(self.sample_rate * 0.01 * len(text))

    def _batch(self, texts, languages):
        self.said.append(("BATCH", tuple(texts)))
        return [b"\x01\x00" * int(self.sample_rate * 0.01 * len(t)) for t in texts]


class OmniVoiceVoiceTests(unittest.TestCase):
    def voice(self, **kw):
        from gencat.voz.omnivoice import OmniVoiceVoice
        model = FakeOmniModel()
        return OmniVoiceVoice(model=model, **kw), model

    def test_the_clone_prompt_is_computed_once_at_start(self):
        v, model = self.voice(voice="F")
        for _ in range(3):
            v.say_pcm16("Bon dia.", "ca")
        self.assertEqual(len(model.prompts), 1)
        ref, text = model.prompts[0]
        self.assertTrue(ref.endswith("gencat/voz/veus/caf_09901_02143620428.wav") and os.path.exists(ref))
        self.assertEqual(text, "Al mar Mort resulta molt fàcil fer-hi el mort")
        self.assertTrue(all(c["prompt"] == {"prompt": text} for c in model.calls))

    def test_steps_language_and_16_bit_pcm_at_24_khz(self):
        v, model = self.voice(steps=16)
        pcm = v.say_pcm16("Hola.", "es")
        self.assertEqual(model.calls[0]["num_step"], 16)
        self.assertEqual(model.calls[0]["language"], "es")
        self.assertEqual(v.sample_rate, 24000)
        self.assertEqual(len(pcm), 2 * int(24000 * 0.01 * 5))
        self.assertEqual(np.frombuffer(pcm, "<i2")[0], int(0.25 * 32767))

    def test_a_batch_is_one_generate_call_and_punctuation_alone_is_silence(self):
        v, model = self.voice()
        out = v.say_pcm16_batch(["U.", "…", "Tres."], ["ca", "ca", "ca"])
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(model.calls[0]["texts"], ["U.", "Tres."])
        self.assertEqual([len(x) for x in out], [2 * 480, 0, 2 * 1200])

    def test_the_default_voice_is_the_male_one(self):
        # Nico chose M by ear on 28/11
        from gencat.voz.omnivoice import OmniVoiceVoice
        self.assertEqual(self.voice()[0].voice, "M")
        with mock.patch.dict(os.environ, {}, clear=True):
            v = OmniVoiceVoice.from_env(model=FakeOmniModel())
        self.assertTrue(v.ref_audio.endswith("cam_08967_01421517524.wav"))

    def test_voice_and_steps_from_the_environment(self):
        from gencat.voz.omnivoice import OmniVoiceVoice
        with mock.patch.dict(os.environ, {"OMNIVOICE_VOICE": "f", "OMNIVOICE_STEPS": "16"}):
            v = OmniVoiceVoice.from_env(model=FakeOmniModel())
        self.assertEqual((v.voice, v.steps), ("F", 16))
        self.assertTrue(v.ref_audio.endswith("caf_09901_02143620428.wav"))
        with self.assertRaises(ValueError):
            OmniVoiceVoice(model=FakeOmniModel(), voice="X")


class PhraseCacheTests(unittest.TestCase):
    def test_public_menu_audio_is_ready_but_never_replaces_a_changed_title(self):
        from gencat.voz.modalitats import ProcedureChoice
        rows = [{"n": 1, "titol": "Demanar el títol per primera vegada"},
                {"n": 2, "titol": "Renovar el títol (per caducitat)"},
                {"n": 3, "titol": "Demanar un certificat del títol"}]
        choice = ProcedureChoice({"modalitats": rows}, None)
        cache = tts.PhraseCache()
        cache.warm(FakeVoice(), frases.spoken())
        for line in tts.sentences(dir_en_veu(choice.question("ca"), "ca")):
            self.assertIsNotNone(cache.get(line), line)
        rows[0]["titol"] = "Demanar la còpia actualitzada"
        self.assertIsNone(cache.get(tts.sentences(dir_en_veu(choice.question("ca"), "ca"))[0]))

    def test_key_ignores_spacing_case_and_apostrophe_style(self):
        self.assertEqual(tts.key("  Perdona,  no t’he sentit BÉ. "), tts.key("perdona, no t'he sentit bé."))
        self.assertNotEqual(tts.key("Hi ets?"), tts.key("Hi ets."))  # punctuation changes the intonation

    def test_warm_stores_sentences_once_and_batches_when_it_can(self):
        cache, voice = tts.PhraseCache(), FakeVoice(batch=True)
        cache.warm(voice, [("Un moment, ho consulto.", "ca"), ("Hola. Un moment, ho consulto.", "ca")])
        self.assertEqual(len(cache), 2)
        self.assertEqual(voice.said, [("BATCH", ("Un moment, ho consulto.", "Hola."))])
        self.assertIsNotNone(cache.get("un moment,  ho consulto."))
        self.assertIsNone(cache.get("Una altra frase."))
        self.assertTrue(cache.ready.is_set())

    def test_the_backup_voice_never_fills_the_cache(self):
        cache = tts.PhraseCache()
        voice = tts.FallbackVoice(FakeVoice(fail=True), FakeVoice(sample_rate=22050))
        cache.warm(voice, ["Hola."], final=False)
        self.assertEqual(len(cache), 0)
        self.assertFalse(cache.ready.is_set())
        self.assertTrue(cache.errors)

    def test_warming_retries_until_the_remote_voice_answers(self):
        cache, voice, sleeps = tts.PhraseCache(), FakeVoice(fail=True), []

        def sleep(s):
            sleeps.append(s)
            voice.fail = len(sleeps) < 2  # up after two waits

        cache.warm_until_ready(voice, ["Hola."], retry_s=10, give_up_s=600, sleep=sleep)
        self.assertEqual(len(sleeps), 2)
        self.assertEqual(len(cache), 1)
        self.assertTrue(cache.ready.is_set())

    def test_every_fixed_line_the_call_says_is_cached(self):
        from eval.bench.orchestrator import SAFE
        from eval.bench.prompts import GREETING
        from gencat.voz import crisi, politica, teclat
        cache = tts.PhraseCache()
        cache.warm(FakeVoice(), frases.spoken())
        said = [(GREETING, "ca"), (frases.FILLER["es"], "es"), (SAFE["ca"], "ca"), (frases.NOT_UNDERSTOOD["ca"], "ca"),
                (frases.HANDOVER["es"], "es"), (teclat.OFFER_ONCE, "ca"), (frases.KEYS_AGAIN, "ca"),
                (politica.SILENCES[1][1]["ca"], "ca"), (crisi.answer("violencia", "ca"), "ca"),
                (frases.FALLBACK_SYSTEM["es"], "es"),
                ("Vols que t'enviï per missatge la informació que acabo de consultar al número d'aquesta trucada?", "ca"),
                ("¿Quieres que envíe por mensaje la información que acabo de consultar al número de prueba?", "es"),
                ("He enviat el missatge.", "ca"), ("He enviado el mensaje.", "es")]
        for text, lang in said:  # as CallProcessor.say sends them, split as the service splits them
            for s in tts.sentences(dir_en_veu(text, lang)):
                self.assertIsNotNone(cache.get(s), s)
        self.assertEqual(cache.misses, 0)

    def test_the_pipeline_says_the_lines_from_frases(self):
        import gencat.voz.agent as agent
        import gencat.voz.pipeline as p
        self.assertIs(p.HANDOVER, frases.HANDOVER)
        self.assertIs(p.NOT_UNDERSTOOD, frases.NOT_UNDERSTOOD)
        self.assertIs(agent.FILLER, frases.FILLER)
        texts = [t for t, _ in frases.spoken()]
        self.assertEqual(len(texts), len(set(frases.spoken())))


class FallbackTests(unittest.TestCase):
    def test_after_a_failure_the_primary_rests_so_a_dead_server_costs_one_timeout(self):
        now = [0.0]
        primary, backup = FakeVoice(fail=True), FakeVoice()
        v = tts.FallbackVoice(primary, backup, pause_s=15, clock=lambda: now[0])
        calls = []
        primary.say_pcm16 = lambda t, lang=None: calls.append(t) or (_ for _ in ()).throw(ConnectionError("down"))
        v.say_pcm16("U.")
        v.say_pcm16("Dos.")  # within the pause: straight to the backup
        self.assertEqual(calls, ["U."])
        now[0] = 20.0
        v.say_pcm16("Tres.")  # the pause is over: the primary is tried again
        self.assertEqual(calls, ["U.", "Tres."])
        self.assertEqual(v.fallbacks, 3)


    def test_a_failing_primary_hands_the_sentence_to_the_backup_at_the_primary_rate(self):
        backup = FakeVoice(sample_rate=22050)
        errors = []
        v = tts.FallbackVoice(FakeVoice(fail=True), backup, on_fallback=errors.append)
        pcm = v.say_pcm16("Hola.", "ca")
        self.assertEqual(backup.said, [("Hola.", "ca")])
        self.assertEqual(v.fallbacks, 1)
        self.assertEqual(len(errors), 1)
        self.assertAlmostEqual(len(pcm) / 2, 24000 * 0.05, delta=2)  # 0.05 s, now at 24 kHz


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """eval.voz.tts_server's app around a voice, on 127.0.0.1 in a thread."""

    def __init__(self, voice, **kw):
        import uvicorn

        from eval.voz import tts_server
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(uvicorn.Config(tts_server.app(voice, **kw), host="127.0.0.1", port=self.port,
                                                    log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        import httpx
        self.thread.start()
        for _ in range(100):
            try:
                httpx.get(self.url + "/health", timeout=1)
                return self
            except httpx.HTTPError:
                time.sleep(0.05)
        raise RuntimeError("server did not start")

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(5)


class TTSServerTests(unittest.TestCase):
    def test_reuses_fixed_pcm_for_the_same_vermut_model(self):
        import httpx
        from gencat.voz.vermut import load_phrase_cache

        with TemporaryDirectory() as root:
            model_path = Path(root)
            (model_path / "voices").mkdir()
            sha256 = {}
            for name in ("synthesize.py", "llm.pt", "voices/default.wav"):
                (model_path / name).write_bytes(name.encode())
                sha256[name] = hashlib.sha256(name.encode()).hexdigest()
            manifest = model_path / "fixed-vermut.json"
            manifest.write_text(json.dumps({
                "backend": "vermut", "voice": "default", "sample_rate": 24000,
                "model_revision": "3e039bec5cee8e88d850ec0dd6e8b6626ad9e5df",
                "align": False, "seed": 0, "sha256": sha256, "lines": {"Ho miro.": "AQACAA=="},
            }))
            voice = FakeVoice()
            cache = load_phrase_cache(manifest, model_path, voice.sample_rate)
            with Server(voice, backend="vermut", warm=False, cache=cache) as server:
                reply = httpx.post(server.url + "/synthesize", json={"text": "Ho miro.", "language": "ca"})
                self.assertEqual(reply.headers["x-cache"], "hit")
                self.assertEqual(reply.content, b"\x01\x00\x02\x00")
                self.assertEqual(voice.said, [])

            (model_path / "voices/default.wav").write_bytes(b"other voice")
            with self.assertRaisesRegex(ValueError, "voices/default.wav"):
                load_phrase_cache(manifest, model_path, voice.sample_rate)

    def test_fixed_lines_are_answered_from_memory_and_the_rest_synthesised(self):
        import httpx
        from gencat.voz.omnivoice import OmniVoiceVoice
        model = FakeOmniModel()
        voice = OmniVoiceVoice(model=model, steps=16)
        with Server(voice, backend="omnivoice") as s:
            health = httpx.get(s.url + "/health").json()
            self.assertEqual((health["backend"], health["steps"], health["voice"], health["sample_rate"]),
                             ("omnivoice", 16, "M", 24000))
            self.assertEqual(health["cache"]["sentences"], len({tts.key(x) for t, _ in frases.spoken()
                                                                for x in tts.sentences(t)}))
            n = len(model.calls)
            r = httpx.post(s.url + "/synthesize", json={"text": dir_en_veu(frases.FILLER["ca"], "ca")})
            self.assertEqual((r.headers["x-cache"], r.headers["x-sample-rate"]), ("hit", "24000"))
            self.assertEqual(len(model.calls), n)  # nothing generated
            self.assertGreater(len(r.content), 0)
            r = httpx.post(s.url + "/tts", json={"text": "Té tres fills."})  # the load study's contract
            self.assertEqual(r.headers["x-cache"], "miss")
            self.assertEqual(len(r.content), 2 * int(24000 * 0.01 * len("Té tres fills.")))
            self.assertEqual(model.calls[-1]["texts"], ["Té tres fills."])
            self.assertEqual(model.calls[-1]["language"], "ca")
            r = httpx.post(s.url + "/synthesize", json={"text": "Hola.", "language": "fr"})
            self.assertEqual(r.status_code, 400)

    def test_a_greeting_sent_whole_is_a_hit_sentence_by_sentence(self):
        import httpx
        from eval.bench.prompts import GREETING
        with Server(FakeVoice()) as s:
            r = httpx.post(s.url + "/tts", json={"text": dir_en_veu(GREETING, "ca")})
            self.assertEqual(r.headers["x-cache"], "hit")

    def test_concurrent_requests_share_one_generate_call(self):
        import httpx
        from gencat.voz.omnivoice import OmniVoiceVoice
        model = FakeOmniModel(delay=0.3)
        with Server(OmniVoiceVoice(model=model), warm=False) as s:
            async def go():
                async with httpx.AsyncClient(timeout=10) as c:
                    first = asyncio.create_task(c.post(s.url + "/synthesize", json={"text": "Primera frase."}))
                    await asyncio.sleep(0.1)  # the GPU is busy with the first one
                    rest = [c.post(s.url + "/synthesize", json={"text": f"Frase {i}."}) for i in range(3)]
                    return await asyncio.gather(first, *rest)
            out = asyncio.run(go())
            self.assertEqual([r.status_code for r in out], [200] * 4)
            self.assertEqual([len(c["texts"]) for c in model.calls], [1, 3])
            self.assertEqual(out[1].headers["x-batch"], "3")
            self.assertEqual(httpx.get(s.url + "/health").json()["max_batch"], 3)

    def test_a_failing_batch_is_retried_one_by_one(self):
        import httpx

        class Picky(FakeVoice):
            def _batch(self, texts, languages):
                raise RuntimeError("CUDA out of memory")

            def say_pcm16(self, text, language=None):
                if "llarga" in text:
                    raise RuntimeError("CUDA out of memory")
                return super().say_pcm16(text, language)

        voice = Picky(batch=True)
        voice.say_pcm16_batch = voice._batch
        slow = threading.Event()
        real = voice.say_pcm16

        def first_waits(text, language=None):
            if text == "Primera.":
                slow.wait(0.3)
            return real(text, language)
        voice.say_pcm16 = first_waits
        with Server(voice, warm=False) as s:
            async def go():
                async with httpx.AsyncClient(timeout=10) as c:
                    first = asyncio.create_task(c.post(s.url + "/synthesize", json={"text": "Primera."}))
                    await asyncio.sleep(0.1)
                    rest = [c.post(s.url + "/synthesize", json={"text": t}) for t in ("Bona.", "Una frase llarga.")]
                    return await asyncio.gather(first, *rest, return_exceptions=True)
            out = asyncio.run(go())
        self.assertEqual(out[0].status_code, 200)
        self.assertEqual(out[1].status_code, 200)  # batched with the bad one, still said
        self.assertEqual(out[2].status_code, 500)

    def test_live_sentences_use_the_short_timeout_and_the_cache_the_long_one(self):
        v = tts.RemoteVoice(f"http://127.0.0.1:{free_port()}", timeout=3, cache_timeout=60)
        seen = []

        class R:
            headers, content = {"x-sample-rate": "24000"}, b"\0\0"

            def raise_for_status(self):
                pass
        v.http.post = lambda url, json, timeout: seen.append(timeout) or R()
        v.say_pcm16("Hola.")
        v.say_pcm16_for_cache("Hola.")
        self.assertEqual(seen, [3, 60])

    def test_remote_voice_is_the_pipeline_client(self):
        with Server(FakeVoice(sample_rate=24000), warm=False) as s:
            v = tts.RemoteVoice(s.url)
            self.assertEqual(v.sample_rate, 24000)
            self.assertEqual(len(v.say_pcm16("Bon dia.", "ca")), 2 * int(24000 * 0.08))
            v.close()

    def test_remote_voice_converts_a_server_at_another_rate(self):
        with Server(FakeVoice(sample_rate=22050), warm=False) as s:
            v = tts.RemoteVoice(s.url)
            self.assertEqual(v.sample_rate, 22050)  # the rate it announces is the one it returns
            self.assertEqual(len(v.say_pcm16("Hola.")), 2 * int(22050 * 0.05))
        v = tts.RemoteVoice(f"http://127.0.0.1:{free_port()}")  # nothing there yet
        self.assertEqual(v.sample_rate, 24000)
        with self.assertRaises(Exception):
            v.say_pcm16("Hola.")


class ServiceTests(unittest.TestCase):
    def frames(self, service, text):
        async def go():
            return [f async for f in service.run_tts(text, "ctx")]
        return asyncio.run(go())

    def test_cached_sentences_skip_the_voice_and_audio_goes_in_200_ms_chunks(self):
        from pipecat.frames.frames import TTSAudioRawFrame
        voice, cache = FakeVoice(), tts.PhraseCache()
        cache.warm(voice, ["Un moment, ho consulto."])
        voice.said.clear()
        service = tts.make_service(voice, cache=cache, model="omnivoice")
        frames = self.frames(service, "Un moment, ho consulto. Ja ho tinc: són dos-cents euros.")
        self.assertEqual(voice.said, [("Ja ho tinc: són dos-cents euros.", "ca")])
        audio = [f for f in frames if isinstance(f, TTSAudioRawFrame)]
        self.assertTrue(audio)
        self.assertTrue(all(len(f.audio) <= 2 * 4800 for f in audio))
        self.assertEqual(sum(len(f.audio) for f in audio),
                         2 * int(24000 * 0.01 * len("Un moment, ho consulto.")) +
                         2 * int(24000 * 0.01 * len("Ja ho tinc: són dos-cents euros.")))
        self.assertEqual((cache.hits, cache.misses), (1, 1))

    def test_a_spanish_sentence_is_synthesised_as_spanish(self):
        voice = FakeVoice()
        self.frames(tts.make_service(voice), "Ahora mismo no puedo atender la consulta, pero te paso con una persona.")
        self.assertEqual(voice.said[0][1], "es")


class VermutVoiceTests(unittest.TestCase):
    def test_sentences_reuse_the_default_voice_conditioning(self):
        from gencat.voz.vermut import VermutVoice

        with TemporaryDirectory() as root:
            Path(root, "synthesize.py").write_text("""
from types import SimpleNamespace

INSTRUCT = {"normal": "read Catalan"}


class Vermut:
    sr = 24000
    default_voice = "default.wav"

    def __init__(self, path, align):
        self.references = {}
        self.encodes = []
        frontend = SimpleNamespace(frontend_zero_shot=self.condition)
        self.cosy = SimpleNamespace(frontend=frontend, add_zero_shot_spk=self.register)

    def register(self, instruct, path, speaker):
        self.references[speaker] = self.condition("", instruct, path, self.sr, "")

    def condition(self, text, instruct, path, rate, speaker):
        if speaker:
            return self.references[speaker]
        self.encodes.append((instruct, path))
        return [0.25]

    def say(self, text, seed):
        samples = self.cosy.frontend.frontend_zero_shot(text, INSTRUCT["normal"], self.default_voice, self.sr, "")
        return samples * len(text), self.sr
""")
            voice = VermutVoice(root)
            self.assertEqual(voice.say_pcm16("Hola."), b"\xff\x1f" * 5)
            self.assertEqual(voice.say_pcm16("Bon dia."), b"\xff\x1f" * 8)
            self.assertEqual(voice.model.encodes, [("read Catalan", "default.wav")])


class PipelineTTSTests(unittest.TestCase):
    def setUp(self):
        import gencat.voz.pipeline as p
        self.p = p
        p._SHARED.pop("tts", None)

    def tearDown(self):
        self.p._SHARED.pop("tts", None)

    def test_remote_demo_defaults_to_vermut_without_a_voice_substitution(self):
        with mock.patch.dict(os.environ, {"TTS_URL": ""}, clear=False):
            os.environ.pop("TTS_ENGINE", None)
            self.assertEqual(self.p.Config().tts_engine, "matxa")
        with mock.patch.dict(os.environ, {"TTS_URL": "http://127.0.0.1:18003"}):
            os.environ.pop("TTS_ENGINE", None)
            os.environ.pop("TTS_FALLBACK", None)
            self.assertEqual(self.p.Config().tts_engine, "vermut")
            self.assertFalse(self.p.Config().tts_fallback)
        with mock.patch.dict(os.environ, {"TTS_URL": "http://127.0.0.1:18003", "TTS_ENGINE": "matxa"}):
            self.assertEqual(self.p.Config().tts_engine, "matxa")

    def test_remote_omnivoice_with_its_fixed_lines_cached_at_start(self):
        with Server(FakeVoice(), warm=False) as s:
            cfg = self.p.Config(tts_url=s.url, tts_engine="omnivoice", tts_fallback=False)
            voice, cache = self.p.tts_voice(cfg)
            self.assertTrue(cache.ready.wait(10))
            self.assertIsInstance(voice.primary, tts.RemoteVoice)
            self.assertIsNone(voice.backup)
            self.assertIsNotNone(cache.get(dir_en_veu(frases.HANDOVER["ca"], "ca").split(". ")[0] + "."))
            self.assertIs(self.p.tts_voice(cfg), self.p._SHARED["tts"])  # built once for every call
            self.assertEqual(cache.errors, [])

    def test_remote_vermut_speaks_and_caches_fixed_lines(self):
        backend = FakeVoice()
        with Server(backend, backend="vermut", warm=True) as server:
            cfg = self.p.Config(tts_url=server.url, tts_engine="vermut", tts_fallback=False)
            voice, cache = self.p.tts_voice(cfg)
            self.addCleanup(voice.primary.close)
            self.assertTrue(cache.ready.wait(10))
            self.assertEqual(cache.errors, [])
            self.assertIsNotNone(cache.get(dir_en_veu(frases.FILLER["ca"], "ca")))
            sentence = "Per renovar la targeta sanitària, et puc enviar l'enllaç oficial."
            self.assertTrue(voice.say_pcm16(sentence, "ca"))
            self.assertEqual(backend.said[-1], (sentence, "ca"))

    def test_vermut_checks_the_engine_after_the_tunnel_comes_up(self):
        backend = FakeVoice()
        with Server(backend, backend="omnivoice", warm=False) as server:
            with mock.patch.object(tts.RemoteVoice, "health", return_value={}):
                remote = tts.RemoteVoice(server.url, expected_backend="vermut")
            self.addCleanup(remote.close)
            with self.assertRaisesRegex(RuntimeError, "response does not come from vermut"):
                remote.say_pcm16("Bon dia.", "ca")

    def test_vermut_reports_an_omnivoice_endpoint(self):
        with Server(FakeVoice(), backend="omnivoice", warm=False) as server:
            cfg = self.p.Config(tts_url=server.url, tts_engine="vermut", tts_fallback=False)
            with self.assertRaisesRegex(RuntimeError, "serves 'omnivoice', expected 'vermut'"):
                self.p.tts_voice(cfg)

    def test_unknown_engine(self):
        with self.assertRaises(ValueError):
            self.p.tts_voice(self.p.Config(tts_engine="piper"))


class MunicipalTTSCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_verified_render_reuses_audio_and_a_changed_arc_row_gets_new_audio(self):
        from pipecat.frames.frames import TTSAudioRawFrame
        from pipecat.tests.utils import run_test

        from gencat.voz import dades, pipeline
        from tests.test_voz_agent import FakeLLM, sse

        cfg = pipeline.Config(repte="4", tts_engine="vermut", tts_url="http://vermut.test",
                              tts_fallback=False, agent_mode="prompt")
        app = pipeline.app(cfg)
        voice = FakeVoice()
        sentence = "A Reus, el 2023, un 12,5 %."
        private_name = "Persona 612345678"
        private_sentence = f"A {private_name}, el 2023, un 12,5 %."

        async def call(client, row, place="Reus", free=None):
            reply = sse(free) if free else sse(calls=[(dades.TOOL_NAME, {"municipis": [place], "any": 2023})])
            proc = pipeline.make_call_processor(cfg, "test-municipal-cache")
            frames = []

            async def push_frame(frame, direction=None):
                frames.append(frame)

            proc.push_frame = push_frame
            await proc.http.aclose()
            async with httpx.AsyncClient(transport=httpx.MockTransport(FakeLLM([reply]))) as llm:
                proc.agent = await pipeline.open_voice_agent(cfg, llm, None, proc.on_data,
                                                             say_public=proc.say_public_answer)
                with mock.patch("gencat.waste.lookup", return_value={"resultats": [row]}) as lookup:
                    await proc.citizen_turn(f"Quina és la recollida selectiva de {place}?")
                    self.assertEqual(lookup.call_count, int(free is None))
                if free is None:
                    console = next(event["dades_municipals"] for event in proc.events if "dades_municipals" in event)
                    self.assertEqual(console["resultats"], [{"municipi": row.get("municipi", place), "any": 2023,
                                                            "percentatge": row["r_s_r_m_total"]}])
            service = pipeline.make_tts(cfg)
            down, _ = await run_test(service, frames_to_send=frames)
            audio = b"".join(frame.audio for frame in down if isinstance(frame, TTSAudioRawFrame))
            return audio, (await client.get("/health/tts")).json()["municipal_cache"]

        with mock.patch.dict(pipeline._SHARED, clear=True), mock.patch.object(tts, "RemoteVoice", return_value=voice):
            _, fixed = pipeline.tts_voice(cfg)
            self.assertTrue(await asyncio.to_thread(fixed.ready.wait, 5))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                initial = (await client.get("/health/tts")).json()["municipal_cache"]
                self.assertEqual([initial[k] for k in ("hits", "misses", "bytes", "entries")], [0, 0, 0, 0])
                row = {"municipi": "Reus", "any": 2023, "r_s_r_m_total": "12.5"}
                audio, stats = await call(client, row)
                repeated, hit = await call(client, row)
                self.assertTrue(audio)
                self.assertEqual(repeated, audio)
                self.assertGreater(stats["bytes"], 0)
                self.assertEqual([hit[k] for k in ("hits", "misses", "entries")], [2, 2, 2])
                # Both lookups finished before the acknowledgement threshold.
                self.assertEqual((fixed.hits, fixed.misses), (0, 0))
                _, after_free = await call(client, None, free=sentence)
                self.assertEqual(after_free, hit)
                self.assertEqual(sum(text == dir_en_veu(sentence) for text, _ in voice.said), 2)

                changed, updated = await call(client, {**row, "r_s_r_m_total": "95.25"})
                self.assertNotEqual(changed, audio)
                self.assertIn(dir_en_veu("A Reus, el 2023, un 95,25 %."), [text for text, _ in voice.said])
                self.assertEqual([updated[k] for k in ("hits", "misses", "entries")], [3, 3, 3])

                missing_name = {"any": 2023, "r_s_r_m_total": "12.5"}
                for _ in range(2):
                    _, after_private = await call(client, missing_name, place=private_name)
                    self.assertEqual(after_private, updated)
                self.assertEqual(sum(text == dir_en_veu(private_sentence) for text, _ in voice.said), 2)

    async def test_byte_and_entry_limits_evict_least_recently_used_audio(self):
        voice = FakeVoice()
        voice.say_pcm16 = mock.Mock(side_effect=lambda text, _: b"\x02\x00" * {"Gran.": 5, "Massa gran.": 6}.get(text, 1))
        cache = tts.MunicipalPcmCache(voice, max_entries=2, max_bytes=10)

        for line in ("U.", "Dos.", " u. ", "Tres.", "Dos."):
            self.assertEqual(cache.synthesize(line, "ca"), b"\x02\x00")
        self.assertEqual(voice.say_pcm16.call_args_list, [mock.call(line, "ca") for line in ("U.", "Dos.", "Tres.", "Dos.")])
        self.assertEqual((cache.stats()["entries"], cache.stats()["bytes"]), (2, 4))

        self.assertEqual(len(cache.synthesize("Gran.", "ca")), 10)
        self.assertEqual((cache.stats()["entries"], cache.stats()["bytes"]), (1, 10))
        for _ in range(2):
            self.assertEqual(len(cache.synthesize("Massa gran.", "ca")), 12)
        self.assertEqual((cache.stats()["entries"], cache.stats()["bytes"]), (1, 10))
        self.assertEqual(voice.say_pcm16.call_args_list[-3:], [mock.call("Gran.", "ca"),
                                                              mock.call("Massa gran.", "ca"), mock.call("Massa gran.", "ca")])

    async def test_shared_synthesis_is_scoped_to_its_language_and_voice(self):
        entered, release = threading.Event(), threading.Event()
        voice = FakeVoice()
        original = voice.say_pcm16

        def delayed(text, lang):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("synthesis did not get released")
            return original(text, lang)

        voice.say_pcm16 = delayed
        cache = tts.MunicipalPcmCache(voice)
        first = asyncio.create_task(asyncio.to_thread(cache.synthesize, "A Reus.", "ca"))
        self.assertTrue(await asyncio.to_thread(entered.wait, 5))
        second = asyncio.create_task(asyncio.to_thread(cache.synthesize, " a  reus. ", "ca"))
        try:
            async with asyncio.timeout(5):
                while not cache.stats()["coalesced"]:
                    await asyncio.sleep(0.001)
        finally:
            release.set()
        self.assertEqual(await first, await second)
        self.assertEqual(voice.said, [("A Reus.", "ca")])
        cache.synthesize("A Reus.", "es")
        self.assertEqual(voice.said[-1], ("A Reus.", "es"))
        other_voice = FakeVoice()
        tts.MunicipalPcmCache(other_voice).synthesize("A Reus.", "ca")
        self.assertEqual(other_voice.said, [("A Reus.", "ca")])

    async def test_a_fallback_or_empty_synthesis_cannot_fill_the_municipal_cache(self):
        primary, backup = FakeVoice(fail=True), FakeVoice()
        cache = tts.MunicipalPcmCache(primary)
        voice = tts.FallbackVoice(primary, backup, pause_s=0, municipal_cache=cache)
        line = "A Reus."
        self.assertTrue(voice.say_pcm16(line, "ca", verified_municipal=True))
        self.assertEqual(backup.said, [(line, "ca")])
        self.assertEqual(cache.stats()["entries"], 0)
        original = primary.say_pcm16
        primary.say_pcm16 = lambda *_: b""
        self.assertEqual(voice.say_pcm16(line, "ca", verified_municipal=True), b"")
        self.assertEqual(cache.stats()["entries"], 0)
        primary.say_pcm16, primary.fail = original, False
        self.assertTrue(voice.say_pcm16(line, "ca", verified_municipal=True))
        self.assertEqual(primary.said, [(line, "ca")])
        self.assertEqual(cache.stats()["entries"], 1)


class WhisperBeamTests(unittest.TestCase):
    def test_the_beam_is_passed_to_every_transcription(self):
        from gencat.voz.pipeline import BeamWhisper
        model = mock.Mock()
        model.transcribe.return_value = ([], None)
        BeamWhisper(model, 1).transcribe("audio", language="ca")
        model.transcribe.assert_called_once_with("audio", beam_size=1, language="ca")

    def test_defaults_beam_1_and_4_workers(self):
        import gencat.voz.pipeline as p
        cfg = p.Config()
        self.assertEqual((cfg.stt_beam, cfg.stt_workers), (1, 4))


class CargaPlanTests(unittest.TestCase):
    def test_omnivoice_and_none_modes(self):
        from eval.carga.servir import tts_plan
        self.assertEqual(tts_plan("omnivoice,none", "base"), [("omnivoice", "base-omnivoice"), ("none", "base-sintts")])
        self.assertEqual(tts_plan("matxa,none", "base"), [("matxa", "base"), ("none", "base-sintts")])
        self.assertEqual(tts_plan("omnivoice,none", "ngram"), [("none", "ngram-sintts")])
        self.assertEqual(tts_plan("omnivoice", "ngram", all_configs=True), [("omnivoice", "ngram-omnivoice")])
        with self.assertRaises(ValueError):
            tts_plan("piper", "base")

    def test_a_typo_in_the_modes_fails_before_any_server_starts(self):
        from eval.carga import servir
        with mock.patch.object(servir.Study, "run") as run, self.assertRaises(ValueError):
            servir.main(["--gpu", "h100", "--model", "m", "--asr-model", "a", "--profiles", "p", "--clips", "c",
                         "--out", "/tmp/never", "--tts-modes", "omni,none"])
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
