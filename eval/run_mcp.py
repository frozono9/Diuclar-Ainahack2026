"""Audit the MCP over stdio using the official client and real catalogue.

Run with uv run --locked python eval/run_mcp.py --full for every record and variant.
"""
import argparse
import asyncio
import json
import os
import sys
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent


def read_json(path):
    return json.loads(path.read_text())


async def audit(session, cases, catalog, full):
    await session.initialize()
    tools = await session.list_tools()
    records = {f["id"]: f for f in catalog["fitxes"] if f["kind"] == "tramit"}
    report = {"snapshot": catalog["snapshot"], "tools": [tool.name for tool in tools.tools]}

    async def call(name, **arguments):
        result = await session.call_tool(name, arguments)
        if result.isError or result.structuredContent is None:
            return {"error": " ".join(getattr(block, "text", "") for block in result.content)}
        return result.structuredContent

    async def procedure(label, query, expected):
        result = await call("buscar_tramit", q=query)
        ids = [hit["id"] for hit in result.get("resultats", [])]
        return {"label": label, "query": query, "ids": ids, "expected": expected,
                "top1": bool(ids and ids[0] in expected),
                "ok": bool(set(ids).intersection(expected)), "error": result.get("error")}

    report["procedures"] = [await procedure(*case) for case in cases["procedures"]]
    conversations = [json.loads(line) for line in (ROOT / "eval/conversations.jsonl").read_text().splitlines()]
    labelled = [(conv["id"], turn["user"], [id for id in turn.get("fitxa", []) if id in records])
                for conv in conversations for n, turn in enumerate(conv["turns"])
                if n == 0 or conv["id"] == "canvi-tema"]
    report["prior_benchmark"] = [await procedure(*case) for case in labelled if case[-1]]

    destinations = []
    for label, query, mode, expected in cases["destinations"]:
        result = await call("cercar_gencat", q=query)
        urls = [f["url"] for f in result.get("fonts", [])]
        ok = result.get("estat") == mode and (not expected or any(u.startswith(expected) for u in urls))
        if expected is None:
            ok = ok and not result.get("tramits") and not urls
        destinations.append({"label": label, "query": query, "expected": mode, "expected_url": expected,
                             "ok": ok, "result": result})
    report["destinations"] = destinations

    reads = []
    for label, url, query, expected in cases["reads"]:
        result = await call("llegir_pagina", url=url, q=query)
        if expected is None:
            ok = result.get("tipus_contingut") == "application/json" and bool(result.get("font"))
        else:
            ok = result.get("estat") == "text_public" and any(expected in s for s in result["extractes"])
        reads.append({"label": label, "ok": ok, "result": result})
    report["page_reads"] = reads

    if full:
        async def live_link(pid):
            source = records[pid]["url"]
            result = await call("llegir_pagina", url=source)
            return {"label": pid, "source": source, "url": result.get("url"),
                    "title": result.get("titol"), "ok": result.get("estat") == "text_public",
                    "error": result.get("error")}

        samples = list(dict.fromkeys(case[2][0] for case in cases["procedures"]))
        report["sampled_live_links"] = []
        for i in range(0, len(samples), 4):
            report["sampled_live_links"].extend(
                await asyncio.gather(*(live_link(pid) for pid in samples[i:i + 4]))
            )

    followup = await call("cercar_gencat", q="I si em falta algun paper?", tramit_id="21221")
    private = await call("cercar_gencat", q="On miro el meu expedient? El meu DNI és 12345678Z")
    blocked = await call("llegir_pagina", url="https://gencat.cat.example.com/")
    care = await call("buscar_tramit", q="La meva àvia ja no es val per ella mateixa i necessita ajuda")
    care_ids = {hit["id"] for hit in care.get("resultats", [])}
    report["controls"] = [
        {"label": "follow-up with known procedure", "ok": [t["id"] for t in followup.get("tramits", [])] == ["21221"]},
        {"label": "identifier kept out of web search", "ok": not private.get("fonts") and bool(private.get("avís"))},
        {"label": "foreign host rejected", "ok": "URL_NO_ADMESA" in blocked.get("error", "")},
        {"label": "generic care does not suggest assisted dying", "ok": "8821" in care_ids and "22462" not in care_ids},
    ]

    if full:
        async def lookup(record, variant):
            params = {"id": record["id"]}
            if variant is not None:
                params["modalitat"] = variant["n"]
            result = await call("ver_tramit", **params)
            valid = (
                result.get("id") == record["id"]
                and result.get("titol") == record["titol"]
                and result.get("url_fitxa") == record["url"]
                and result.get("font", {}).get("data_snapshot") == catalog["snapshot"]
            )
            returned = result.get("modalitats", [])
            if variant is None:
                valid = valid and [m["n"] for m in returned] == [m["n"] for m in record["modalitats"]]
            else:
                valid = valid and returned == [variant]
            return None if valid else params

        failures = []
        lookups = [(f, None) for f in records.values()]
        variants = [(f, m) for f in records.values() for m in f["modalitats"]]
        for requests in (lookups, variants):
            for i in range(0, len(requests), 24):
                results = await asyncio.gather(*(lookup(*args) for args in requests[i:i + 24]))
                failures.extend(failure for failure in results if failure)
        titles = {}
        for record in records.values():
            titles.setdefault(record["titol"], set()).add(record["id"])

        async def title_lookup(title):
            result = await call("buscar_tramit", q=title)
            returned = {hit["id"] for hit in result.get("resultats", [])}
            return None if returned and returned <= titles[title] else title

        title_failures = []
        title_list = list(titles)
        for i in range(0, len(title_list), 24):
            results = await asyncio.gather(*(title_lookup(t) for t in title_list[i:i + 24]))
            title_failures.extend(failure for failure in results if failure)
        report["full_lookup"] = {
            "procedures": len(lookups), "variants": len(variants),
            "steps": sum(len(m["passos"]) for f in records.values() for m in f["modalitats"]),
            "failures": failures,
            "official_titles": len(titles), "title_failures": title_failures,
        }

    for key in ("procedures", "prior_benchmark", "destinations", "page_reads", "controls", "sampled_live_links"):
        if key not in report:
            continue
        cases = report[key]
        summary = f"{key}: {sum(c['ok'] for c in cases)}/{len(cases)}"
        if cases and "top1" in cases[0]:
            summary += f", first hit {sum(c['top1'] for c in cases)}/{len(cases)}"
        print(summary)
        for case in cases:
            if not case["ok"]:
                print("  failed:", case["label"], case.get("ids") or case.get("result") or case.get("error"))
    if full:
        print("full_lookup:", {**report["full_lookup"], "failures": len(report["full_lookup"]["failures"]),
                              "title_failures": len(report["full_lookup"]["title_failures"])})
    return report


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT / "eval/results/mcp-audit.json")
    args = parser.parse_args()
    cases = read_json(ROOT / "eval/mcp_cases.json")
    catalog = read_json(ROOT / "data/build/catalog.json")
    params = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=90)) as session:
            report = await audit(session, cases, catalog, args.full)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(f"Evidence: {args.output}")


if __name__ == "__main__":
    asyncio.run(main())
