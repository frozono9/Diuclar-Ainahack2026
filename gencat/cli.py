"""Talk to the assistant in the terminal: python -m gencat.cli [--debug]"""
import argparse
import json
import sys

from .engine import Engine, Session


def show_card(card):
    if not card:
        return
    print(f"  ▸ {card['titol']}" + (f" — {card['modalitat']}" if card.get("modalitat") and card["modalitat"] != card["titol"] else ""))
    if card.get("administracio"):
        print(f"    Administració: {card['administracio']}")
    for key in ("url_tramitar", "url_estat", "url"):
        if card.get(key):
            print(f"    {key.replace('_', ' ')}: {card[key]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--mcp", action="store_true", help="Consulta els serveis públics amb Salamandra i MCP")
    args = parser.parse_args()
    if args.mcp:
        import asyncio
        from .mcp_chat import chat
        asyncio.run(chat(args.debug))
        return
    print("Carregant…", file=sys.stderr)
    engine = Engine()
    engine.llm.warm()
    session = Session()
    print("Hola! Sóc l'assistent de tràmits de la Generalitat. En què et puc ajudar? (línia buida per sortir)")
    while True:
        try:
            message = input("\nTu> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not message:
            break
        print("Assistent> ", end="", flush=True)
        result = engine.turn(session, message, on_text=lambda t: print(t, end="", flush=True))
        if result["text"] != result.get("streamed", result["text"]):
            print(f"\n  [corregit] {result['text']}", end="")
        print()
        show_card(result["card"])
        for chip in result.get("chips", []):
            print(f"    · {chip}")
        t = result["timings"]
        print(f"  ({result['accio']} · {t.get('first_sentence_ms')} ms primera frase · {t['total_ms']} ms total)")
        if args.debug:
            print(json.dumps({k: result.get(k) for k in ("raw", "candidates", "retrieval", "prompt_chars")},
                             ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
