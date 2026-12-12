# Diuclar · Aina Hack 2026

Assistent telefònic en català per orientar en tràmits i consultar dades públiques.
Quan cal atenció humana, la consola mostra la conversa, les eines i el context del cas.

**[Presentació del projecte](https://frozono9.github.io/Diuclar-Ainahack2026/)** · Equip 10, Porks in Paris

Diuclar és un prototip independent. El telèfon web i la consola reprodueixen la trucada en un entorn de prova. L’enviament de notificacions al mòbil de prova i les gestions de l'MCP són simulats. La connexió amb la centraleta del 012 és una proposta d’integració.

## Instal·lació

Cal **Python 3.12**, [uv](https://docs.astral.sh/uv/) i accés a Internet per a la instal·lació i els models. El navegador necessita permís de micròfon en localhost. Les eines de veu funcionen en CPU o amb serveis remots. Per servir el model de llenguatge localment, es recomana una GPU amb vLLM.

```sh
git clone https://github.com/frozono9/Diuclar-Ainahack2026.git
cd Diuclar-Ainahack2026
./scripts/setup.sh
```

L'script instal·la les versions d'`uv.lock`, descarrega els tres conjunts de dades obertes de Gencat i genera `data/build/catalog.json`. Les dades generades, els registres de trucades i les credencials locals queden fora de Git.

### Trucada de prova sense un LLM

Aquesta prova fa servir un ciutadà sintètic, **un model amb guió**, l'MCP real, Whisper i Matxa. Descarrega els pesos de veu la primera vegada i desa els resultats a `out/e2e/`. La prova comprova el recorregut tècnic amb un guió sintètic. Fes servir el model real per avaluar les respostes.

```sh
MCP_RETRIEVER=bm25 uv run --locked --extra voz python -m eval.voz.e2e_local --stt Systran/faster-whisper-small --out out/e2e
```

### Telèfon, assistent i consola

**1. Arrenca l'MCP telefònic** en un terminal.

```sh
MCP_RETRIEVER=bm25 uv run --locked --extra voz python -m gencat.telefon_mcp --port 8010
```

**2. Arrenca un model amb eines** en un servidor compatible amb OpenAI. Per exemple, en una màquina amb GPU i vLLM instal·lat:

```sh
vllm serve BSC-LT/salamandra-7b-fc-2607 \
  --served-model-name salamandra-7b-fc --port 8000 \
  --enable-auto-tool-choice --tool-call-parser hermes
```

El [Salamandra 7B FC](https://huggingface.co/BSC-LT/salamandra-7b-fc-2607) requereix aprovació per descarregar els pesos. Demana accés a la fitxa del model i autentica't amb `hf auth login` a la màquina que executa vLLM. Els resultats del pitch amb **LoRA v2** corresponen al nostre checkpoint ajustat, que no s’inclou al repositori.

Per provar el circuit amb un model que es pot descarregar sense aprovació, canvia el nom dels pesos a `Qwen/Qwen2.5-7B-Instruct` i posa `--served-model-name qwen2.5-7b`. A `.env`, posa `LLM_MODEL=qwen2.5-7b`. Els arguments de crida d'eines són els mateixos. [Documentació de Qwen](https://qwenlm.github.io/blog/qwen2.5/)

També pots apuntar a un servidor compatible amb `LLM_URL`, `LLM_MODEL` i, si escau, `LLM_API_KEY`.

**3. Arrenca el servei de veu** en un altre terminal.

```sh
cp .env.example .env
set -a
. ./.env
set +a
uv run --locked --extra voz python -m gencat.voz.pipeline --port 8765
```

| Interfície | Adreça |
| --- | --- |
| Telèfon de la demo | [localhost:8765/telefon](http://127.0.0.1:8765/telefon) |
| Safata de l’operadora | [localhost:8765/consola](http://127.0.0.1:8765/consola) |
| Prova per text i veu | [localhost:8765/prova](http://127.0.0.1:8765/prova) |

Obre la consola i el telèfon en dues pestanyes. Marca **012** al telèfon web i pregunta «He perdut la targeta sanitària. Què he de fer?». Per provar el traspàs, demana parlar amb una persona i pren la trucada des de la consola. Empra auriculars per evitar l’eco.

El perfil local utilitza [Whisper català](https://huggingface.co/BSC-LT/faster-whisper-large-v3-ca-punctuated-3370h) i [Matxa](https://huggingface.co/BSC-LT/matxa-tts-v2-ca-multiaccent-graphemes). Per al muntatge de la demo amb [Vermut](https://huggingface.co/fabriciocarraro/vermut-tts), configura un servidor de síntesi compatible amb `TTS_URL` i `TTS_ENGINE=vermut`. Consulta [la guia de desplegament](docs/run.md) per als contractes dels serveis i les comprovacions.

## Proves i codi

```sh
uv run --locked --extra voz python -m unittest tests.test_voz tests.test_voz_agent tests.test_voz_consola
MCP_RETRIEVER=bm25 uv run --locked --extra voz python -m gencat.telefon_mcp --smoke
```

| Directori | Contingut |
| --- | --- |
| [gencat/voz/](gencat/voz/) | Pipeline de veu, agent, telèfon web i consola |
| [gencat/telefon_mcp.py](gencat/telefon_mcp.py) | Eines telefòniques, catàleg i estat de prova |
| [gencat/mcp_server.py](gencat/mcp_server.py) | MCP general de lectura de fonts públiques |
| [eval/](eval/) | Orquestració, proves i scripts d’avaluació |
| [site/](site/) | Presentació HTML autònoma amb un assaig gravat |
| [docs/architecture.md](docs/architecture.md) | Flux de veu, eines, consola i xat web |
| [docs/cifras.md](docs/cifras.md) | Resultats històrics de l’avaluació del prototip |

El [pitch públic](https://frozono9.github.io/Diuclar-Ainahack2026/) és estàtic. **← / →** passen de diapositiva, **N** obre el guió, **T** el rellotge, **F** la pantalla completa i **R** l’assaig amb àudio. L’opció de consola en viu requereix el servidor local de veu. També pots obrir [site/index.html](site/index.html) directament.

## Crèdits i fonts

Equip 10 · Hugo Juanola, Nicolas Rosales, Alex Latorre i Robert Ostrozhinskiy.

Les dades provenen del [portal de dades obertes de Catalunya](https://analisi.transparenciacatalunya.cat/), sota les condicions de cada conjunt. Les veus de referència d’OmniVoice i la tipografia tenen els seus avisos de llicència al codi i al deck. Vermut té termes propis (CC BY-NC-SA 4.0). Els pesos es recuperen dels seus distribuïdors i no es redistribueixen aquí.
