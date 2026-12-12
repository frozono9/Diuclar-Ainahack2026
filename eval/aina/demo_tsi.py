"""Rehearse the lost health card scene with the real 012 catalogue and a local message receiver."""
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from eval.aina.demo_scenes import recording_bridge
from gencat import telefon_mcp
from gencat.voz import pipeline
from gencat.voz.missatges import BlueBubbles, CallMessages


async def rehearse(output, use_aina):
    server, posts = recording_bridge()
    turns = []
    try:
        async with telefon_mcp.running_server() as base, httpx.AsyncClient(timeout=90) as client:
            cfg = pipeline.Config(repte="012", mcp_url=base)
            if use_aina:
                from gencat.aina_api import API_KEY, BASE_URL
                cfg.llm_model, cfg.llm_url, cfg.llm_api_key = "prelude-9b", BASE_URL, API_KEY
                cfg.agent_thinking, cfg.agent_max_tokens = True, 4096
            conn = pipeline.procedure_connection(cfg, "rehearsal-tsi")
            try:
                with TemporaryDirectory() as tmp:
                    bridge = BlueBubbles(f"http://127.0.0.1:{server.server_port}", "fixture", Path(tmp) / "ledger")
                    messages = CallMessages(bridge, client, "rehearsal-tsi", "+12025550123", demo=True)
                    agent = await pipeline.open_voice_agent(cfg, client, conn, messages=messages)

                    async def ask(text):
                        spoken = []
                        async def say(sentence):
                            spoken.append(sentence)
                        result = await agent.turn(text, say)
                        turns.append({"input": text, "spoken": spoken, "messages_sent": len(posts),
                                      "tools": [{"name": t["name"], "args": t["args"]}
                                                for t in result.get("tool_calls", [])]})

                    await ask("He perdut la targeta sanitària individual. Quins passos he de seguir per demanar-ne una altra?")
                    if agent.procedure_choice:
                        await ask("La segona.")
                    await ask("Envia'm els passos per missatge.")
                    if agent.procedure_choice:
                        await ask("La segona.")
                    await ask("Sí, si us plau.")
            finally:
                await conn.close()
    finally:
        server.shutdown()
        server.server_close()
    sent = [p["message"] for p in posts]
    spoken_steps = " ".join(s for t in turns for s in t["spoken"]).lower()
    ok = ("centre d'atenció primària" in spoken_steps.replace("’", "'")
          and not any(phrase in spoken_steps for phrase in ("com et dius", "el teu nom", "necessito el teu domicili",
                                                             "saber el teu domicili", "el teu número de telèfon"))
          and all(t["messages_sent"] == 0 for t in turns[:-1]) and len(sent) == 1
          and "1. Sol·licitar una reedició de la targeta" in sent[0] and "https://" in sent[0]
          and "centre d’atenció primària" in sent[0].replace("'", "’") and "primera TSI" not in sent[0])
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_text(json.dumps({"model": cfg.llm_model, "transport": "text, loopback message receiver",
                                  "passed": ok, "turns": turns, "messages": sent}, indent=2, ensure_ascii=False) + "\n")
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--aina-prelude", action="store_true")
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(rehearse(args.out, args.aina_prelude)) else 1)
