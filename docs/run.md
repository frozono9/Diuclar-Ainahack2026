# Serveis locals i desplegament de la demo

El [README](../README.md) explica l'arrencada en un equip nou. Els components es comuniquen així:

```text
micròfon web /telefon → Pipecat /ws → Whisper → agent (API compatible amb OpenAI)
                                                  ↕ eines de telefon_mcp
                  telèfon ← síntesi Matxa o TTS remot ← resposta revisada
                                                ↘ /consola, flux d'esdeveniments i àudio
```

## Preflight

```sh
curl -fsS http://127.0.0.1:8010/health
curl -fsS http://127.0.0.1:8000/v1/models
curl -fsS http://127.0.0.1:8765/health
curl -fsS http://127.0.0.1:8765/health/tts
```

Comprova que els tres conjunts figuren al primer resultat i que el segon mostra l'identificador de `LLM_MODEL`. L'últim endpoint indica si s'ha preparat la veu. Un endpoint OpenAI compatible ha de poder retornar crides a eines en streaming amb el model seleccionat.

- `MCP_RETRIEVER=bm25` permet iniciar amb el catàleg local i sense descarregar un model d'embeddings. El mode `hybrid` usa també bge-m3 si el pot carregar.
- `DIGUI_REPTE=012` activa la demo de tràmits. Amb `DIGUI_012_DADES=1` també ofereix les consultes de dades municipals. `DIGUI_REPTE=4` selecciona el perfil municipal.
- `LLM_URL` ha d'apuntar al prefix `/v1`. Si el servidor requereix autenticació, proporciona `LLM_API_KEY` al procés local.
- `STT_MODEL`, `STT_DEVICE` i `STT_COMPUTE` configuren el reconeixement de veu local. `ASR_URL` el canvia al servei [ASR del projecte](../eval/voz/asr_server.py), que rep PCM16 mono a 16 kHz a `/transcribe` i retorna la transcripció.
- `TTS_ENGINE=matxa` usa el backend local. `TTS_URL` i `TTS_ENGINE` trien un backend compatible remot. El [servidor TTS](../eval/voz/tts_server.py) serveix Vermut amb `--backend vermut --model /ruta/a/vermut-tts --host 127.0.0.1 --port 18003`. Executa’l en un entorn amb les dependències del model descrites a la seva fitxa. El backend Matxa queda disponible sense aquest servidor.
- La veu, l'MCP i els endpoints d'administració són eines de prova. Mantén els ports locals o en una xarxa privada. No hi connectis trànsit real del 012 ni utilitzis dades personals reals en la demo. Els registres a `out/trucades/` són locals.
- L'accés opcional a l'API del hackathon requereix una clau pròpia a `AINA_API_KEY`. No intervé en l'arrencada local.

## Presentació

`site/index.html` conté tipografia i materials de l'assaig incrustats. GitHub Pages publica només aquest directori. El botó de la consola obre de manera separada el servei de veu i es pot configurar des de l'URL del pitch amb `?consola=https://host/consola`. La tecla **R** reprodueix l'assaig sense cap servidor.
