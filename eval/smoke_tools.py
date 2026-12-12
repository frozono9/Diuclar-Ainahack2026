"""Tool-call smoke test for one vLLM candidate (run by mn5/bench.sbatch; stdlib only).

Checks that the server's tool parser turns the model's output into OpenAI `tool_calls`
with valid JSON arguments, and that the model can read a tool result back.
Environment: CANDIDATE_URL, CANDIDATE_MODEL, OUT (JSONL path); optional SIM_URL, SIM_MODEL.
"""
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

TOOLS = [
    {"type": "function", "function": {
        "name": "buscar_tramit",
        "description": "Cerca tràmits de la Generalitat de Catalunya per paraules clau.",
        "parameters": {"type": "object", "properties": {
            "consulta": {"type": "string", "description": "Paraules clau del tràmit"}},
            "required": ["consulta"]}}},
    {"type": "function", "function": {
        "name": "reservar_cita",
        "description": "Reserva una cita prèvia. Només amb la confirmació explícita del ciutadà.",
        "parameters": {"type": "object", "properties": {
            "tramit_id": {"type": "string"},
            "data": {"type": "string", "description": "AAAA-MM-DD"},
            "hora": {"type": "string", "description": "HH:MM"},
            "confirmat": {"type": "boolean"}},
            "required": ["tramit_id", "data", "hora", "confirmat"]}}},
]
SYSTEM = ("Ets l'assistent telefònic de la Generalitat de Catalunya. Respon en l'idioma del ciutadà, "
          "amb frases curtes. Fes servir les eines per consultar tràmits; no inventis dades.")
TOOL_RESULT = json.dumps({"resultats": [{"id": "rgc", "titol": "Renda garantida de ciutadania",
                                          "documents": ["DNI o NIE", "Certificat d'empadronament",
                                                        "Declaració de la renda"]}]}, ensure_ascii=False)
CASES = [
    {"id": "ca_cerca", "expect": "buscar_tramit", "messages": [
        {"role": "user", "content": "Hola, quins documents necessito per demanar la renda garantida de ciutadania?"}]},
    {"id": "es_cerca", "expect": "buscar_tramit", "messages": [
        {"role": "user", "content": "Buenas, quiero saber cómo se pide el título de familia numerosa."}]},
    {"id": "ca_resultat", "expect": None, "messages": [
        {"role": "user", "content": "Quins documents necessito per a la renda garantida?"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": {
            "name": "buscar_tramit", "arguments": json.dumps({"consulta": "renda garantida de ciutadania"})}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": TOOL_RESULT}]},
]
LEAKS = ("<tool_call>", "</tool_call>", "[TOOL_CALLS]", "<function=", "<|python_tag|>")


def chat(url, body):
    req = urllib.request.Request(url + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t = time.monotonic()
    with urllib.request.urlopen(req, timeout=300) as r:
        out = json.load(r)
    return out, time.monotonic() - t


def check(case, msg):
    calls = msg.get("tool_calls") or []
    content = msg.get("content") or ""
    names, bad_args = [], 0
    for c in calls:
        names.append(c["function"]["name"])
        try:
            json.loads(c["function"]["arguments"])
        except (ValueError, TypeError):
            bad_args += 1
    leaked = any(s in content for s in LEAKS)
    if case["expect"]:
        ok = case["expect"] in names and not bad_args and not leaked
    else:
        ok = not calls and bool(content.strip()) and not leaked and "DNI" in content
    return {"ok": ok, "tool_names": names, "bad_args": bad_args, "leaked_markup": leaked, "content": content[:500]}


def main():
    url, model, out = os.environ["CANDIDATE_URL"], os.environ["CANDIDATE_MODEL"], pathlib.Path(os.environ["OUT"])
    rows = []
    for case in CASES:
        body = {"model": model, "temperature": 0, "max_tokens": 400, "tools": TOOLS,
                "messages": [{"role": "system", "content": SYSTEM}] + case["messages"],
                "chat_template_kwargs": {"enable_thinking": False}}
        try:
            try:
                resp, secs = chat(url, body)
            except urllib.error.HTTPError as e:  # vLLM's Mistral tokenizer rejects chat_template_kwargs
                if e.code != 400:
                    raise
                body.pop("chat_template_kwargs", None)
                resp, secs = chat(url, body)
            row = {"case": case["id"], "secs": round(secs, 2), **check(case, resp["choices"][0]["message"]),
                   "usage": resp.get("usage")}
        except Exception as e:  # report and keep going: one broken case must not hide the others
            row = {"case": case["id"], "ok": False, "error": repr(e)[:500]}
        rows.append({"model": model, **row})
    sim = os.environ.get("SIM_URL")
    sim_file = out.parent / "sim.jsonl"
    if sim and not sim_file.exists():
        body = {"model": os.environ.get("SIM_MODEL", "sim"), "temperature": 0.7, "max_tokens": 200, "messages": [
            {"role": "system", "content": "Fes de ciutadà que truca a la Generalitat. Parles només en català, "
             "frases curtes. Vols saber quins documents calen per a la renda garantida. No diguis que ets una IA."},
            {"role": "user", "content": "Generalitat de Catalunya, bon dia. En què el puc ajudar?"}],
            "chat_template_kwargs": {"enable_thinking": False}}
        try:
            resp, secs = chat(sim, body)
            sim_row = {"secs": round(secs, 2), "content": resp["choices"][0]["message"]["content"]}
        except Exception as e:
            sim_row = {"error": repr(e)[:500]}
        sim_file.write_text(json.dumps(sim_row, ensure_ascii=False) + "\n")
        print("sim:", json.dumps(sim_row, ensure_ascii=False))
    with out.open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    passed = sum(r["ok"] for r in rows)
    print(f"{model}: {passed}/{len(rows)} ok", *(f"{r['case']}={'ok' if r['ok'] else 'FAIL'}" for r in rows))
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
