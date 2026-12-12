# Architecture

Diuclar has a telephone prototype with an operator console and a web chat for public services. Both use the public catalogue and MCP tools. Each has its own conversation flow.

## Telephone and operator console

```mermaid
flowchart LR
    Caller["Web phone"] <-->|"Audio over WebSocket"| Pipeline["Pipecat / FastAPI"]
    Pipeline --> Whisper["Whisper"]
    Whisper --> Agent["Tool-calling agent"]
    Agent <--> MCP["Telephone MCP"]
    MCP --> Sources["Official procedures and datasets"]
    Agent --> Voice["Matxa or remote TTS"]
    Voice --> Pipeline
    Pipeline <-->|"Call events and handoff audio"| Console["Operator console"]
```

[The voice pipeline](../gencat/voz/pipeline.py) streams recognition and playback. The agent calls [the telephone MCP](../gencat/telefon_mcp.py) and reads the returned facts. The console receives the call with the conversation and tool activity. The operator can take over the same call. See [the run guide](run.md) for the model endpoints, local setup and test interfaces.

## Web chat request flow

```mermaid
flowchart TD
    Web["Web UI"] --> API["POST /chat/stream or POST /chat"]
    API --> Router["Automatic route selection"]
    Router --> Housing["Public housing adjudications"]
    Router --> Journey["Life-event guide"]
    Router --> MCP["Read-only MCP tools"]
    Router --> Engine["Conversational engine"]
    Engine --> Direct["Crisis or known municipal service"]
    Engine --> Planner["Salamandra query and continuity planner"]
    Planner --> Catalogue["Hybrid catalogue retrieval"]
    Planner --> Official["Official web search when eligible"]
    Catalogue --> Answer["Salamandra structured decision and answer"]
    Official --> Answer
    Answer --> Verify["Check applicability, numbers and source"]
    Verify --> Output["Final answer and official links"]
    Housing --> Output
    Journey --> Output
    MCP --> Output
    Direct --> Output
```

- The [server](../gencat/server.py) chooses a route for each request. Auto mode recognizes public-housing adjudications, waste and selected live-data queries, and life-event guides. Procedure or application questions generally take the conversational route. Explicit `tramits` and `mcp` modes override the automatic choice.
- The [engine](../gencat/engine.py) checks crisis patterns and indexed municipal services before invoking the planner. The planner rewrites the request as a short search query and classifies it as a new topic, follow-up or correction. A correction clears the previous selection and excludes the rejected record from the current candidate set.
- The [retriever](../gencat/retrieve.py) combines BM25 and, when configured, dense embeddings with reciprocal rank fusion. In parallel, [discovery](../gencat/discovery.py) can look up public pages on allowed official domains. The model chooses from the retrieved candidates or asks a question or redirects. A newly selected procedure can require an additional model applicability check. The engine checks numbers against source text and can look up more general guidance as a fallback. Cards get their links from the retrieved records or official results.
- The catalogue route keeps recent messages, an active procedure and modality, the topic and a pending clarification in memory. The MCP route keeps its own tool conversation history. Inactivity expires sessions after two hours and `POST /reset` clears a session. Catalogue streaming buffers the model output until validation and then emits the finalized text.
- The server opens a local stdio session for [MCP chat](../gencat/mcp_chat.py), which uses direct tool handlers or a bounded model tool loop. [The MCP coverage matrix](mcp-coverage.md) describes individual tools and coverage. Adding a tool makes it callable by MCP clients. Auto mode reaches those tools through the branches in the web router. Application submission, authentication and personal case status are outside the current read-only text flow.

## Sources

| Source | Use |
|---|---|
| Gencat open data, dataset `mpt8-vn6c` | Snapshot transformed into procedures, modalities and steps |
| Hand-written [service cards](../data/cards.json) | Common services and handoffs to responsible administrations |
| AOC e-TRAM and configured municipal sitemaps | Local [municipal index](../gencat/municipal_index.py) |
| Live official pages and public datasets | Broader discovery and specialized routes or MCP tools |

## Execution and observability

Reuse the local OpenAI-compatible model from the [README](../README.md), replacing the identifier with the one served by your endpoint.

```sh
export GENCAT_LLM='openai:http://127.0.0.1:8000/v1|salamandra-7b-fc'
uv run --locked uvicorn gencat.server:app --host 127.0.0.1 --port 8080
```

`GENCAT_PLANNER_LLM` overrides the planner model. The planner otherwise uses the MCP model if set and falls back to the answer model. `GENCAT_EMBEDDER` selects the dense retriever, with `bge-m3` as the default. `GET /health` reports the configured models and local snapshot.

Run the [architecture inspector](../gencat/inspector.py) in a separate process with the same environment:

```sh
uv run uvicorn gencat.inspector:app --host 127.0.0.1 --port 8081
```

Its trace uses the shared web router and shows the decision path, official source candidates and tool calls. Catalogue turns report planning, retrieval, answer generation and validation as separate timings. The first token measures internal generation and the first sentence is measured when the final text is ready to be sent. Some direct routes have fewer stages. The inspector has separate in-memory sessions.

See the [evaluation results](cifras.md) and [municipal benchmark](benchmarks.md) for historical measurements.
