# MCP del teléfono (`gencat.telefon_mcp`): contrato

Es el MCP que usan el agente telefónico y el benchmark. Vive en el paquete `gencat` junto al `mcp_server` de Àlex y reutiliza sus funciones, pero es otro servidor: pocas herramientas, estado por sesión y escrituras simuladas. El plan completo está en [plan-trabajo.md](architecture.md).

Lo usan tres clientes:
- **El agente de voz** (Pipecat `MCPClient`, streamable HTTP).
- **El benchmark**, que reinicia el estado, lo lee y compara el estado final con el esperado.
- **Los modelos frontera**, que corren como subagentes de T3 con el MCP conectado.

Todos ven el mismo contrato, `gencat/telefon_schemas.json`. Si cambia, va en el mismo PR y hay que avisar. Un test compara ese fichero con `tools/list` y falla si no coinciden; se regenera con `python -m gencat.telefon_mcp --schemas`.

## Por qué no sirve `mcp_server` tal cual

- **Tiene 68 herramientas y ~34k tokens de esquema.** Un 7B no puede elegir entre tantas y el prefill penaliza la latencia de cada turno. Este servidor tiene 9 herramientas y 10.662 caracteres de `tools/list` (unos 3k tokens) contando los esquemas de entrada y de salida. El límite es 12.800 y lo comprueba un test.
- **No tiene estado ni escrituras.** El benchmark necesita comprobar el estado final (solicitud presentada, cita reservada) y la demo necesita ese momento.
- **Algunas herramientas leen webs en vivo.** Aquí todo sale del snapshot.

## Stack

- Python 3.12, `uv`, `mcp` (FastMCP), el mismo `pyproject.toml`.
- **Arranque:** `uv run --locked python -m gencat.telefon_mcp --port 8010`.
- **HTTP:** una app de Starlette que monta el gestor streamable HTTP de FastMCP en `/mcp/{session}`, en modo sin estado y con `json_response=True`. Un envoltorio ASGI lee `session` de la ruta y lo guarda en un `contextvars.ContextVar` que leen las herramientas.
- **Socket con `TCP_NODELAY`.** Sin él, cada respuesta en una conexión keep-alive esperaba unos 40 ms al ACK diferido.
- **Búsqueda compartida:** `gencat/tramits.py` contiene `_search`, `_procedures` y la lógica de `ver_tramit`, sacadas de `mcp_server` sin cambios. `mcp_server` las importa de ahí. Así `telefon_mcp` no carga las 68 herramientas ni sus dependencias nativas (pyproj, xlrd, protobuf).
- **Tests:** `unittest`, como el resto del repo, con un cliente MCP real (el patrón de `tests/test_mcp_integration.py`), en `tests/test_telefon_mcp.py`.

## Endpoints

| Ruta | Quién la usa | Qué hace |
|---|---|---|
| `POST /mcp/{session}` | agente y modelos | MCP. `session` aísla el estado (`[A-Za-z0-9_.-]{1,64}`) |
| `POST /admin/{session}/reset` | benchmark y demo | Body `{fixture?, seed?, avui?}`. Vacía el estado y el log y carga el fixture (`buit` por defecto) |
| `GET /admin/{session}/state` | benchmark | Estado completo, con DNI e IBAN sin enmascarar |
| `GET /admin/{session}/log` | benchmark | Todas las llamadas en orden. `?sense_mascara=1` devuelve los argumentos completos |
| `GET /events/{session}` | consola | SSE: `tool_call`, `tool_result`, `tool_error` y `reset` |
| `GET /health` | todos | 200, con la fecha y el sha256 del snapshot, el buscador activo y los fixtures |

- **Acceso:** con `MCP_ADMIN_TOKEN`, `/admin` y `/events` piden `Authorization: Bearer $MCP_ADMIN_TOKEN`; `/events` también acepta `?token=`, porque `EventSource` no envía cabeceras. Sin token solo responden a peticiones desde localhost (el benchmark corre en el mismo nodo). **Nunca** se exponen como herramientas.
- La sesión va en la URL, nunca en un argumento: el modelo no la ve. Una sesión que no existe se crea con el fixture `buit`.

## Datos

- **Snapshot único para todos:** `data/snapshot-2026-11-26/`. Es el snapshot del que está construido `data/build/catalog.json` y la caché `emb-bge-m3-4860-2026-11-26.npy` que usa `mcp_server`; `snapshot-2026-11-25` solo tiene el manifest. `MCP_SNAPSHOT` elige otro (ruta, `snapshot-AAAA-MM-DD` o fecha). `/health` y cada respuesta (`font.data_snapshot`) dicen la fecha. Al arrancar se comprueba el sha256 de 8gmd y 9p3b contra el manifest y se avisa si no coincide.
- **Datasets añadidos a `gencat/snapshot.py`:** `8gmd-gz7i` (equipaments, para las oficinas) y `9p3b-4s2k` (catàleg de procediments, para el silencio). `python -m gencat.snapshot --date 2026-11-26 --dataset 8gmd-gz7i --dataset 9p3b-4s2k` los añade a un snapshot existente y conserva el resto del manifest.
- **Catálogo:** `data/build/catalog.json` de `gencat.catalog`, con la caché de embeddings precalculada. Las fichas en castellano se generan la primera vez desde `mpt8-vn6c.json` en `data/build/catalog-es.json`.
- **Curados a mano**, en `data/curat/<id>.json`, a partir de la ficha real del snapshot en catalán y castellano: requisitos (`excepcio?`), documentos (`obligatori`, `condicio`), campos del formulario, plazo de resolución, silencio de la ficha, canal real y próximos pasos. Cada requisito, documento y campo lleva `font_camp`, el campo de la ficha del que sale (`modalitat_requisits`, `modalitat_documentacio`, `pas_descripcio[3]`). Los campos de contacto que la ficha no nombra (teléfono en la RGC) llevan `canal_internet_platdep_url`: salen del formulario en línea que enlaza la ficha, no de su texto.

| Cuándo | Trámite | id |
|---|---|---|
| Antes del hack | Renda garantida de ciutadania | 21222 (activables) y 21221 (no activables) |
| Antes del hack | Títol de família nombrosa | 8624 |
| Antes del hack | Títol de família monoparental, para el conjunto de transferencia | 8627 |
| Antes del hack | Cita previa | Oficina de treball, OAC o registre, de 8gmd |
| Durante el hack | Grau de discapacitat | 8726 |
| Durante el hack | Un trámite municipal del AOC | De `municipal_index` |

El silencio de la RGC es positivo en la ficha y negativo en 9p3b. Se devuelven las dos versiones, cada una con su fuente.

### Campos del formulario

Tipos que se comprueban: `dni_nie`, `date`, `phone`, `postal_code`, `int` (`min`, `max`), `enum` (`valors`), `text` (máximo 200) e `iban` (dígitos de control). Además, reglas de elegibilidad que dan errores o avisos: edad mínima, umbral de ingresos por miembros, número mínimo de hijos según la situación, etc.

| Trámite | Campos (`*` obligatorio) |
|---|---|
| 21222 | `nom`*, `cognoms`*, `dni_nie`*, `data_naixement`* (18+; aviso por debajo de 23), `telefon`*, `adreca`*, `codi_postal`*, `municipi`*, `anys_residencia_catalunya`* (aviso por debajo de 2), `situacio_laboral`* (`sense_feina`, `temps_parcial`, `treballant`), `membres_unitat_familiar`*, `ingressos_2_mesos`* (aviso si supera el umbral), `imv_sollicitat`* (`si`, `no`), `iban`* |
| 21221 | Los de 21222 sin el aviso de edad, más `motiu_no_activable`* (`major_65`, `discapacitat_65`; `major_65` exige 65 años) |
| 8624 | `nom`*, `cognoms`*, `dni_nie`*, `telefon`*, `adreca`*, `codi_postal`*, `municipi`*, `nombre_fills`* (2+), `situacio_familiar`* (6 valores; dos de ellos exigen 3 hijos), `fills_amb_discapacitat`, `autoritza_consulta`* (`si`, `no`) |
| 8627 | `nom`*, `cognoms`*, `dni_nie`*, `telefon`*, `adreca`*, `codi_postal`*, `municipi`*, `nombre_fills`* (1+), `situacio`* (5 valores), `autoritza_consulta`* |

## Herramientas

**Reglas comunes:**
- Descripción de una línea en catalán y argumentos mínimos.
- `idioma: 'ca'|'es'` en las que devuelven texto de la ficha: `buscar_tramit`, `ver_tramit`, `presentar_sollicitud` y `estat_expedient`.
- Salida recortada, nunca la ficha entera, con `font: {dataset, data_snapshot, llicencia}`.
- **Las simuladas devuelven siempre `simulat: true` y `canal_real`**: el canal real que el ciudadano usaría, como `"idCAT a ciutada.esocial.gencat.cat"`, `"012"` o `"gen.cat/citaprevia"`.
- **Errores:** resultado con `isError`, el texto `CODI: missatge` (que se puede leer en voz alta) y `structuredContent: {error, missatge, camps}`. Si hay `camps`, el texto los añade en JSON en una segunda línea. Los argumentos que no cumplen el esquema dan `DADES_INVALIDES` con un `camp` por error; una herramienta que no existe, `NO_TROBAT`; un fallo inesperado, `ERROR_INTERN`.

| Código | Cuándo |
|---|---|
| `NO_TROBAT` | No existe el trámite, la modalidad, el municipio, la oficina, la franja o el expediente |
| `DADES_INVALIDES` | Falla la validación. Lleva `camps: [{camp, motiu}]` |
| `CONFIRMACIO_REQUERIDA` | Una escritura sin `confirmat: true` |
| `FORA_ABAST` | Validar o presentar un trámite no curado |

Cada herramienta lleva su fase en el `_meta` de la herramienta (`_meta.fase`): `descobrir`, `formulari`, `cita`, `seguiment` o `sempre`. El MCP las lista todas; filtrar por fase es cosa del orquestador, porque entra en la ablación.

### Lectura (reutiliza `mcp_server`)

| Herramienta | Fase | Devuelve | Reutiliza |
|---|---|---|---|
| `buscar_tramit({q, idioma?})` | descobrir | ≤5 `{id, titol, que_es ≤200, organisme, per_internet, puntuacio, curat}`, más `altra_administracio: {titol, url}` si es del Estado o del ayuntamiento | `_search` y `route` |
| `ver_tramit({id, modalitat?, camps?, idioma?})` | descobrir | Con varias modalidades y sin `modalitat`, la lista `{n, titol, formulari?}`. Con una sola o con `modalitat`: `{titol, modalitat, terminis, taxes, canals, silenci[]}` y solo los `camps` pedidos (`requisits`, `documents`, `passos`, `formulari`). Los curados devuelven listas; los demás, el texto de la ficha recortado | `_procedures` y `ver_tramit` |
| `oficines_properes({tipus: 'treball'\|'oac'\|'registre', municipi?, lat?, lon?})` | cita | ≤3 `{id, nom, adreca, municipi, telefon?, horari?, distancia_km}`. Primero las del municipio y después las más cercanas | 8gmd del snapshot |

- **Oficinas de 8gmd:** `treball` son las 70 *Oficines de treball*; `oac`, las 78 oficinas y puntos de atención ciudadana (incluidas las de Drets Socials); `registre`, las 291 oficinas de registro de la Generalitat, con las OAC primero. El municipio se reconoce sin artículos ni acentos («Hospitalet», «la Seu») y tolera erratas pequeñas.
- **Silencio:** cada entrada es `{sentit, aplica?, text?, font: {dataset, camp, …}}`. Sale de la ficha (curado o, si no, frases como «s'entén aprovada» del paso de respuesta) y de 9p3b, con la modalidad de 9p3b que más se parece a la de la ficha, del año más reciente.

### Simuladas (nuevas)

- **`validar_formulari({id, dades})`** (formulari): devuelve `{ok, falten[], errors[{camp, motiu}], avisos[{camp, motiu}]}` y guarda la última validación del trámite en el estado.
  - DNI: 8 dígitos y la letra en la posición `n mod 23` de `TRWAGMYFPDXBNJZSQVHLCKE`. NIE: X/Y/Z valen 0/1/2.
  - Fechas válidas (`AAAA-MM-DD` o `DD/MM/AAAA`), y la de nacimiento no puede ser futura.
  - Teléfono de 9 dígitos que empieza por 6, 7, 8 o 9; se aceptan espacios y el prefijo +34.
  - Código postal de 5 dígitos. Si no empieza por 08, 17, 25 o 43, aviso: no es de Cataluña.
  - Un campo que no es del formulario da un aviso y no se guarda.
  - El esquema de campos sale de `data/curat/<id>.json`.
- **`presentar_sollicitud({id, dades, confirmat, idioma?})`** (formulari):
  - Orden de comprobación: `NO_TROBAT`, `FORA_ABAST`, `CONFIRMACIO_REQUERIDA` sin `confirmat` y `DADES_INVALIDES` si no valida (los que faltan van en `camps` con «Falta aquest camp»).
  - Si va bien, guarda la solicitud y un expediente `presentada`, y devuelve `{numero_registre, data, estat: 'presentada', tramit, propers_passos[], termini_resolucio, simulat, canal_real}`.
  - El `numero_registre` es determinista a partir de la semilla y un contador, por ejemplo `RGC-2026-000123` (`RGC`, `FN` o `FM`).
  - Repetir la misma solicitud devuelve el mismo número con `duplicat: true`, para que un reintento del modelo no duplique el estado.
- **`disponibilitat_cita({oficina_id, des_de?})`** (cita): `{oficina, franges: ≤5 {franja_id, data, hora}, missatge?, simulat, canal_real}`.
  - Franjas de 20 minutos de 9:00 a 14:00 en días laborables a partir de mañana, sin festivos de Cataluña, como mucho dos por día y en los próximos 30 días. Son deterministas por semilla y oficina.
  - `franja_id` es `AAAAMMDD-HHMM`. Si la oficina está llena, `franges` va vacío y `missatge` pide proponer otra oficina.
- **`reservar_cita({oficina_id, franja_id, nom, telefon, motiu, confirmat})`** (cita):
  - Exige que la franja esté libre (`NO_TROBAT` si no), `confirmat` y un teléfono válido.
  - Devuelve `{codi_cita, oficina, data, hora, simulat, canal_real}`. La franja deja de estar disponible. Repetir la misma reserva devuelve la misma cita con `duplicat: true`.
- **`estat_expedient({numero_registre, idioma?})`** (seguiment):
  - Busca en el estado de la sesión, que incluye los expedientes del fixture. Acepta minúsculas y sin guiones. Devuelve `{numero_registre, tramit, estat, data_estat, propera_accio, termini_resolucio}`, más `documents_requerits` y `termini_esmena` en un requerimiento y `motiu` en una denegación.
  - Estados: `presentada → en_tramit → requeriment_esmena → en_tramit → resolta_favorable | resolta_desfavorable`.
- **`derivar_a_huma({motiu, resum})`** (sempre):
  - `motiu` es `peticio_usuari`, `fora_abast`, `crisi`, `errors_reconeixement`, `dades_invalides`, `verificador` o `altre`.
  - Devuelve `{derivat: true, cua, temps_espera_estimat, simulat, canal_real: '012'}`, con `avis` (112 y 024) si es una crisis, y lo anota en el estado.

Total: 9 herramientas.

## Estado por sesión

```python
@dataclass
class Estat:
    seed: int
    fixture: str
    avui: str                 # fecha simulada: la del fixture, para que todo sea reproducible
    sollicituds: list[dict]   # {numero_registre, tramit_id, dades, data}
    cites: list[dict]         # {codi_cita, oficina_id, franja_id, data, hora, nom, telefon, motiu}
    expedients: list[dict]    # {numero_registre, tramit_id, titular, estat, data_presentacio, data_estat, historial, origen}
    validacions: list[dict]   # última validación por trámite, con dades y normalitzades
    derivacions: list[dict]   # {motiu, resum, cua, ts}
    oficines_plenes: list[str]
    franges_ocupades: list[dict]
    comptadors: dict
```

- En memoria: `dict[session, Sessio]` con un lock global y otro por sesión, que caduca a las 2 h sin actividad.
- **Log:** cada llamada añade una entrada al empezar, así que el orden es el de llamada aunque haya concurrencia: `{n, ts, tool, args, ok, result | error_code + error + camps?, ms}`. Incluye las llamadas fallidas.
- Fixtures en `data/fixtures/telefon/*.json`, con fecha, semilla, expedientes, oficinas llenas y franjas ocupadas:
  - `buit`: estado vacío, semilla 1.
  - `expedients`: seis expedientes de 21222, 21221, 8624 y 8627 en estados distintos; `RGC-2026-000031` está en `requeriment_esmena`.
  - `oficines_plenes`: la OAC de Barcelona (11757921) y la Oficina de Treball Barcelona - Barri Gòtic (3039850) no tienen horas; la OAC Barcelona Eixample (34466163) tiene ocupadas sus tres primeras.
- Los DNI/NIE y los IBAN se enmascaran en el log y en el SSE (`4*****21X`). En `/admin/.../state` van completos.

## Rendimiento

`python -m gencat.telefon_mcp --bench 16` lanza el servidor en otro proceso y 16 conversaciones en paralelo, cada una en su sesión. Al arrancar se cargan los datos y el modelo y se hacen dos búsquedas para calentarlo.

- Las búsquedas simultáneas se codifican en un solo lote en un hilo aparte (`retrieve.QueryEncoder`): 16 a la vez cuestan unos 2,5 encodes y no 16, y dan los mismos resultados que en serie.
- Cada conversación del bench usa otra frase para buscar la RGC (80 distintas), para no medir la caché de consultas.
- Medido en ubuntu-devbox (RTX 2080) el 27/11, ms desde el cliente:

| Buscador | Ritmo | `buscar_tramit` p50/p95 | Resto de herramientas, p95 máximo |
|---|---|---|---|
| `bm25` | 1 s entre llamadas | 19/37 | 36 |
| `bm25` | sin pausa (estrés) | 140/314 | 271 |
| `hybrid` en CPU (GPU ocupada por otro proceso) | 1 s entre llamadas | 349/789 | 64 |

- **En GPU**, una consulta tarda 18 ms en codificarse y un lote de 16, 46 ms; 16 búsquedas simultáneas acaban en 172 ms y la más lenta tarda 141 ms. En CPU, bge-m3 no cumple los 300 ms con 16 llamadas en paralelo: en MN5, GPU o `MCP_RETRIEVER=bm25`.

## Fuera de línea (MareNostrum 5)

- `MCP_RETRIEVER=bm25|hybrid` (por defecto `hybrid`). Si la GPU no tiene memoria, el embedder se carga en la CPU; si aun así no carga (falta torch o el modelo), avisa y sigue con BM25. `/health` dice el buscador (`cercador`) y el dispositivo (`dispositiu`).
- `retrieve.py` elige cuda, mps o cpu (`GENCAT_EMBED_DEVICE` lo fuerza) y, si falta sentence-transformers, carga bge-m3 con transformers a secas (pooling CLS, los mismos vectores).
- `mn5/telefon_deps.py` lista qué paquetes faltan en el contenedor; `mn5/sync.sh push` copia el manifest, 8gmd, 9p3b y la caché de bge-m3.

## Entrega

- **Tests** (`tests/test_telefon_mcp.py`):
  - Por herramienta: un caso feliz y un error.
  - Letra del DNI y del NIE.
  - Que salte `CONFIRMACIO_REQUERIDA`.
  - Reset → presentar → state, y que la franja reservada desaparece.
  - Que 16 sesiones en paralelo no se mezclan.
  - Que el esquema total de `tools/list` queda por debajo de 12.800 caracteres de JSON y coincide con `telefon_schemas.json`.
  - Acceso a `/admin` con y sin token, el SSE con el DNI enmascarado y los modos del buscador.
- **`python -m gencat.telefon_mcp --smoke`:** arranca el servidor, hace `tools/list` y una llamada por herramienta, y comprueba el estado y el log.
- **`gencat/telefon_schemas.json`:** generado desde `tools/list` (entrada y salida). Es el contrato.
- **README:** una sección con `PORT`, `MCP_SNAPSHOT`, `MCP_ADMIN_TOKEN` y la URL `http://host:PORT/mcp/<session>`.

## Hitos

| Fecha | Entrega |
|---|---|
| 27/11 | Arreglos previos (CUDA, snapshot único, evaluador, regresión de la web). Esqueleto con sesión y `/admin` |
| 28/11 | Las 3 de lectura con los curados de RGC y família nombrosa. `telefon_schemas.json` |
| 30/11 | Las 6 simuladas, fixtures, SSE y smoke |
| 03/12 | Contrato congelado |

## Reglas de trabajo

- Rama propia (por ejemplo `telefon-mcp`) y PR a `main`.
- Si cambia el contrato, `telefon_schemas.json` va en el mismo PR.
- `MCP_ADMIN_TOKEN` va en `.env`, nunca en el repo.

## Cambios respecto a la primera versión del contrato

- **Snapshot 2026-11-26 en vez de 2026-11-25:** el catálogo y la caché de embeddings que carga `mcp_server` son de ese día, y el directorio del 25 solo tiene el manifest.
- **`_meta.fase` va en el `_meta` de la herramienta, no en `annotations`:** las anotaciones de MCP son pistas con nombre fijo y `_meta` es el sitio para extensiones.
- **El presupuesto de esquema se cuenta con los esquemas de salida**, porque `tools/list` los incluye: 10.662 caracteres, de un límite de 12.800.
- **`ver_tramit` acepta `camps: ['formulari']`:** sin él, el agente solo sabría los nombres de los campos por `falten`, sin tipos ni valores de los `enum`.
- **`curat` en `buscar_tramit` y `ver_tramit`,** para saber si se puede rellenar y presentar por teléfono.
- **`avisos[]` en `validar_formulari`:** el código postal de fuera de Cataluña y las reglas de elegibilidad son avisos, no errores.
- **`duplicat: true` en `presentar_sollicitud` y `reservar_cita`:** un reintento no duplica el estado.
- **Campos añadidos a las respuestas:** `tramit` y `termini_resolucio` al presentar; `oficina` en la cita; `documents_requerits`, `termini_esmena` y `motiu` en el expediente; `canal_real` y `avis` en la derivación.
- **Fecha simulada `avui` en el estado,** fijada por el fixture (2026-12-02) y opcional en el reset: sin ella, las franjas y los números cambiarían cada día.
- **Tipo `iban`:** la RGC pide el número de cuenta del que la persona es titular.
- **Sin token, `/admin` y `/events` solo desde localhost;** `/events` acepta `?token=`; `/admin/.../log?sense_mascara=1` devuelve los DNI completos para el evaluador.
- **8627 (família monoparental) curado** para el conjunto de transferencia.
