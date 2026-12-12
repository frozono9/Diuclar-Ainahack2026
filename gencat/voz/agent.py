"""The benchmarked agent loop, made to speak as it streams.

Same model view as eval/bench/runner.py (system prompt, greeting, tools by phase, write gate, compaction, the
verificador check), so what was measured on the benchmark is what answers the phone. Two changes for voice:

- Sentences are spoken as soon as they are complete and checked, instead of after the whole answer. The check is
  the verificador's (orchestrator.problems: numbers no tool or citizen gave, eligibility claims).
- A failing sentence before anything was said this turn triggers the one regeneration the benchmark does; once
  something has been said it cannot be unsaid, so a failing sentence is only dropped (orchestrator.scrub does the
  same at the end of a benchmark turn). If nothing is left, the safe line is said.

Not Pipecat-specific: `say` is any async callable, so the loop is tested without audio.
"""
import asyncio
import json
import os
import re
import time

import httpx

from eval.bench import prompts
from eval.bench.orchestrator import SAFE, Orchestrator
from eval.bench.runner import MAX_TOOL_ROUNDS, NO_TEMPLATE_KWARGS, call_tool, openai_tools
from gencat.voz import ajuntament
from gencat.voz.consola import DERIVE_REASONS
from gencat.voz.dades import MunicipalDataSession
from gencat.voz.dialogue import Dialogue, Repairs, normalized, relevant, request_like
from gencat.voz.frases import APPLICATION_CHANNEL, FILLER, MISSATGES, REPAIRS, RETRY_FAILURE
from gencat.voz.missatges import complete_message_request, procedure_steps
from gencat.voz.modalitats import ProcedureChoice, asks_channel, asks_to_apply, channel_answer, exact_application

FILLER_DELAY = 0.8
LEAD_IN_PAUSE = float(os.environ.get("LEAD_IN_PAUSE", "0.7"))
LIST_ITEM = re.compile(r"^(?:[-*•]|\d+[.)])\s")

# a sentence ends at . ! ? … followed by space, or at a line break; "1. " opening a list item is not an end
SENTENCE_END = re.compile(r"(?<![\s\n]\d)(?<!^\d)[.!?…][ \t]+|\s*\n+\s*")
# The model's own "I did not understand": in a noisy room it repeated one such line to every fragment, then copied it
# for clear requests (live call, 12/12). The call says its own rate-limited repair instead (dialogue.Repairs).
MODEL_NOT_UNDERSTOOD = re.compile(r"\bno (?:t'?he |l'?he |te he |le he )?(?:entès|entenc|sentit|comprès|entendido|"
                                  r"entiendo|oído|comprendo)\b|expliqueu-me què necessit", re.I)
# A new request, not an answer to a menu: a noisy room can open a procedure menu the caller never asked for.
NEW_REQUEST = re.compile(r"(?:(?:hola|bon dia|doncs|pues) )*(?:vull|voldria|necessito|busco|m agradaria|quiero|"
                         r"quisiera|necesito|me gustaria)(?: \w+){2,}")
NOTE = ("[Nota interna, no la mencionis: revisa la teva última resposta: {issues}. "
        "Torna a respondre al ciutadà sense aquests problemes.]")


async def stream_sentences(client, url, body, api_key=None, *, defer_tool_text=False):
    """Yield ("sentence", text) as each one completes, ("tool_start",) at the first token of a tool call, then
    ("done", message, usage, finish_reason, model). Tool calls are reassembled."""
    if url in NO_TEMPLATE_KWARGS:
        body = {k: v for k, v in body.items() if k != "chat_template_kwargs"}
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    content, pending, calls, usage, finish_reason, model = "", "", {}, None, None, None
    deferred = []
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    async with client.stream("POST", f"{url}/chat/completions", json=body, headers=headers) as r:
        if r.status_code != 200:
            text = (await r.aread()).decode()[:300]
            if "chat_template is not supported" in text and "chat_template_kwargs" in body:
                NO_TEMPLATE_KWARGS.add(url)
                async for ev in stream_sentences(client, url, body, api_key, defer_tool_text=defer_tool_text):
                    yield ev
                return
            raise RuntimeError(f"HTTP {r.status_code}: {text}")
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            chunk = json.loads(data)
            usage = chunk.get("usage") or usage
            model = chunk.get("model") or model
            if not chunk.get("choices"):
                continue
            choice = chunk["choices"][0]
            finish_reason = choice.get("finish_reason") or finish_reason
            delta = choice.get("delta") or {}
            piece = delta.get("content") or ""
            if piece:
                content += piece
                pending += piece
                # a sentence is complete once whitespace follows its final mark ("3.5" or "664,20" are not ends)
                while m := SENTENCE_END.search(pending):
                    if s := pending[:m.start() + 1].strip():
                        if defer_tool_text:
                            deferred.append(s)
                        else:
                            yield ("sentence", s)
                    pending = pending[m.end():]
            if delta.get("tool_calls") and not calls:
                if pending.strip() and not defer_tool_text:
                    yield ("sentence", pending.strip())
                    pending = ""
                yield ("tool_start",)
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["name"] += fn.get("name") or ""
                slot["arguments"] += fn.get("arguments") or ""
    # A municipal tool round speaks from the current lookup. Its preamble may quote a previous town's data.
    if not defer_tool_text or not calls:
        for sentence in deferred:
            yield ("sentence", sentence)
        if pending.strip():
            yield ("sentence", pending.strip())
    else:
        content = ""
    tool_calls = [{"id": c["id"] or f"call_{i}", "type": "function",
                   "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}} for i, c in sorted(calls.items())]
    yield ("done", {"role": "assistant", "content": content or None, **({"tool_calls": tool_calls} if tool_calls else {})},
           usage, finish_reason, model)


class VoiceAgent:
    """One phone call. `session` is an MCP ClientSession (or anything with list_tools / call_tool)."""

    def __init__(self, client: httpx.AsyncClient, url, model, session, listing, mode="verificador",
                 max_model_len=8192, max_tokens=512, prompt=None, system_prompt=None, greeting=prompts.GREETING,
                 thinking=False, api_key=None, messages=None, render_result=None, say_rendered=None):
        self.client, self.url, self.model, self.session = client, url, model, session
        self.municipal = isinstance(session, MunicipalDataSession)
        self.dialogue = None if self.municipal else Dialogue()
        self.filler_used = False
        self.resume_after = None
        self.max_model_len, self.max_tokens = max_model_len, max_tokens
        self.thinking = thinking
        self.api_key = api_key
        self.names = {t.name for t in listing.tools}
        self.orch = Orchestrator(mode, listing, openai_tools(listing))
        # AGENT_PROMPT=v2 tries the candidate prompt (docs/benchmark.md); v1 stays the default until it passes its rule
        self.greeting = greeting
        self.messages = [{"role": "system", "content": system_prompt or prompts.agent_prompt(prompt)},
                         {"role": "assistant", "content": self.greeting}]
        self.citizen_texts = []
        self.log = []  # one record per turn, same fields as the benchmark's turns where they apply
        self.derivat = False
        self.defer_handoff = False  # the phone records the derivation after the operator takes the line
        self.on_tool = None  # called with {"fase": "inici" | "fi", ...} around each tool call (the operator console)
        self.cut = lambda: False  # the citizen cut in (gencat.voz.interrupcions): no new model call this turn
        self.said, self.current = [], None  # this turn's (history message, sentences said in it), for keep_heard
        self.call_messages = messages
        self.procedure_choice = None
        self.selected_procedure = None
        self.render_result = render_result
        self.say_rendered = say_rendered
        # Exchanges the call did not catch (noise, a model "no entenc", a failed search) stay in `messages` and the log
        # but leave the model's context: it copied its own failures to later, clear requests (call of 12/12).
        self.forgotten = []
        self.repairs = Repairs()  # the phone shares its own, so every "not understood" of the call counts together
        self._mark = None
        self.turn_starts = []  # each turn's citizen message, to find a turn's exchange in `messages`
        if messages is not None:
            self.messages[0]["content"] += (
                "\nL'enviament per missatge el gestiona la trucada. Mai afirmis que has enviat un missatge."
            )

    def support(self):
        results = []
        for message in reversed(self.messages):
            # Only current tool results can support a municipal answer.
            if self.municipal and message["role"] == "user":
                break
            if message["role"] == "tool":
                results.append(message["content"])
        return results[::-1]

    def _body(self, read_only=False):
        messages = self.messages
        # A capabilities question ends an unsuccessful search. Keep the audit trail and any
        # established procedure, but do not feed a string of failed searches back to the model.
        if self.resume_after is not None:
            for index, message in enumerate(messages):
                if message is self.resume_after:
                    messages = messages[:2] + messages[index + 1:]
                    break
        if self.forgotten:
            messages = [m for m in messages if not any(m is f for f in self.forgotten)]
        return {"model": self.model, "messages": messages,
                **({} if read_only else {"tools": self.orch.tools(), "tool_choice": "auto"}),
                "temperature": 0, "max_tokens": self.max_tokens, "chat_template_kwargs": {"enable_thinking": self.thinking}}

    async def _round(self, body, say, turn, regenerate_ok):
        """One model call. Speaks checked sentences; returns the message to keep in history."""
        spoken_before = bool(turn["text"])
        said, dropped, msg, usage = [], [], {"role": "assistant", "content": None}, None
        citizen_texts = self.citizen_texts[-1:] if self.municipal else self.citizen_texts
        events = stream_sentences(self.client, self.url, body, self.api_key, defer_tool_text=self.municipal)
        try:
            async for ev in events:
                if ev[0] == "done":
                    msg, usage = ev[1], ev[2]
                    turn.setdefault("finish_reasons", []).append(ev[3])
                    completion = (usage or {}).get("completion_tokens_details") or {}
                    turn.setdefault("generation", []).append({
                        "finish_reason": ev[3], "model": ev[4],
                        "content_chars": len(msg["content"] or ""),
                        "reasoning_tokens": completion.get("reasoning_tokens"),
                    })
                    break
                if ev[0] == "tool_start":
                    self._wait_for_tool.set()
                    continue
                sentence = ev[1]
                if sentence in FILLER.values():
                    dropped.append({"frase": sentence, "motius": ["filler"]})
                    continue
                if self.dialogue:
                    # Check before queuing audio. A single completion can alternate the same two lines
                    # all the way to max_tokens, including after a successful tool call.
                    previous = [s for _, lines in self.said for s in lines] + said
                    key = normalized(sentence)
                    repeated = key and any(normalized(s) == key for s in previous)
                    items = sum(bool(LIST_ITEM.match(s)) for s in previous)
                    # Permit short fragments split by punctuation, but bound both list length and total speech.
                    full = (len(previous) >= 5 or (items >= 3 if LIST_ITEM.match(sentence)
                            else len(previous) - items >= 3 and sum(len(s.split()) for s in previous) >= 12))
                    if repeated or full:
                        reason = "repeticio" if repeated else "limit_veu"
                        if repeated:
                            turn["repeated"] = True
                        dropped.append({"frase": sentence, "motius": [reason]})
                        turn.setdefault("finish_reasons", []).append(reason)
                        break
                if (self.dialogue and not said and not spoken_before and not turn.get("decopied")
                        and (turn["tool_calls"] or request_like(self.citizen_texts[-1]))
                        and len(normalized(sentence).split()) >= 4
                        and not re.search(r"\b(?:repet\w*|repite|torn\w* a dir)\b", normalized(self.citizen_texts[-1]))
                        and self._forget_copied(sentence)):
                    # It is copying an earlier answer of its own to a new request (call of 12/12): that exchange
                    # has left its context, so it is asked again once.
                    turn.setdefault("verificador", {}).setdefault("retallat", []).append(
                        {"frase": sentence, "motius": ["copia"]})
                    turn["decopied"] = True
                    return {"copied": True}
                if (self.dialogue and not said and self.log and not turn["tool_calls"]
                        and len(normalized(sentence).split()) >= 3
                        and (" " + normalized(sentence) + " ") in (" " + normalized(self.log[-1].get("text", "")) + " ")
                        and not re.search(r"\b(?:repet\w*|repite|torn\w* a dir|no t he sentit)\b",
                                          normalized(self.citizen_texts[-1]))):
                    dropped.append({"frase": sentence, "motius": ["repeticio"]})
                    turn["repeated"] = True
                    continue
                if (self.dialogue and not said and not spoken_before and not turn["tool_calls"]
                        and MODEL_NOT_UNDERSTOOD.search(sentence)):
                    dropped.append({"frase": sentence, "motius": ["no_entes"]})
                    turn["no_entes"] = True
                    break
                issues = self.orch.problems(sentence, self.support(), citizen_texts)
                if self.dialogue and sentence.count(",") >= 5 and len(sentence.split()) > 25:
                    issues.append("llista massa llarga per telèfon. Explica només el pas següent")
                # A noisy opening can make the model greet a guessed name again after a lookup.
                if (not self.municipal and self.orch.mode == "verificador" and not said
                        and (turn["tool_calls"] or len(self.citizen_texts) > 1)
                        and re.fullmatch(r"(?:hola|bon dia|buenos días)(?:,? [\w’-]+){0,2}[!.]?", sentence, re.I)):
                    issues.append("ja has saludat. Respon la consulta actual amb les dades disponibles")
                if issues and regenerate_ok and not spoken_before and not said:
                    return {"regenerate": issues}
                if issues:
                    dropped.append({"frase": sentence, "motius": issues})
                    continue
                if turn.get("first_sentence_ms") is None:
                    turn["first_sentence_ms"] = int(1000 * (time.monotonic() - turn["_t0"]))
                if await say(sentence) is False:  # the citizen cut in: stop reading the model
                    break
                said.append(sentence)
        finally:
            await events.aclose()  # closes the HTTP stream too when we stop early
        if usage:
            turn["tokens_in"] += usage.get("prompt_tokens", 0)
            turn["tokens_out"] += usage.get("completion_tokens", 0)
        if dropped:
            turn.setdefault("verificador", {}).setdefault("retallat", []).extend(dropped)
        if said:
            turn["text"] = (turn["text"] + " " + " ".join(said)).strip()
        # history keeps what was said, so the model does not build on a sentence the citizen never heard
        return {"msg": {**msg, "content": " ".join(said) or None} if dropped else msg, "said": said}

    async def _consult_procedure(self, args, turn, *, remember=False):
        name = "ver_tramit"
        if name not in self.names:
            return None
        call = {"id": f"voice_ver_tramit_{len(self.log)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}
        if self.on_tool:
            self.on_tool({"fase": "inici", "name": name, "args": args})
        entry, raw = await call_tool(self.session, self.names, call)
        if self.on_tool:
            self.on_tool({"fase": "fi", **entry})
        turn["tool_calls"].append(entry)
        if remember:
            self.messages.extend([{"role": "assistant", "content": None, "tool_calls": [call]},
                                  {"role": "tool", "tool_call_id": call["id"], "content": raw}])
            self.orch.on_tool(entry)
            if self.call_messages is not None:
                self.call_messages.observe(name, entry["ok"], raw)
        return json.loads(raw) if entry["ok"] else None

    async def _say_local(self, reply, say, turn):
        # A local question about a modality or a message cannot authorize a booking or application.
        self.orch.last_agent = ""
        spoken = []
        for line in [reply] if isinstance(reply, str) else reply:
            if self.cut() or await say(line) is False:
                break
            if not spoken:
                turn["first_sentence_ms"] = int(1000 * (time.monotonic() - turn["_t0"]))
            spoken.append(line)
        if spoken:
            text = " ".join(spoken)
            turn["text"] = (turn["text"] + " " + text).strip()
            msg = {"role": "assistant", "content": text}
            self.messages.append(msg)
            self.said.append((msg, spoken))
        elif self.call_messages is not None:
            self.call_messages.pending = None
        return self._finish_turn(turn)

    def _forget_copied(self, sentence):
        """Earlier turns whose answer contains this sentence leave the model's context. True if there were any."""
        key, found = normalized(sentence), False
        starts = [next((i for i, m in enumerate(self.messages) if m is start), None) for start in self.turn_starts]
        for start, end in zip(starts, starts[1:]):
            if start is None or end is None or any(self.messages[start] is f for f in self.forgotten):
                continue
            exchange = self.messages[start:end]
            if any(m["role"] == "assistant" and m.get("content") and key in normalized(m["content"]) for m in exchange):
                self.forgotten.extend(exchange)
                found = True
        return found

    async def _lead_in(self, say, turn, idioma, key=None, pause=LEAD_IN_PAUSE):
        """A short line before an answer that needs no model («Ho miro.», «Un moment.»…) and a breath after it, so
        it does not come back instantly. Once per turn, and not if the filler was already said."""
        if turn.get("filler_said") or turn.get("lead_in") or self.cut():
            return
        turn["lead_in"] = True
        line = FILLER.get(idioma, FILLER["ca"]) if key is None else REPAIRS[idioma][key]
        if await say(line) is not False and pause:
            await asyncio.sleep(pause)

    async def _town_hall_link(self, citizen_text, idioma, say, turn):
        """«Em pots passar el link de l'ajuntament de Sant Just?»: the procedure's page on the town hall's seu-e.cat,
        offered by message (voz.ajuntament, open data). None when the turn is not that or no town is named."""
        said = normalized(citizen_text)
        last = normalized(self.log[-1]["text"]) if self.log else ""
        if not (ajuntament.asks_link(citizen_text) or ajuntament.LINK.search(said) and "ajuntament" in last):
            return None
        texts = [citizen_text, *[t for t in reversed(self.citizen_texts) if t != citizen_text]]
        await self._lead_in(say, turn, idioma, "wait")
        try:
            found = await asyncio.wait_for(asyncio.to_thread(ajuntament.resolve, texts), 8)
        except Exception:  # noqa: BLE001 - seu-e.cat slow or down: the model answers as before
            found = None
        if not found:
            return None
        turn["ajuntament"] = {"municipi": found["ajuntament"].get("municipi"), "url": found["url"]}
        return await self.call_messages.offer_text(ajuntament.question(found, idioma), ajuntament.message(found), idioma)

    def forget_turn(self):
        """This turn's exchange leaves the model's context (it stays in `messages` and the log)."""
        if self._mark is not None:
            self.forgotten.extend(self.messages[self._mark:])

    async def _noise_turn(self, turn, reason, idioma, say, first=None):
        """A turn the call did not catch: at most a rate-limited repair (dialogue.Repairs), nothing the model
        sees later, and no failure towards the operator (CallProcessor.turn_failure)."""
        turn["soroll"] = reason
        line = self.repairs.next(idioma, first)
        result = await self._say_local([line] if line else [], say, turn)
        self.forget_turn()
        return result

    async def turn(self, citizen_text, say, idioma="ca"):
        """Answer one citizen turn. `say(sentence)` is awaited for each sentence, in order."""
        self._wait_for_tool = asyncio.Event()
        answered = False

        async def speak(line):
            nonlocal answered
            answered = True
            return await say(line)

        async def acknowledge():
            await asyncio.sleep(FILLER_DELAY)
            await self._wait_for_tool.wait()
            if not answered and not self.cut() and not self.filler_used:
                self.filler_used = True
                self.current["filler_said"] = True
                await say(FILLER.get(idioma, FILLER["ca"]))

        timer = None if self.filler_used else asyncio.create_task(acknowledge())
        try:
            return await self._answer(citizen_text, speak, idioma)
        finally:
            if timer:
                timer.cancel()
                await asyncio.gather(timer, return_exceptions=True)

    async def _answer(self, citizen_text, say, idioma):
        turn = {"role": "agent", "text": "", "tool_calls": [], "rounds": 0, "tokens_in": 0, "tokens_out": 0,
                "_t0": time.monotonic(), "idioma": idioma}
        self.orch.on_citizen(citizen_text)
        self.citizen_texts.append(citizen_text)
        self._mark = len(self.messages)
        self.messages.append({"role": "user", "content": citizen_text or "..."})
        self.turn_starts.append(self.messages[-1])
        if self.municipal:
            self.session.start_turn(citizen_text)
        regenerate_ok = self.orch.mode == "verificador"
        self.said, self.current = [], turn
        read_only = False
        if self.call_messages is not None:
            self.call_messages.before_send = lambda: self._lead_in(say, turn, idioma, "sending")
        if self.selected_procedure and not self.procedure_choice:
            choice, number, data = self.selected_procedure
            # Repeated ASR finals are not new instructions to start collecting form fields.
            if choice.select(citizen_text, explicit_only=True) == number:
                if self.call_messages:
                    self.call_messages.pending = None
                title = next(row["titol"] for row in choice.public_result["modalitats"] if row["n"] == number)
                reply = ("Has elegido " if idioma == "es" else "Has triat ") + title.split(" (")[0] + "."
                if self.log[-1]["text"] == reply:
                    reply = MISSATGES[idioma]["modality_cancelled"]
                return await self._say_local(reply, say, turn)
            if asks_channel(citizen_text) and (channel := channel_answer(data, idioma)):
                if self.call_messages:
                    self.call_messages.pending = None
                return await self._say_local(channel, say, turn)
            if (self.call_messages and normalized(citizen_text) in {"clar", "claro", "si", "d acord", "vale"}
                    and self.log[-1]["text"].endswith(REPAIRS[idioma]["offer"])):
                # This is an invitation to ask for consent. Only a later answer can authorize delivery.
                reply = await self.call_messages.offer(idioma)
                return await self._say_local(reply, say, turn)
        if (self.procedure_choice and NEW_REQUEST.fullmatch(normalized(citizen_text))
                and not complete_message_request(citizen_text) and self.procedure_choice.select(citizen_text) is None):
            self.procedure_choice = None  # a new request leaves the menu
        if choice := self.procedure_choice:
            self.orch.last_agent = ""
            lines = MISSATGES.get(idioma, MISSATGES["ca"])
            if re.fullmatch(r"(?:no|cancel·?la|cancela)[.!?]*", citizen_text.strip().lower()):
                self.procedure_choice = None
                return await self._say_local(lines["modality_cancelled"], say, turn)
            if complete_message_request(citizen_text):
                choice.send_request = citizen_text
                return await self._say_local(choice.question(idioma), say, turn)
            modality = choice.select(citizen_text)
            if modality is None:
                if re.search(r"\b(?:repet\w*|repite|torn\w* a dir)\b", normalized(citizen_text)):
                    return await self._say_local(choice.question(idioma), say, turn)
                turn["recovery"] = "errors_reconeixement"
                return await self._say_local(choice.retry(idioma), say, turn)
            self.procedure_choice = None
            args = choice.args(modality, idioma)
            if not choice.send_request:
                await self._lead_in(say, turn, idioma, "wait")
            data = await self._consult_procedure(args, turn, remember=True)
            if data is None:
                return await self._say_local(SAFE.get(idioma, SAFE["ca"]), say, turn)
            self.selected_procedure = (choice, modality, data)
            if choice.send_request:
                if self.call_messages is None:
                    reply = lines["unavailable"]
                else:
                    reply = await self.call_messages.reply(choice.send_request, idioma)
                return await self._say_local(reply, say, turn)
            if choice.overview and (channel := channel_answer(data, idioma)):
                reply = [channel]
                if self.call_messages and self.call_messages.phone:
                    # The consent question itself, so one «sí» sends the link (missatges.CallMessages.reply).
                    question = await self.call_messages.offer(idioma)
                    reply.append(question if self.call_messages.pending else REPAIRS[idioma]["offer"])
                return await self._say_local(reply, say, turn)
            if args["camps"] in (["passos"], "passos"):
                steps = [(detail or title).rstrip(". ") + "." for _, title, detail in procedure_steps(data)]
                channels = data.get("canals") or []
                if steps and len(channels) == 1 and (channel := APPLICATION_CHANNEL.get(channels[0].get("canal"))):
                    steps.insert(0, channel.get(idioma, channel["ca"]))
                return await self._say_local(steps or lines["no_steps"], say, turn)
            read_only = True
        elif self.call_messages is not None:
            if (town_hall := await self._town_hall_link(citizen_text, idioma, say, turn)) is not None:
                return await self._say_local(town_hall, say, turn)

            async def fetch_steps(args):
                return await self._consult_procedure(args, turn)

            reply = await self.call_messages.reply(citizen_text, idioma, fetch_steps=fetch_steps)
            if reply is not None:
                return await self._say_local(reply, say, turn)
        elif complete_message_request(citizen_text):
            lines = MISSATGES.get(idioma, MISSATGES["ca"])
            return await self._say_local(lines["unavailable"], say, turn)
        if not read_only:
            self.selected_procedure = None
        if self.dialogue and not read_only:
            reply = self.dialogue.reply(citizen_text, idioma, turn)
            if turn.get("traspas"):  # yes to «Vols que et passi amb una persona?»: CallProcessor asks for one
                return await self._say_local(reply, say, turn) if reply else self._finish_turn(turn)
            if reply and turn.get("soroll"):
                return await self._noise_turn(turn, turn["soroll"], idioma, say, reply)
            if reply:
                if turn.get("transport") and self.call_messages is not None:
                    self.call_messages.remember_transport()
                    if self.call_messages.phone and turn.get("offer_link"):
                        reply = [reply, REPAIRS[idioma]["offer"]]
                result = await self._say_local(reply, say, turn)
                if turn.get("capabilities") and not any(
                        tool.get("ok") and tool["name"] != "buscar_tramit" for prev in self.log
                        for tool in prev["tool_calls"]):
                    self.resume_after = self.messages[-1]
                    self.dialogue.empty_query = None
                return result
        for _ in range(MAX_TOOL_ROUNDS + 1):
            if self.cut():  # tools already called have finished; nothing more is asked of the model
                break
            self.orch.compact(self.messages, self.max_model_len)
            body = self._body(read_only)
            for level in (1, 2, None):
                try:
                    out = await self._round(body, say, turn, regenerate_ok)
                    break
                except RuntimeError as e:
                    if level is None or self.orch.mode == "prompt" or "maximum context length" not in str(e):
                        raise
                    self.orch.compact(self.messages, self.max_model_len, level=level)
                    body = self._body(read_only)
            turn["rounds"] += 1
            if out.get("copied"):
                body = self._body(read_only)
                out = await self._round(body, say, turn, regenerate_ok)
                turn["rounds"] += 1
            if "regenerate" in out:
                regenerate_ok = False
                turn["verificador"] = {"motius": out["regenerate"]}
                note = {"role": "user", "content": NOTE.format(issues="; ".join(out["regenerate"]))}
                out = await self._round({**body, "messages": body["messages"] + [note]}, say, turn,
                                        regenerate_ok=False)
                turn["rounds"] += 1
                out["msg"].pop("tool_calls", None)  # the benchmark keeps only the text of a regenerated answer
            msg = out["msg"]
            if read_only:
                msg.pop("tool_calls", None)
            if not msg.get("tool_calls"):
                if self.cut():  # the stream was left mid-answer: history has what was said, nothing else
                    msg = {"role": "assistant", "content": " ".join(out["said"]) or None}
                    if msg["content"]:
                        self.messages.append(msg)
                        self.said.append((msg, out["said"]))
                    break
                if not turn["text"] and turn.get("no_entes"):
                    if request_like(citizen_text):  # a request it could not follow still counts as a failure
                        turn["recovery"] = "errors_reconeixement"
                        result = await self._say_local(self.repairs.next(idioma) or REPAIRS[idioma]["clarify"],
                                                       say, turn)
                        self.forget_turn()
                        return result
                    return await self._noise_turn(turn, "no_entes", idioma, say)
                if not turn["text"] and turn.get("repeated"):
                    turn["recovery"] = "errors_reconeixement"
                    reply = REPAIRS[idioma]["clarify"]
                    return await self._say_local(reply, say, turn)
                self.messages.append(msg)
                self.said.append((msg, out["said"]))
                if not turn["text"]:
                    turn["text"] = SAFE.get(idioma, SAFE["ca"])
                    self.messages[-1] = {"role": "assistant", "content": turn["text"]}
                    self.said[-1] = (self.messages[-1], [turn["text"]])
                    await say(turn["text"])
                break
            for call in msg["tool_calls"]:  # a call cut mid-JSON keeps "{}" in history (see runner.agent_turn)
                try:
                    json.loads(call["function"]["arguments"] or "{}")
                except ValueError:
                    call["raw_arguments"] = call["function"]["arguments"]
            self.messages.append({**msg, "tool_calls": [
                {k: v for k, v in c.items() if k != "raw_arguments"}
                | ({"function": {**c["function"], "arguments": "{}"}} if "raw_arguments" in c else {})
                for c in msg["tool_calls"]]})
            self.said.append((self.messages[-1], out["said"]))
            self._wait_for_tool.set()
            for call in msg["tool_calls"]:
                if "raw_arguments" in call:
                    call = {**call, "function": {**call["function"], "arguments": call.pop("raw_arguments")}}
                try:
                    args = json.loads(call["function"]["arguments"] or "{}")
                except ValueError:
                    args = None
                name = call["function"]["name"]
                if self.on_tool:
                    self.on_tool({"fase": "inici", "name": name, "args": args})
                blocked = self.orch.gate(name, args if isinstance(args, dict) else None)
                query = ""
                if (self.dialogue and name == "buscar_tramit" and isinstance(args, dict)
                        and isinstance(args.get("q"), str) and len(msg["tool_calls"]) == 1):
                    query = normalized(args["q"])
                if query and query == self.dialogue.empty_query:
                    entry = {"name": name, "args": args, "ok": True, "reused_empty": True}
                    text = '{"resultats":[]}'
                elif self.procedure_choice:
                    entry = {"name": name, "args": args, "ok": False, "error_code": "BLOCAT_ORQUESTRADOR"}
                    text = "Pendent que la persona triï la modalitat."
                elif blocked:
                    entry, text = {"name": name, "args": args, "ok": False,
                                   "error_code": "BLOCAT_ORQUESTRADOR"}, blocked
                elif turn.get("traspas"):
                    entry = {"name": name, "args": args, "ok": False, "error_code": "TRASPAS_PENDENT"}
                    text = "Pendent que una persona agafi la trucada."
                elif self.defer_handoff and name == "derivar_a_huma" and name in self.names:
                    args = args if isinstance(args, dict) else {}
                    reason, summary = args.get("motiu"), args.get("resum")
                    if isinstance(reason, str) and reason in DERIVE_REASONS and isinstance(summary, str) and summary.strip():
                        turn["traspas"] = {"motiu": reason, "resum": summary.strip()[:300]}
                        entry, text = {"name": name, "args": args, "pendent": True}, "Pendent d'un operador."
                    else:
                        entry = {"name": name, "args": args, "ok": False, "error_code": "ARGS_INVALIDS"}
                        text = "ARGS_INVALIDS: indica el motiu i el resum de la derivació."
                else:
                    if name == "buscar_tramit":
                        try:
                            entry, text = await asyncio.wait_for(call_tool(self.session, self.names, call), 2.5)
                        except TimeoutError:
                            entry = {"name": name, "args": args, "ok": False, "error_code": "TIMEOUT"}
                            text = "El cercador no ha respost a temps."
                    else:
                        entry, text = await call_tool(self.session, self.names, call)
                choice = None
                if name == "ver_tramit" and entry.get("ok"):
                    choice = ProcedureChoice.from_result(args, text)
                if choice:
                    # The phone MCP also returns the curated default to older clients. Keep only the choices in voice.
                    if (re.search(r"\b(?:passos|pasos)\b", citizen_text, re.I)
                            and not re.search(r"\b(?:requisit\w*|document\w*|formulari\w*|tax\w*|tasa\w*|termini\w*|plazo\w*)\b",
                                              citizen_text, re.I)):
                        choice.camps = ["passos"]
                    self.procedure_choice = choice
                    text = json.dumps(choice.public_result, ensure_ascii=False)
                    entry["result_excerpt"] = text[:300]
                    if self.call_messages is not None:
                        self.call_messages.latest = None
                else:
                    self.orch.on_tool(entry)
                if self.call_messages is not None and not self.procedure_choice:
                    self.call_messages.observe(entry["name"], entry.get("ok"), text)
                if self.on_tool:
                    self.on_tool({"fase": "fi", **entry})
                turn["tool_calls"].append(entry)
                self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
                if entry["name"] == "derivar_a_huma" and entry.get("ok"):
                    self.derivat = True
            if query and entry.get("error_code") == "TIMEOUT":
                return await self._say_local(RETRY_FAILURE[idioma], say, turn)
            if query and entry.get("ok"):
                try:
                    result = json.loads(text)
                except ValueError:
                    result = None
                if (isinstance(result, dict) and result.get("resultats") and not result.get("altra_administracio")
                        and request_like(citizen_text) and not relevant(query, citizen_text, result["resultats"])):
                    result = {**result, "resultats": []}  # only the nearest neighbours of something not in the catalogue
                if isinstance(result, dict) and result.get("resultats") == [] and not result.get("altra_administracio"):
                    if query != self.dialogue.empty_query and not request_like(citizen_text) and not turn["text"]:
                        # Nothing found for words that do not ask for anything: noise searched as a name.
                        self.dialogue.empty_query = query
                        return await self._noise_turn(turn, "cerca_buida", idioma, say)
                    await self._lead_in(say, turn, idioma)
                    result = await self._say_local(self.dialogue.missing(query, idioma, turn), say, turn)
                    self.forget_turn()
                    return result
                self.dialogue.empty_query = None
                if isinstance(result, dict) and not self.cut() and not turn["text"]:
                    procedure = exact_application(result.get("resultats") or [], citizen_text)
                    if procedure:
                        lookup = {"id": procedure, "idioma": idioma}
                        data = await self._consult_procedure(lookup, turn, remember=True)
                        if data:
                            self.procedure_choice = ProcedureChoice.from_result(lookup, json.dumps(data))
                            if not self.procedure_choice and (channel := channel_answer(data, idioma)):
                                return await self._say_local(channel, say, turn)
            if self.procedure_choice and not turn.get("traspas"):
                self.procedure_choice.overview = asks_to_apply(citizen_text) or asks_channel(citizen_text)
                return await self._say_local(self.procedure_choice.question(idioma), say, turn)
            if (self.dialogue and len(msg["tool_calls"]) == 1 and name == "ver_tramit" and entry.get("ok")
                    and not turn.get("traspas") and (args.get("camps") == ["canals"] or asks_channel(citizen_text))):
                if channel := channel_answer(json.loads(text), idioma):
                    return await self._say_local(channel, say, turn)
            if turn.get("traspas"):
                break
            if self.render_result and len(msg["tool_calls"]) == 1 and not turn["text"] and not self.cut():
                lines = self.render_result(entry, text, citizen_text, idioma)
                if lines:
                    say_line = self.say_rendered(text, say) if self.say_rendered else say
                    spoken = []
                    for line in lines:
                        if self.cut() or await say_line(line) is False:
                            break
                        if not spoken:
                            turn["first_sentence_ms"] = int(1000 * (time.monotonic() - turn["_t0"]))
                        spoken.append(line)
                    if spoken:
                        turn["text"] = " ".join(spoken)
                        reply = {"role": "assistant", "content": turn["text"]}
                        self.messages.append(reply)
                        self.said.append((reply, spoken))
                    break
        if not read_only:
            self.orch.on_agent_text(turn["text"])
        return self._finish_turn(turn)

    def _finish_turn(self, turn):
        turn["total_ms"] = int(1000 * (time.monotonic() - turn.pop("_t0")))
        turn.pop("idioma", None)
        if turn["text"] and not turn.get("soroll") and not turn.get("recovery"):
            self.repairs.understood()
        self.log.append(turn)
        return turn

    def finish_interrupted_tools(self):
        """Close unanswered tool calls in history so Digui can resume after the operator disconnects."""
        answered = set()
        for message in reversed(self.messages):
            if message["role"] == "tool":
                answered.add(message["tool_call_id"])
                continue
            for call in message.get("tool_calls") or []:
                if call["id"] not in answered:
                    self.messages.append({
                        "role": "tool", "tool_call_id": call["id"],
                        "content": "Resultat no confirmat. Comprova l'estat abans de repetir l'operació.",
                    })
            break

    def keep_heard(self, n):
        """The citizen cut in: history keeps the first `n` sentences said this turn (the ones the line had at least
        started to play), and the turn's text says only those. Idempotent: call it again when the turn ends."""
        left = n
        for msg, said in self.said:
            k = min(len(said), left)
            left -= k
            if k < len(said):
                msg["content"] = " ".join(said[:k]) or None
        gone = [m for m, _ in self.said if not m.get("content") and not m.get("tool_calls")]
        self.messages[:] = [m for m in self.messages if not any(m is g for g in gone)]
        if self.current is not None:
            self.current["text"] = " ".join([s for _, said in self.said for s in said][:n])
            self.current["interromput"] = True
