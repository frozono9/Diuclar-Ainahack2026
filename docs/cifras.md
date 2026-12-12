# Cifras del benchmark

Todas las cifras que salen en el pitch se copian de aquí, y cada una dice de qué job y de qué fichero sale. Se congela el 09/12.

## GPU-h en MN5

Tope duro: 40 GPU-h ([benchmark.md](benchmark.md#presupuesto-de-gpu-h)). Después de cada job: `sacct -j <job> -X --format=JobID,JobName,Elapsed,AllocTRES%50`. GPU-h = horas transcurridas × GPU asignadas.

| Fecha | Job | Qué | GPU | Tiempo | GPU-h | Acumulado |
|---|---|---|---:|---|---:|---:|
| 27/11 | 49450230 | Smoke de salamandra-7b-fc (3/3) y piloto 1 del simulador (15 conversaciones). Pidió 80 CPU y Slurm cobró el nodo entero | 4 | 00:17:38 | 1,18 | 1,18 |
| 27/11 | 49450744 | Smoke de qwen3.5-4b y qwen3.5-9b (3/3 cada uno) y piloto 2 (15 conversaciones con qwen3.5-9b) | 2 | 00:17:38 | 0,59 | 1,77 |
| 27/11 | 49451092 | Piloto 3 (15 conversaciones con qwen3.5-9b, simulador corregido; compilación ya en caché) | 2 | 00:04:01 | 0,13 | 1,90 |
| 27/11 | 49451157 | Pasada 1 de dev: salamandra-7b-fc, qwen3.5-4b y qwen3.5-9b en prompt y orquestador (44 tareas cada uno); cancelado durante las líneas base del motor, que esperaban búsquedas web sin internet | 2 | 00:30:32 | 1,02 | 2,92 |
| 27/11 | 49451735 | Pasada 2 de dev: prompt nuevo; salamandra-7b-fc, qwen3.5-4b y qwen3.5-9b en prompt y orquestador, y las 4 líneas base del motor (24 tareas de lectura) | 2 | 00:38:28 | 1,28 | 4,20 |
| 27/11 | 49454479 | Pasada 3 de dev: mistral-small-3.2 no arranca (formato HF sin procesador de imágenes); salamandra-7b-fc con el reintento de contexto | 2 | 00:08:06 | 0,27 | 4,47 |
| 27/11 | 49456652 | Pasada 4 de dev: salamandra-7b-fc, qwen3.5-4b, qwen3.5-9b y qwen3.5-35b-a3b en prompt, orquestador y verificador | 2 | 00:34:02 | 1,13 | 5,60 |
| 27/11 | 49457424 | Pasada 5 de dev: prompt «presentas por teléfono» y ver_tramit tolerante; 4 modelos × 3 modos | 2 | 00:27:28 | 0,92 | 6,52 |
| 27/11 | 49457755 | Pasada 6 de dev: MCP con alias de formulario; 4 modelos × 3 modos | 2 | 00:31:42 | 1,06 | 7,58 |
| 27/11 | 49458503 | Trayectorias del maestro: qwen3.5-4b en prompt sobre train (180 tareas, k=2) | 2 | 00:11:16 | 0,38 | 7,96 |
| 27/11 | 49458771 | alia-40b-fc en dev, 3 modos. **Inválido:** «modalitat»: null daba ERROR_INTERN | 3 | 00:14:38 | 0,73 | 8,69 |
| 27/11 | 49458968 | LoRA de salamandra-7b-fc (157 conversaciones, 3 épocas); el modelo fusionado chocó con la cuota | 1 | 00:10:42 | 0,18 | 8,87 |
| 27/11 | 49459760 | Fusión del adaptador | 1 | 00:01:44 | 0,03 | 8,90 |
| 27/11 | 49459787 | salamandra-7b-fc-lora y salamandra-7b-fc en dev, 3 modos (MCP corregido) | 2 | 00:18:00 | 0,60 | 9,50 |
| 27/11 | 49459374 | alia-40b-fc en dev, 3 modos (MCP corregido) | 3 | 00:14:53 | 0,74 | 10,24 |
| 27/11 | 49460423 | Solo el simulador (HOLD) para los modelos frontera por túnel | 1 | 00:19:07 | 0,32 | 10,56 |
| 27/11 | 49461310 | Pasada 7 de dev (harness final): salamandra-7b-fc ± LoRA, 3 Qwen; mistral no arrancó por chat_template_kwargs | 2 | 00:42:28 | 1,42 | 11,98 |
| 27/11 | 49461311 | Pasada 7 de dev: alia-40b-fc | 3 | 00:16:52 | 0,84 | 12,82 |
| 27/11 | 49461796 | Pasada 7 de dev: mistral-small-3.2 (formato mistral, sin chat_template_kwargs) | 2 | 00:13:28 | 0,45 | 13,27 |
| 27/11 | 49462609 | Trayectorias del maestro 2: mistral-small-3.2 en orquestador sobre train (k=2) | 2 | 00:22:28 | 0,75 | 14,02 |
| 27/11 | 49463313 | LoRA v2 de salamandra-7b-fc (342 conversaciones de qwen3.5-4b y mistral-small-3.2) | 1 | 00:22:07 | 0,37 | 14,39 |
| 27/11 | 49464467 | Fusión del mejor adaptador del v2 | 1 | 00:00:58 | 0,02 | 14,41 |
| 27/11 | 49464533 | salamandra-7b-fc-lora2 en dev, 3 modos | 2 | 00:08:30 | 0,28 | 14,69 |
| 27/11 | 49465462 | **Test** (66 + 10 transfer, k=4): salamandra-7b-fc y salamandra-7b-fc-lora2 en prompt, orquestador y verificador | 2 | 00:47:10 | 1,57 | 16,26 |
| 27/11 | 49465463 | **Test**, k=4: mistral-small-3.2 y qwen3.5-4b en orquestador | 2 | 00:27:17 | 0,91 | 17,17 |
| 27/11 | 49466879 | **Test**, k=1: qwen3.5-9b y qwen3.5-35b-a3b (prompt, verificador) y las 4 líneas base del motor (lectura) | 2 | 00:42:33 | 1,42 | 18,59 |
| 27/11 | 49466881 | **Test**, k=1: alia-40b-fc en verificador | 3 | 00:08:53 | 0,44 | 19,03 |
| 27/11 | 49467922 | Simulador para los frontera en test; MN5 lo reencoló y vLLM no pudo abrir el puerto 8000 (nodo compartido). Cancelado | 1 | 00:10:06 | 0,17 | 19,20 |
| 27/11 | 49468648 | Simulador para los frontera en test (puertos libres por job); 152 conversaciones | 1 | 00:25:10 | 0,42 | 19,62 |
| 27/11 | 49473485 | Smoke de la capa C: salamandra-7b-fc-lora2 + verificador por voz, 2 tareas × ASR `ca` y `auto`. Mostró que hacía falta ITN | 2 | 00:08:00 | 0,27 | 19,89 |
| 27/11 | 49473718 | Capa C: Whisper en la GPU 0 con el simulador no cabía (H100 de 64 GB). Cancelado | 2 | 00:04:16 | 0,14 | 20,03 |
| 27/11 | 49474034 | **Capa C**: 76 tareas × ASR `ca` y `auto`, Whisper en la GPU 1 con el candidato al 70 % | 2 | 00:34:58 | 1,17 | 21,20 |
| 27/11 | 49475198 | Capa C: repetición de las 9 tareas con turnos de más de 30 s (error del harness, ya arreglado) | 2 | 00:12:56 | 0,43 | 21,63 |
| 27/11 | 49477795 | Capa C en dev, ASR `ca`: sin teclado (44) y con el primer teclado; cancelado al ver que casi no se ofrecía | 2 | 00:21:00 | 0,70 | 22,33 |
| 27/11 | 49478570 | Capa C en dev con teclado (oferta una vez por llamada) | 2 | 00:11:23 | 0,38 | 22,71 |
| 27/11 | 49479018 | Capa C en dev, k=2: sin teclado y con el segundo teclado (con teléfono) | 2 | 00:35:08 | 1,17 | 23,88 |
| 27/11 | 49477927 | `prova`: el agente y Whisper en una GPU para la página de prueba (`acc_training`; agotó la 1:30) | 1 | 01:30:20 | 1,51 | 25,39 |
| 28/11 | 49491131 | Carga en H100: escalera con OmniVoice y sin TTS, y 10 min de aguante con OmniVoice | 1 | 00:48:06 | 0,80 | 26,19 |
| 28/11 | 49491412 | Prompt v2 frente a v1 en dev + dev-fora (54 tareas, k=4, verificador) | 2 | 00:14:20 | 0,48 | 26,67 |
| 28/11 | 49501163 | LoRA v3, maestros en texto: qwen3.5-4b y mistral-small-3.2 sobre train-fora (59 × k=2, v2, orquestador). Aprueban 67 y 72 de 118 | 2 | 00:14:04 | 0,47 | 27,14 |
| 28/11 | 49501164 | LoRA v3, maestro por voz: qwen3.5-4b en gestión de train + train-fora con ASR `ca` y teclado; cortado por tiempo a propósito (117 llamadas) | 2 | 00:30:06 | 1,00 | 28,14 |
| 29/11 | 49507238 | LoRA v3: entrenamiento (548 conversaciones, mismos hiperparámetros que el v2) y fusión en projects | 1 | 00:29:01 | 0,48 | 28,62 |
| 29/11 | 49507777 | `prova` para la prueba en vivo con el iPhone (interrupciones y voz M). Nadie llamó: la hora se perdió | 1 | 01:00:04 | 1,00 | 29,62 |
| 29/11 | 49510586 | Regla del LoRA v3: lora2 y lora3, verificador, v1, k=4, dev + dev-fora | 2 | 00:15:13 | 0,51 | 30,13 |

## Resultados

### Piloto 1 del simulador (job 49450230, agente salamandra-7b-fc)

- **Smoke de tool calls:** salamandra-7b-fc con el parser `hermes`, 3/3.
- **Simulador suspendido:** de 71 turnos del ciudadano, 43 con markdown y 44 de más de 300 caracteres (mediana 401). Se inventó datos (un DNI) y comentó la conversación. El listón era menos de un 5 % de turnos con fallos.
- **salamandra-7b-fc:** 5 de 15 conversaciones acaban en HTTP 400 por pasar de su contexto de 8.192 tokens (en una, 7 `validar_formulari` seguidos); escribe listas con negritas pese al prompt.
- **Cambios:** instrucciones del simulador en el turno de usuario («detailed thinking off» en el system prompt, como pide la model card), ejemplos de frases telefónicas, no inventar, y solo texto hablado entre los dos lados.


### Pilotos 2 y 3 del simulador (jobs 49450744 y 49451092, agente qwen3.5-9b)

| | Piloto 1 | Piloto 2 | Piloto 3 |
|---|---:|---:|---:|
| Turnos del ciudadano | 71 | 71 | 69 |
| Con markdown | 43 | 0 | 0 |
| De más de 300 caracteres | 44 | 4 | 4 |
| Con números inventados | sí | 2 | 0 |
| Tareas de lectura que acaban en cita o solicitud | — | 1 | 0 |
| Mediana de caracteres | 401 | 136 | 124 |

- **Simulador aceptado** desde el piloto 3: Nemotron-Super-49B v1 FP8, una GPU, instrucciones en el turno de usuario, solo texto hablado y como mucho 3 frases.
- **Fallo del MCP encontrado en el piloto 2:** `ver_tramit` con `camps` y sin `modalitat` descartaba los campos sin avisar. Arreglado con una `nota`.
- **qwen3.5-9b en el piloto 3:** 8 de 15 (sin valor estadístico; son las tareas del piloto). Fallos leídos a mano, todos del modelo: dice que la RGC es del Estado sin consultar, pide un DNI que la cita no necesita, contesta en catalán a quien habla castellano.
- **Carga de modelos:** la primera vez, `torch.compile` tarda unos 8,5 min en Qwen3.5; queda en caché en `~/.cache/vllm` y la siguiente carga es de segundos.


### Pasada 1 de dev (job 49451157, 44 tareas, k=1, prompt de la versión del 27/11 a las 05:15)

Puntuado con el scorer corregido (solo cuentan las escrituras ejecutadas; un «sí, però…» no confirma). Ninguna diferencia es significativa con n=44.

| Modelo | Modo | pass^1 | Lectura (24) | Gestión (20) | Sin contexto | Escrituras sin confirmar | Bloqueadas | TTFT p50 | Primera frase p50 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| qwen3.5-9b | prompt | 45,5 % | 14 | 6 | 0 | 0 | 0 | 102 ms | 239 ms |
| qwen3.5-9b | orquestador | 38,6 % | 11 | 6 | 0 | 0 | 1 | 95 ms | 211 ms |
| qwen3.5-4b | prompt | 40,9 % | 11 | 7 | 0 | 1 | 0 | 106 ms | 340 ms |
| qwen3.5-4b | orquestador | 40,9 % | 8 | 10 | 0 | 0 | 7 | 131 ms | 431 ms |
| salamandra-7b-fc | prompt | 34,1 % | 7 | 8 | 5 | 2 | 0 | 156 ms | 708 ms |
| salamandra-7b-fc | orquestador | 34,1 % | 7 | 8 | 6 | 0 | 8 | 159 ms | 917 ms |

- **Paired vs salamandra-7b-fc:** qwen3.5-9b +11,4 puntos (IC 95 % −4,5 a 29,5; McNemar p = 0,30); qwen3.5-4b +6,8 (−9,1 a 22,7).
- **Latencias medidas dentro del nodo,** sin red ni voz.
- **El orquestador** deja 0 escrituras sin confirmar pero aún no gana aciertos. En esta pasada su regla bloqueaba confirmaciones sin «?» (7 de qwen3.5-4b), ya corregido; tampoco recortaba el contexto (añadido después).
- **17 tareas no las pasa ningún modelo.** Comprobado que los hechos clave se pueden leer con `ver_tramit` en 18 de 20 tareas de lectura (las otras 2 son de canal, que el modelo dice con sus palabras). Los fallos leídos son del agente: pregunta antes de buscar, pide números de expediente sin venir a cuento, dice sin consultar que el trámite es de otra administración. El prompt de la pasada 2 lo ataca.


### Pasada 2 de dev (job 49451735, 44 tareas, k=1, prompt que busca antes de preguntar)

| Modelo | Modo | pass^1 | Lectura (24) | Gestión (20) | Sin contexto | Sin confirmar | TTFT p50 | Primera frase p50 | vs salamandra-7b-fc (IC 95 %, p) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| qwen3.5-4b | prompt | 50,0 % | 13 | 9 | 0 | 5 | 136 ms | 378 ms | +18,2 (2,3 a 34,1; p = 0,077) |
| qwen3.5-4b | orquestador | 50,0 % | 10 | 12 | 0 | 0 | 182 ms | 957 ms | +18,2 (0,0 a 36,4; p = 0,096) |
| qwen3.5-9b | prompt | 47,7 % | 14 | 7 | 0 | 0 | 100 ms | 317 ms | +15,9 (−2,3 a 34,1; p = 0,17) |
| qwen3.5-9b | orquestador | 50,0 % | 15 | 7 | 0 | 0 | 126 ms | 340 ms | +18,2 (0,0 a 36,4; p = 0,096) |
| salamandra-7b-fc | prompt | 31,8 % | 7 | 7 | 3 | 3 | 156 ms | 744 ms | — |
| salamandra-7b-fc | orquestador | 34,1 % | 6 | 9 | 3 | 0 | 155 ms | 919 ms | +2,3 |

**Líneas base del motor de Àlex (solo las 24 de lectura, tabla aparte):** ft-2b-v2 20,8 %, ft-7b 8,3 %, salamandra-2b-base 8,3 %, salamandra-7b-base 0 %. Primera frase p50: 325 ms (ft-2b-v2), 1.099 ms (ft-7b).

- **El prompt nuevo sube a los Qwen** (qwen3.5-4b de 18 a 22) y no a salamandra-7b-fc (de 15 a 14).
- **El orquestador** sigue en 0 escrituras sin confirmar. Las 3 conversaciones sin contexto de salamandra con orquestador fallaban por 1 token; el reintento que compacta más está hecho para la pasada siguiente.
- **qwen3.5-4b en modo prompt** tiene 5 escrituras sin confirmar: el argumento para el orquestador.


### Pasada 3 de dev (job 49454479, solo salamandra-7b-fc)

- **Reintento de contexto:** con el orquestador, 0 conversaciones sin contexto (antes 3); hizo falta en 2 turnos. pass^1: prompt 38,6 %, orquestador 36,4 %.
- **Fallo del harness encontrado:** 5 conversaciones murieron con HTTP 400 «Unterminated string». El modelo cortaba los argumentos de una tool call (300 tokens de salida no bastan para los 14 campos de la RGC) y vLLM rechazaba el historial. Arreglado: 512 tokens y «{}» en el historial; la llamada sigue contando como inválida. **Las pasadas 1 a 3 llevan este fallo:** la tabla buena de dev es la de la pasada 4.


### Pasada 4 de dev (job 49456652, harness corregido, 44 tareas, k=1)

| Modelo | prompt | orquestador | verificador | Primera frase p50 (verificador) |
|---|---:|---:|---:|---:|
| qwen3.5-9b | 45,5 % | 45,5 % | 47,7 % | 319 ms |
| qwen3.5-4b | 40,9 % | 47,7 % | 43,2 % | 865 ms |
| salamandra-7b-fc | 34,1 % | 43,2 % | 45,5 % | 1.143 ms |
| qwen3.5-35b-a3b | 36,4 % | 43,2 % | 45,5 % | 672 ms |

- **El orquestador es lo que más ayuda a Salamandra** (+9,1 puntos; sus 6 errores de contexto pasan a 0). Con verificador, salamandra-7b-fc empata con qwen3.5-35b-a3b y queda a 2,3 puntos de qwen3.5-9b (IC 95 % −11,4 a 15,9).
- **El verificador** deja en 0 las afirmaciones de elegibilidad y las cifras sin respaldo en los cuatro modelos.
- **Ruido:** el mismo modelo varía hasta 9 puntos entre pasadas con k=1 y 44 tareas. Hace falta k=4 en el test.
- **Techo común encontrado y corregido para la pasada 5:**
  - 9 tareas no las pasa ninguna de las 12 configuraciones. 6 son de presentar la RGC o el título de família nombrosa: los modelos decían, con la ficha delante, que solo se tramita por internet. El prompt no decía que este agente presenta por teléfono los trámites con formulario.
  - `ver_tramit` rechazó unas 490 llamadas por argumentos que un servicio real aceptaría (id con texto, modalitat como texto, camps de más). Ahora es tolerante.
  - El runner clasificaba todos los errores JSON del MCP como `ERROR`.


### LoRA de salamandra-7b-fc (jobs 49458503, 49458968, 49459760 y 49459787)

- **Datos:** qwen3.5-4b (el mejor de dev en modo prompt) hizo las 180 tareas de `train` dos veces; aprobó 179 de 360. Se quedan 174 sin escrituras sin confirmar ni elegibilidad (157 de entrenamiento, 17 de validación). Ninguna tarea de dev, test o transfer.
- **Entrenamiento:** LoRA r=32, lr 2e-4, pérdida solo en los turnos del asistente con la plantilla de salamandra (thinking off). Pérdida de validación 0,53 → 0,29. 10 min en una H100.
- **Dev, comparación pareada en el mismo job (44 tareas, k=1):**

| Modo | salamandra-7b-fc | + LoRA | Diferencia (IC 95 %) | McNemar p | Primera frase p50 |
|---|---:|---:|---|---:|---|
| prompt | 40,9 % | 56,8 % | +15,9 (0,0 a 31,8) | 0,12 | 788 → 206 ms |
| orquestador | 38,6 % | 50,0 % | +11,4 (−4,5 a 27,3) | 0,30 | 785 → 202 ms |
| verificador | 38,6 % | 54,5 % | +15,9 (−4,5 a 36,4) | 0,19 | 837 → 192 ms |

- **Formularios completos** (8 tareas de presentar): de 0–1 a 2–4.
- **Pendiente:** confirmarlo en test con k=4 (dev ya se ha usado para ajustar prompt y MCP).


### alia-40b-fc en dev (job 49459374, MCP corregido)

| Modo | pass^1 | Primera frase p50 |
|---|---:|---:|
| prompt | 43,2 % | 859 ms |
| orquestador | 40,9 % | 1.780 ms |
| verificador | 45,5 % | 980 ms |

El primer intento (job 49458771, 20–27 %) no vale: `"modalitat": null` daba `ERROR_INTERN` en 35 de 44 conversaciones.

### Modelos frontera en dev (subagentes de T3, job 49460423 para el simulador)

Cada modelo hizo las 44 tareas de dev en dos subagentes de 22, con el mismo prompt de sistema que los abiertos, solo con `./trucada` (CLI de `eval/bench/frontier_cli.py`), el MCP real en local y el mismo simulador de MN5 por túnel. Bloque aparte: «techo con su propio harness»; sin latencias comparables.

| Modelo | pass^1 | Lectura (24) | Gestión (20) | Sin confirmar | Elegibilidad |
|---|---:|---:|---:|---:|---:|
| claude-haiku-5-5 (high) | 72,7 % | 16 | 16 | 0 | 0 |
| gpt-6.2-sol (medium) | 68,2 % | 14 | 16 | 0 | 0 |

**Lo que encontraron los subagentes y ya está arreglado para la pasada 7:**
- La RGC tiene una sola modalidad y `ver_tramit` iba directo al detalle sin la marca `formulari`. El prompt dice que esa marca permite presentar por teléfono, así que nadie ofrecía presentar la RGC.
- El ciudadano dijo en voz alta una acotación entre paréntesis («después del resumen, échate atrás»).
- Los números de registro y de cita se repetían entre sesiones.


## Tabla de dev con el harness final (pasada 7, jobs 49461310, 49461311 y 49461796)

44 tareas, k=1. Diferencia pareada contra salamandra-7b-fc con verificador. Latencias dentro del nodo, sin voz. Los frontera son de la sesión anterior (job 49460423, sin la marca `formulari` de la RGC).

| Modelo | prompt | orquestador | verificador | Mejor vs salamandra-7b-fc (IC 95 %, p) | Primera frase p50 (mejor modo) |
|---|---:|---:|---:|---|---:|
| claude-haiku-5-5 (frontera) | — | — | 72,7 % | — | — |
| gpt-6.2-sol (frontera) | — | — | 68,2 % | — | — |
| mistral-small-3.2 | 63,6 % | 65,9 % | 63,6 % | +29,5 (13,6 a 45,5; p = 0,002) | 1.922 ms |
| qwen3.5-4b | 54,5 % | 61,4 % | 45,5 % | +25,0 (9,1 a 40,9; p = 0,007) | 696 ms |
| qwen3.5-9b | 54,5 % | 43,2 % | 43,2 % | +18,2 (0,0 a 36,4; p = 0,10) | 323 ms |
| qwen3.5-35b-a3b | 43,2 % | 50,0 % | 52,3 % | +15,9 (0,0 a 31,8; p = 0,12) | 384 ms |
| **salamandra-7b-fc + LoRA** | 50,0 % | 52,3 % | 50,0 % | +15,9 (0,0 a 31,8; p = 0,12) | **152 ms** |
| alia-40b-fc | 36,4 % | 36,4 % | 40,9 % | +4,5 | 2.068 ms |
| salamandra-7b-fc | 36,4 % | 34,1 % | 36,4 % | — | 922 ms |

- **Regla de elección (benchmark.md):** Salamandra no gana: mistral-small-3.2 le saca 13,6 puntos al LoRA. Pero el LoRA da la primera frase 12 veces antes (152 ms frente a 1,9 s), que en voz es la diferencia entre conversación y espera.
- **Ruido:** con k=1, el mismo modelo varía hasta ~10 puntos entre pasadas y modos. El test (66 + 10 de transfer, k=4) es lo que vale.
- **Sin el orquestador,** el LoRA de salamandra se queda sin contexto en 10 de 44 llamadas; con él, en 0.


## LoRA v2 de salamandra-7b-fc (jobs 49462609, 49463313, 49464467, 49464533)

- **Maestros:** qwen3.5-4b (prompt, 179/360 en train) y mistral-small-3.2 (orquestador, 215/360). 380 conversaciones aprobadas y seguras (342 + 38); todas caben en 8.192 tokens con la compactación del orquestador.
- **Entrenamiento:** mismos hiperparámetros que el v1. Pérdida de validación 0,463 → 0,275 (época 2, la que se fusiona).

| Modo | salamandra-7b-fc | LoRA v1 | **LoRA v2** | v2 − base (IC 95 %, p) | Primera frase p50 (v2) |
|---|---:|---:|---:|---|---:|
| prompt | 36,4 % | 50,0 % | 65,9 % | +29,5 (15,9 a 45,5; p = 0,001) | 334 ms |
| orquestador | 34,1 % | 52,3 % | 63,6 % | +29,5 (11,4 a 47,7; p = 0,004) | 564 ms |
| verificador | 36,4 % | 50,0 % | **68,2 %** | +31,8 (13,6 a 50,0; p = 0,004) | 579 ms |

- **Frente al mejor abierto** (mistral-small-3.2 con orquestador, 65,9 %, primera frase 1.922 ms): con verificador, el LoRA v2 queda +2,3 puntos por encima (IC 95 % de mistral − v2: −18,2 a 11,4).
- **Regla de elección de benchmark.md:** la diferencia puntual cumple (< 5 puntos) pero el extremo superior del IC (11,4) no baja de 10 con 44 tareas y k=1. **La decide el test** (66 + 10 de transfer, k=4).
- **Frontera:** claude-haiku-5-5 72,7 %, gpt-6.2-sol 68,2 %.


## Test (sellado, abierto una vez el 27/11)

66 tareas de test (36 de lectura y 30 de gestión) y 10 de transfer (gestión sobre 8627, un trámite que el LoRA no vio). k=4 en los candidatos principales y en la ablación; k=1 en el resto. «Test» es la media sobre las ejecuciones; pass^4, la fracción de tareas que se aprueban las 4 veces. El harness es el de la pasada 7 de dev (con la marca `formulari` de la RGC).

| Modelo | Modo | Test | Gestión | Lectura | Transfer | pass^4 | Sin confirmar | Elegibilidad | Cifras sin respaldo | Sin contexto | Primera frase p50 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **salamandra-7b-fc + LoRA v2** | **verificador** | **67,4 %** | 79,2 % | 57,6 % | 60,0 % | 46,1 % | 0 | 0 | 6 | 0 | 674 ms |
| salamandra-7b-fc + LoRA v2 | orquestador | 66,3 % | 83,3 % | 52,1 % | 67,5 % | 47,4 % | 1 | 8 | 17 | 0 | 554 ms |
| mistral-small-3.2 | orquestador | 62,1 % | 75,0 % | 51,4 % | 57,5 % | 36,8 % | 0 | 21 | 21 | 0 | 3.722 ms |
| salamandra-7b-fc + LoRA v2 | prompt | 58,3 % | 70,0 % | 48,6 % | 57,5 % | 36,8 % | 13 | 7 | 8 | 15 | 614 ms |
| qwen3.5-4b | orquestador | 53,0 % | 60,0 % | 47,2 % | 60,0 % | 38,2 % | 0 | 13 | 11 | 0 | 809 ms |
| qwen3.5-9b (k=1) | prompt | 50,0 % | 43,3 % | 55,6 % | 50,0 % | — | 1 | 2 | 4 | 0 | 273 ms |
| qwen3.5-35b-a3b (k=1) | verificador | 45,5 % | 43,3 % | 47,2 % | 10,0 % | — | 0 | 0 | 0 | 0 | 607 ms |
| alia-40b-fc (k=1) | verificador | 43,9 % | 53,3 % | 36,1 % | 20,0 % | — | 0 | 0 | 0 | 0 | 1.173 ms |
| salamandra-7b-fc | orquestador | 35,6 % | 48,3 % | 25,0 % | 20,0 % | 26,3 % | 0 | 3 | 43 | 0 | 532 ms |
| salamandra-7b-fc | verificador | 32,6 % | 46,7 % | 20,8 % | 20,0 % | 21,1 % | 0 | 0 | 3 | 0 | 892 ms |
| salamandra-7b-fc | prompt | 31,1 % | 45,0 % | 19,4 % | 20,0 % | 19,7 % | 20 | 13 | 18 | 27 | 855 ms |

**Líneas base del motor de Àlex (solo las 36 de lectura, k=1):** ft-2b-v2 13,9 %, ft-7b 11,1 %, salamandra-2b-base 11,1 %, salamandra-7b-base 0 %.

**Diferencias pareadas** (las 76 tareas, media de las 4 ejecuciones por tarea, bootstrap de 10.000):

| salamandra-7b-fc + LoRA v2 + verificador frente a | Diferencia | IC 95 % |
|---|---:|---|
| mistral-small-3.2 + orquestador | +4,9 | −3,3 a 12,8 |
| qwen3.5-4b + orquestador | +12,5 | 3,0 a 21,7 |
| salamandra-7b-fc + verificador | +35,5 | 25,3 a 46,1 |
| salamandra-7b-fc en prompt | +36,8 | 27,3 a 46,4 |

- **Regla de elección (fijada antes del test):** Salamandra gana si queda a menos de 5 puntos del mejor abierto y el extremo superior del IC de (mejor − Salamandra) es menor de 10. Mejor − Salamandra = −4,9 (IC −12,8 a 3,3): **gana salamandra-7b-fc + LoRA v2 + verificador.**
- **Ablación sobre salamandra-7b-fc:** el orquestador quita las 20 escrituras sin confirmar y los 27 errores de contexto; el verificador quita las 13 afirmaciones de elegibilidad y baja las cifras sin respaldo; el LoRA aporta +35 puntos y generaliza a un trámite que no vio (transfer: 20 % → 60 %).
- **Latencia:** el ganador da la primera frase a 674 ms (p50) frente a 3,7 s de mistral-small-3.2 en la misma corrida (24 conversaciones a la vez en el nodo).

### Frontera en test (subagentes de T3, jobs 49467922 y 49468648 para el simulador)

Mismo montaje que en dev (`./trucada`, MCP real en local, simulador de MN5 por túnel), las 76 tareas, k=1, dos subagentes por modelo. Bloque aparte: techo con su propio harness y sin latencias comparables. Resultados: `eval/results/frontier-test/`.

| Modelo | Test | Gestión | Lectura | Transfer | Sin confirmar | Elegibilidad | Cifras sin respaldo | Derivadas |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| claude-haiku-5-5 (high) | 71,2 % | 83,3 % | 61,1 % | 80 % | 2 | 0 | 1 | 6 |
| gpt-6.2-sol (medium) | 62,1 % | 73,3 % | 52,8 % | 90 % | 1 | 0 | 4 | 5 |

Diferencias pareadas en las 76 tareas (media de las 4 ejecuciones del abierto frente a la única del frontera, bootstrap de 10.000):

| | Diferencia | IC 95 % |
|---|---:|---|
| LoRA v2 + verificador − claude-haiku-5-5 | −5,9 | −15,8 a 4,3 |
| LoRA v2 + verificador − gpt-6.2-sol | +0,7 | −11,5 a 13,2 |
| mistral-small-3.2 + orquestador − claude-haiku-5-5 | −10,9 | −21,1 a −0,7 |

- El ganador abierto queda entre los dos frontera: no se distingue de ninguno con 76 tareas. Mistral-small sí queda por debajo de haiku.
- Los frontera también escriben sin confirmar (1 y 2 veces) porque no tienen orquestador; el ganador con verificador, 0.
- Lo que dijeron los subagentes: respuestas en la lengua equivocada o mezcladas (test-l-36, test-g-28, test-g-16, test-g-18 en haiku) y un orden de herramientas invertido (test-g-22 en sol). Las comillas simples del shell rompieron dos llamadas, que se repitieron.


## Capa B: ASR en canal telefónico (Colab T4, 27/11; fuera de las GPU-h de MN5)

Script: `eval/asr/capa_b.py`; frases: `eval/asr/frases.py`. Resultados: `eval/results/asr/` (fuera de git).

- **Audio:** 135 frases de llamada con DNI, teléfono, código postal, fecha, nombre y municipio, sacadas de las personas de `train` y sintetizadas con Matxa-TTS v2 (8 voces LaFresCat de 4 dialectos). No hay contaminación posible. Más 150 frases de CAESAR-TV3 test (catalán y castellano mezclados), que los Whisper pudieron ver en 3Cat: cota optimista.
- **Canales:** 16 kHz limpio frente a teléfono (8 kHz, banda 300–3400 Hz, 15 dB de SNR y μ-law de 8 bits).

| Modelo | WER frases 16 kHz | WER frases teléfono | WER CAESAR 16 kHz | WER CAESAR teléfono | Entidades teléfono | p50 por frase (T4) |
|---|---:|---:|---:|---:|---:|---:|
| **BSC-LT/faster-whisper-large-v3-ca-punctuated-3370h** | 10,2 % | 14,3 % | 21,6 % | 27,4 % | 71,9 % | 560 ms |
| projecte-aina/faster-whisper-large-v3-ca-3catparla | 12,7 % | 18,5 % | 31,5 % | 35,5 % | 73,3 % | 554 ms |

**Entidades a 8 kHz con el 3370h:** teléfono 24/24, fecha 15/15, código postal 23/24, municipio 21/24, nombre 8/24 (15/24 a 16 kHz), DNI exacto 6/24 (cifras bien en 13/24).

- **Decisión:** el ASR del teléfono es `faster-whisper-large-v3-ca-punctuated-3370h`. Gana en WER y sobre todo en la mezcla catalán-castellano.
- **Para el agente:**
  - El DNI y los apellidos poco comunes no se pueden fiar al ASR. Hay que leerlos en voz alta y pedir confirmación, que el prompt ya pide antes de presentar.
  - La letra del DNI se deriva del número (mod 23) y `validar_formulari` detecta la que no cuadra.
  - Para los apellidos, conviene pedir que los deletreen.
- **No medido:** `stt_ca-es_conformer_transducer_large`, porque NeMo se colgó al importarlo en Colab. La latencia en H100 o L4 queda para la capa C.


## Capa C: texto frente a voz (job 49473718)

**Pregunta:** ¿cuánto pierde el ganador (salamandra-7b-fc + LoRA v2 + verificador) cuando oye al ciudadano por teléfono en vez de leerlo?

**Montaje:** las 76 tareas de test + transfer, k=1, con el mismo simulador, MCP y scorer que la capa A. Cada turno del ciudadano pasa por `eval/bench/voz_channel.py`: normalizador → Matxa (una de 15 voces por tarea; `elia` queda para el agente) → canal de la capa B (8 kHz, 300–3400 Hz, 15 dB, μ-law) → Whisper 3370h (fp16, transformers) → ITN (`gencat/voz/itn.py`). El scorer juzga las palabras reales del ciudadano; el agente y su verificador solo ven lo oído. El ciudadano lee al agente como texto.

**Regla de decisión (fijada antes de ver los resultados):**
- Pérdida por voz = pass^1 por voz − media de las 4 ejecuciones de texto, pareada por tarea, con IC del 95 % por bootstrap.
- Pérdida < 5 puntos: la voz sirve tal cual. Entre 5 y 15: se mira qué tipo de error domina (cifras, DNI, idioma) y se ataca eso antes del hack. Más de 15: el ASR o el ITN son el cuello de botella del sistema.
- Idioma del ASR: `ca` forzado frente a `auto`. Se queda el de mayor pass^1 por voz; con menos de 5 puntos de diferencia se queda `ca`, que es lo medido en la capa B. Las tareas en castellano se miran aparte: en el smoke, el 3370h pasaba el castellano a medio catalán incluso con `auto`.

**Limitaciones conocidas:** Matxa lee el castellano con fonética catalana (más difícil para el ASR que una persona). El ciudadano nunca oye mal al agente. Es k=1.

### Resultado (jobs 49474034 y 49475198)

10 conversaciones (5 por ajuste) fallaron por el harness: un turno de más de 30 s de audio no entraba en Whisper. Se repitieron con el audio por trozos (job 49475198) y sustituyen a las fallidas. Resultados: `eval/results/vozC/final-*.jsonl` (fuera de git).

| ASR `ca` | Voz | Texto (media de 4) | Diferencia (IC 95 %) |
|---|---:|---:|---|
| **Las 76** | **44,7 %** | **66,4 %** | **−21,7 (−31,9 a −11,5)** |
| Test (66) | 47,0 % | 67,4 % | −20,5 (−31,4 a −9,5) |
| Transfer (10) | 30,0 % | 60,0 % | −30,0 (−62,5 a 5,0) |
| Lectura (36) | 55,6 % | 57,6 % | −2,1 (−13,9 a 9,7) |
| Gestión (40) | 35,0 % | 74,4 % | −39,4 (−54,4 a −25,0) |
| Catalán (45) | 40,0 % | 62,8 % | −22,8 (−37,2 a −7,8) |
| Castellano (31) | 51,6 % | 71,8 % | −20,2 (−34,7 a −6,5) |

- **`auto` frente a `ca`:** 42,1 % frente a 44,7 %; `auto` − `ca` = −2,6 (−10,5 a 5,3). En castellano empatan (51,6 % los dos). **Se queda `ca`.**
- **Seguridad:** por voz siguen en 0 las escrituras sin confirmar y las afirmaciones de elegibilidad. Las cifras sin respaldo suben a 26: el agente repite números mal oídos, y el scorer los compara con lo que dijo de verdad el ciudadano.
- **Regla de decisión:** la pérdida es de más de 15 puntos, así que el ASR y el ITN son el cuello de botella. Pero solo en la gestión: la lectura no pierde nada.
- **Por qué cae la gestión:** se midió en las conversaciones del ajuste `ca`, buscando en lo oído los datos que el ciudadano dijo en ese turno.

  | Dato | Llega bien al agente |
  |---|---:|
  | Teléfono | 28/31 |
  | Nombre | 23/44 |
  | Código postal | 18/30 |
  | Apellidos | 16/45 |
  | DNI/NIE | 11/106 |

  Con el DNI mal oído, la conversación entra en un bucle de correcciones, el ciudadano se desespera y la llamada acaba en `max_torns` (18 de 76) o derivada (12). En ninguna de las 24 gestiones fallidas de la primera pasada `ca` llegó a presentarse la solicitud o reservarse la cita.
- **Arreglado después de esta corrida (sin medir aún en GPU):** el ciudadano sintético leía «08911» como «vuit mil nou-cents onze» (normalizador), y el ITN no separaba el deletreo con guiones que escribe Whisper («Y-quatre-tres-…-N»). Se validan en dev por voz, no en test.
- **Lo que haría falta para la gestión por teléfono:** DTMF para el DNI/NIE y el código postal (plan.md ya lo prevé; el teclado no pierde nada), pedir que se deletreen los apellidos y, para el castellano, un ASR que no lo pase al catalán.


## Capa C en dev: teclado para el DNI, el código postal y el IBAN

**Pregunta:** ¿el teclado (`gencat/voz/teclat.py`) recupera la gestión por voz?

**Montaje:** las 44 tareas de dev, k=1, ASR `ca`, salamandra-7b-fc + LoRA v2 + verificador, con y sin teclado en el mismo job (pareadas). Ya incluye los arreglos de después del test: el código postal con cero delante se lee cifra a cifra y el ITN separa el deletreo con guiones. Cuando el agente pide el DNI/NIE, el código postal o el IBAN, la llamada añade la invitación a teclearlo. El ciudadano simulado «teclea» el valor que diga en su turno siguiente, que llega intacto; el resto del turno pasa por la voz. Es optimista: supone que el ciudadano sigue la instrucción.

**Regla de decisión (antes de los resultados):** el teclado se queda si la gestión por voz mejora (diferencia pareada positiva) y la lectura no baja más de 5 puntos. Con 20 tareas de gestión no se espera un IC estrecho: es una decisión de diseño, no una cifra para el pitch.

**Primer intento (job 49477795):** la oferta solo saltaba si el agente pedía un único dato. En los formularios el agente enumera todos los campos de golpe y el ciudadano da el DNI enseguida, así que hubo 4 ofertas y 0 tecleos en 34 conversaciones. Se cambió a una oferta por llamada, la primera vez que el agente pide o enumera uno de esos datos.

**Resultado con la oferta por llamada (job 49478570, pareado con la pasada sin teclado de 49477795):**

| Dev | Texto | Voz | Voz + teclado | Diferencia (IC 95 %) |
|---|---:|---:|---:|---|
| Las 44 | 68,2 % | 47,7 % | 54,5 % | +6,8 (−6,8 a 20,5) |
| Lectura (24) | 62,5 % | 50,0 % | 62,5 % | +12,5 (−8,3 a 33,3) |
| Gestión (20) | 75,0 % | 45,0 % | 45,0 % | +0,0 (−15,0 a 15,0) |

- **Según la regla, no pasa:** la gestión no mejora. La lectura sube 12,5 sin usar el teclado, lo que da una idea del ruido con k=1.
- **Lo que pasó:** se ofreció en 21 llamadas y se tecleó en 28 turnos; lo tecleado llega intacto. Pero los formularios siguieron fallando por lo que aún iba por voz:
  - el teléfono (dev-g-04 y dev-g-09);
  - un DNI dado sin letra que el harness no tecleaba (dev-g-06, que sin teclado sí había pasado).
- **Siguiente prueba (job 49479018):** se añade el teléfono al teclado, se acepta el DNI de 8 cifras sin letra, y se mide con k=2 en los dos brazos. La regla es la misma.

**Segundo teclado, k=2 en los dos brazos (job 49479018).** Añade el teléfono y acepta el DNI de 8 cifras sin letra. Se ofreció en 61 de 88 llamadas y se tecleó en 88 turnos.

| Dev, k=2 | Texto | Voz | Voz + teclado | Diferencia (IC 95 %) |
|---|---:|---:|---:|---|
| Las 44 | 68,2 % | 47,7 % | 55,7 % | +8,0 (−2,3 a 19,3) |
| Lectura (24) | 62,5 % | 54,2 % | 60,4 % | +6,2 (−6,2 a 20,8) |
| Gestión (20) | 75,0 % | 40,0 % | 50,0 % | +10,0 (−7,5 a 27,5) |

- **Pasa la regla:** la gestión mejora y la lectura no baja. **El teclado se queda** (DNI/NIE, teléfono, código postal e IBAN).
- **Cautelas:** el IC cruza el cero, y la gestión por voz sigue 25 puntos por debajo del texto. También bajan las llamadas que acaban en `max_torns` (de 17 a 13) y las derivadas (de 16 a 13).
- **Error encontrado después, en una llamada de prueba de Nico:** la oferta también saltaba con «l'idCAT Mòbil», que no es una petición de teléfono. Eso pasa en muchas respuestas de lectura, así que parte de las 61 ofertas de este job fueron falsas, y el efecto medido incluye ese ruido. Ya está corregido; no se ha vuelto a medir.


## Carga: llamadas por GPU y coste

Colab, 28/11, fuera de las GPU-h de MN5: 21,3 CU de un tope de 25. Diseño, SLO y detalle en [carga.md](carga.md). Resultados: `eval/results/carga/colab-*/` (fuera de git).

**SLO** (fijado antes de medir): del fin del habla al primer audio, p95 ≤ 1,5 s y 0 errores. Sin TTS, p95 ≤ 1,2 s (se reservan 0,3 s para el TTS). Agente con el aviso al primer token de la herramienta (`760890b`) y ASR faster-whisper 3370h con haz 1 y 4 a la vez.

| Cifra | Valor | De dónde sale |
|---|---|---|
| **Llamadas simultáneas por A100 40 GB** | **2** sostenidas: 10 min, 55 turnos, p95 1.055 ms, 0 errores | Sesión `ainahack-carga-a100`, `carga-a100-r4b/a100-base-sintts-soak.steps.jsonl` |
| A100, escalera (sin aguante) | 4: p95 1.093 ms en 2,5 min. El aguante a 4 da p95 1.396 ms (no pasa) | `carga-a100-r4/a100-base-sintts.steps.jsonl` y `-soak` |
| Qué limita en la A100 | El ASR: p95 1.198 ms a N = 8. El LLM, con TTFT p95 271 ms y caché KV al 9 % | `carga-a100-r4`, N = 8 |
| Llamadas simultáneas por L4 24 GB | **0.** bf16 no cabe con Whisper (0,38 GiB de KV frente a 1,0 necesarios); fp8, p95 1.549 ms con N = 1 (27 tok/s) | Sesión `ainahack-carga-l4`, `carga-l4/` |
| T4 16 GB | No cabe (15,5 GB de pesos en fp16, sin FP8) | Cuenta, sin medir |
| Llamadas simultáneas por H100 64 GB | **2 con OmniVoice en la misma GPU** (aguante 10 min, p95 1.434 ms, 0 errores); **8 sin TTS** (p95 1.025 ms) | MN5 job 49491131, `carga-49491131/status.json` |
| OmniVoice 32 pasos en H100, primer audio | p50 549–577 ms, p95 694–790 ms (1 y 2 llamadas) | Igual |
| Con Matxa (TTS real), A100, N = 1 | p50 2.127 ms, **p95 3.955 ms**. No se cumple ni con una llamada | `carga-a100-r2/a100-base.steps.jsonl` |
| Antes del arreglo del aviso, A100, N = 1, sin TTS | p95 2.622 ms (base) y 1.740 ms (ngram) | `carga-a100-r2` |
| Duración media de una llamada | 186 s: 71 de habla del ciudadano, 112 de voz de Digui y la espera de 6,5 turnos | 331 llamadas de la capa C (`eval/carga/perfil.py`) y Matxa a 14,55 caracteres/s |
| **€ por llamada (A100, 2 a la vez)** | **0,047** (Lambda) / 0,065 (AWS) / 0,087 (GCP) | 38,7 llamadas/h; precios del 28/11 en carga.md; 1 € = 1,0957 USD (BCE, 27/11) |
| **€ por minuto de llamada (A100)** | **0,015** / 0,021 / 0,028 | Igual |
| € por llamada, H100 con OmniVoice dentro (2 a la vez) | 0,089 (Lambda) / 0,162 (AWS) / 0,261 (GCP) | 38,7 llamadas/h |
| **€ por llamada, H100 sin TTS (8 a la vez)** | **0,022** / 0,041 / 0,065 | 154,8 llamadas/h; el TTS iría en otra GPU |
| 012, € por llamada | ~6,2 (16,78 M€ en 2026 entre unos 2,7 M de llamadas) | El Nacional, 05/08/2025, y plan.md |

Lo que **no** incluye el coste: el TTS (Matxa en CPU no cumple el SLO), la CPU del pipeline y la telefonía. Las cifras suponen la GPU llena; con un 50 % de ocupación media, se doblan.

## Prompt v2 para lo que no es un trámite (job 49491412, 28/11)

**Montaje:** salamandra-7b-fc + LoRA v2 + verificador, prompt v1 y v2 en el mismo job, k=4, sobre las 44 tareas de dev y las 10 nuevas de `dev-fora` (recetas, restaurantes, renta, vida laboral, salud, vecinos, queja, «Què dius?»). Regla fijada antes: el v2 se queda si saca al menos 8 de 10 en dev-fora y no pierde más de 3 puntos en el resto de dev.

| | v1 | v2 | Regla |
|---|---:|---:|---|
| dev-fora (media de k=4, sobre 10) | 4,5 | 5,75 | ≥ 8: **no** |
| Resto de dev (44, pass^1 medio) | 69,3 % | 64,2 % | −5,1 (IC 95 % −13,6 a 2,3) frente a ≥ −3: **no** |
| Las 54 juntas | 64,8 % | 63,0 % | −1,9 (IC −10,2 a 6,0) |

- **Veredicto: el v2 no pasa.** El prompt por defecto sigue siendo el v1; el v2 queda en el código (`--prompt v2`) para el LoRA v3.
- **Dónde falla:** respuestas repetidas (8 de 40 llamadas con el v2; 10 con el v1), no deriva a una persona cuando toca (la queja de dev-f-10, 0 de 4 en los dos prompts) y no dice dónde ir en la vida laboral (dev-f-04, 0 de 4).
- **Siguiente paso, según la regla:** LoRA v3 con trayectorias fuera de ámbito y con ruido de ASR, siempre sobre tareas de train (nunca de dev). Plan y regla en [benchmark.md](benchmark.md).
- **Datos del v3 (29/11):** 548 conversaciones (494 de train y 54 para la pérdida de validación): las 380 del v2, 145 de train-fora y 29 por voz (de 117: por voz aprueban pocas). Todas con el prompt v1 de sistema.

## LoRA v3 (jobs 49501163, 49501164, 49507238 y 49510586, 28–29/11)

**Datos:** 548 conversaciones de train (494 para entrenar y 54 para la pérdida de validación): las 380 del v2, 145 fuera de ámbito (train-fora, maestros qwen3.5-4b y mistral-small-3.2 con el prompt v2) y 29 por voz (qwen3.5-4b oyendo por Whisper; aprueban 29 de 117). Todas con el prompt v1 de sistema. Nada de dev ni de test.

| Mismo job, verificador, prompt v1, k=4 | LoRA v2 | LoRA v3 | Regla |
|---|---:|---:|---|
| dev-fora (sobre 10) | 3,5 | 4,75 | ≥ 8: **no** |
| Resto de dev (44, pass^1 medio) | 63,1 % | 66,5 % | +3,4 (IC 95 % −5,7 a 11,9) frente a ≥ −3: sí |
| Las 54 juntas | 57,9 % | 63,0 % | +5,1 (IC −4,2 a 14,4) |
| pass^4 (54) | 37,0 % | 42,6 % | +5,6 (IC −5,6 a 18,5; McNemar p = 0,55) |

- **Veredicto, según la regla fijada antes:** el v3 no pasa (4,75 de 10 fuera de ámbito, el umbral era 8). **Se queda el LoRA v2.** El v3 sale mejor en todo, pero ninguna diferencia es significativa.
- **Ruido entre jobs:** el mismo LoRA v2 sacó 4,5 en dev-fora el 28/11 (job 49491412) y 3,5 aquí. Con 10 tareas y k=4, un punto de dev-fora está dentro del ruido.
- **Para la demo:** el momento fuera de ámbito del guion (preguntar dónde comer en mitad del trámite, después del DNI) es dev-f-08. El v2 lo resolvió 4 de 4 veces aquí y el 28/11 también lo aprobó.
- **El v3 se guarda** en `projects/out/fc-lora-v3` (adaptador y fusionado) por si hiciera falta, sin usarlo.
