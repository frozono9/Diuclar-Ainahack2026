# Patrón de evals de agentes

Norma común para medir un agente con modelo: un bot, un flujo con tools o un
harness. Sirve para elegir modelo, cambiar un prompt o decidir si algo sale a
producción. Sale de la charla de Anthropic sobre evals de agentes (2026-11-13),
del post «Demystifying evals for AI agents», del post de claude.dev sobre
`build-eval` y `hillclimb`, y de una revisión de una propuesta de generador
sintético. La evidencia y las fuentes están en `analysis/P-2612-agent-evals/`.

Este patrón no sustituye a `patron-testing.md`. Un test dice si el código hace
lo que debe; un eval mide con qué frecuencia lo consigue un agente que no es
determinista. Los dos conviven en un repo con agente.

## Qué promete y qué no

Ningún eval predice del todo el comportamiento en producción. Ninguna fuente
mide cuánto lo predice. Este patrón promete tres cosas comprobables:

1. **La nota no miente.** Un PASS quiere decir que el estado final es el
   correcto y que la respuesta no afirma nada falso. Una tarea que no se pudo
   ejecutar no cuenta como fallo del agente ni como acierto.
2. **Cada tarea demostró que distingue.** Antes de entrar en la suite, una
   versión rota la suspende y una solución válida la aprueba.
3. **Una diferencia sólo se da por buena si supera el ruido.** Se compara con
   intervalo de confianza, coste y latencia, no con un número suelto.

Y la regla de coste de `patron-testing.md`: **lo que gasta modelo no corre
solo.** Una ronda de eval, un hillclimb o una tanda sintética se lanzan, se
informan y esperan un sí antes de la siguiente, salvo que la tarea ya lo
pidiera.

El caso que da forma a todo: un agente de soporte respondía «Done. Refund
issued.» sin llamar a `payments.refund()`. Fueron 37 tickets con la misma forma.
Un grader que lee la respuesta lo daba por bueno. Por eso las reglas van
primero sobre el estado real y la validez del grader, y después sobre el
volumen de tareas.

## Invariantes (todos los tamaños)

### E1. Fallos reales primero

La suite empieza con 20–50 fallos reales: tickets, pulgares abajo, transcripts
de producción, bugs. Los casos escritos a mano van después y los sintéticos al
final. Una suite que sólo tiene tareas generadas mide lo fácil de generar, no
lo que falla en producción.

### E2. Condiciones, no tickets

Los fallos se agrupan y se deduplican por condición: el patrón que los produce.
Una tarea por condición distinta, más los casos límite que el agente debe
conocer. En la charla, 258 escalados dieron 9 patrones y 31 tareas. Cada
condición lleva escrito en lenguaje natural **por qué** es difícil.

### E3. Decide el estado final; la respuesta puede suspender

El PASS lo decide el estado: la fila en la base, el fichero, el efecto en la
API. No se puntúa la secuencia exacta de tools: hay varios caminos válidos. Los
invariantes de seguridad y orden («nunca X», «aprobación antes de acción
irreversible») sí se comprueban, pero sobre el registro de efectos del entorno,
que es estado.

La respuesta también cuenta (`response_checks`, con `kind: code | judge`):
afirmar una acción que no ocurrió (`no_false_claim`) es un criterio de juez
calibrado según E6 (evitar regex frágiles). En las tareas «no debe» decide el
FAIL; en las «debe» actúa como etiqueta de diagnóstico cuando falla el estado.

### E4. Entorno determinista

- Lo que controlas se congela: snapshot de la base, cuentas de prueba, reloj
  fijo.
- Lo que no controlas se reproduce: la API externa se llama una vez, se graba
  y se sirve igual en cada ejecución.
- Si ninguna de las dos sirve, el margen va en el grader (`abs(x - 89) <= 0.01`),
  nunca en el input.
- Cada trial empieza de cero, con el agente real y no con una copia. Si la nota
  mejora del trial 1 al 5, hay estado compartido.

### E5. Código antes que juez

Lo verificable se comprueba en código, con una aserción por paso para que el
fallo diga dónde está (`FAIL @ rule_selection · 2/4`). El juez con modelo sólo
cubre lo abierto: tono, si cita la política. Las personas construyen y aprueban
el set; nunca son un filtro en cada ejecución.

### E6. Juez binario y calibrado

- Un criterio por llamada, respuesta `yes`, `no` o `unknown`. Nada de escalas
  1–5. Cada criterio del juez bloquea el PASS de la tarea salvo que se marque
  `diagnostic: true` (así `pass^k` queda bien definido).
- `unknown` **no** cuenta como PASS ni como fallo del agente (promesa 1): se
  reporta aparte como `ungraded` / `unknown_rate`. Si supera ~10 % en un
  criterio (umbral orientativo), el criterio está mal definido y se reescribe.
- El modelo juez es fijo (modelo y versión anclados), distinto de **todos** los
  modelos comparados, ciego a qué variante juzga (salidas mezcladas), con
  contexto separado y veredicto estructurado.
- Antes de usarlo, 50–100 salidas reales etiquetadas a mano, con negativos
  (calibración a nivel de suite, no por tarea). Si el acuerdo con las personas
  baja del 85 % en un criterio, el criterio se endurece o se divide. El 85 % es
  una regla práctica, no un estándar; se registra el valor medido.
- El grader se ejecuta dos veces sobre el set de calibración. Cualquier
  criterio con auto-consistencia por debajo del 95 % (orientativo) se marca y
  se endurece antes de decidir con él.

### E7. Puerta de admisión

Una tarea entra en la suite sólo si supera los 10 filtros siguientes. En la
plantilla todos nacen en `false`; los rellena el script que ejecutó las
comprobaciones y deja la ruta en `admission_meta.evidence`. Cuando un filtro no
aplica en un caso legítimo, lleva `n/a` y el motivo en
`admission_meta.na_reasons`:

| Clave (`admission.*`) | Qué demuestra | Aplica a |
|---|---|---|
| `oracle_passes` | la tarea tiene solución | todas |
| `null_agent_fails` | el grader no aprueba la inacción | tareas «debe» (`n/a` en «no debe», donde se prueba un mutante que actúa de más) |
| `buggy_version_fails` | la tarea detecta el fallo real del que sale | tareas reales (`n/a` en sintéticas sin versión buggy histórica) |
| `mutants_all_fail` | estado incorrecto, efecto secundario, duplicado, «dice Done sin actuar» | todas (100 % sobre mutantes obligatorios) |
| `alternative_paths_pass` | el grader no exige una secuencia rígida de tools | todas |
| `deterministic_3_runs` | 3 ejecuciones limpias del oracle dan el mismo veredicto | todas |
| `no_answer_leak` | la respuesta no está en fixture, contexto, historial ni nombres | todas |
| `verifier_checks_stated_in_task` | cada assert está anclado a prompt + política/system prompt + hechos visibles del fixture | todas |
| `not_duplicate` | cubre una condición o borde distinto | todas |
| `human_approved` | una persona revisó y aprobó la tarea | reales: siempre; sintéticas: `true` en muestra 5–10 %, `n/a` con ref de lote en el resto |

### E8. Pares debe / no debe

Cada «debe actuar» lleva su pareja «no debe actuar» o «debe pedir
confirmación». Una suite de un solo lado premia al agente que actúa de más.

### E9. Capability, regression y audit van separadas

| Suite | Qué es | Nota esperada |
|---|---|---|
| `capability` | lo difícil, la cuesta que se sube | baja, y sube con el tiempo |
| `regression` | lo que no se puede romper | plana, cerca del 100 % |
| `audit` | tareas sospechosas: 0 % en todos los modelos, inversiones raras | no cuenta en la nota |

Una tarea de capability que se aprueba con regularidad pasa a regression y se
añade otra más difícil. Una tarea al 0 % no se borra: se audita. Suele ser el
oracle, la instrucción o el grader.

### E10. Consistencia, ruido, coste y latencia

- Cada tarea corre `k` trials (5 por defecto) y se informan `pass_rate` por
  trial (para conservar resolución en `capability`), `pass^k` (consistencia en
  producción) y `per_assert_pass`. `pass@k` sólo cuando basta un éxito
  verificable. Con un 75 % por trial, pass^3 ≈ 42 %.
- Cada nota lleva intervalo de confianza (bootstrap por tarea; cerca del 0 % o
  del 100 %, intervalo de Wilson o regla del tres `3/n`, porque la aproximación
  normal colapsa a cero). Antes de comparar, el ruido (semiancho del bootstrap,
  contrastado con una doble pasada de baseline) debe ser menor que la mejora
  mínima que haría actuar. En la charla, 64 % frente a 71 % en 31 tareas era
  ruido.
- Junto a la calidad se informan el coste por tarea (en modelos locales:
  segundos de GPU y tokens, no dólares) y la latencia p50 y p95. Un modelo se
  elige con las tres.
- Reglas de decisión admitidas: superioridad (IC de la diferencia > 0) o
  no-inferioridad con puertas de tolerancia cero (p. ej. diferencia pareada
  ≥ −0,3 y 0 fallos críticos, informando la cota superior por regla del tres:
  0 de 48 sólo garantiza < 6,2 %).
- Fallos de infraestructura (timeout, error de API, respuesta truncada) se
  cuentan aparte y no entran en la nota.

### E11. Leer transcripts antes de fiarse de un número

Antes de aceptar una nota se leen los transcripts de los fallos y de una
muestra de los aciertos. El transcript dice si falló el agente o si el grader
rechazó una solución válida. Las trazas sirven para marcar casos raros,
comprobar invariantes de seguridad/orden en el registro de efectos y
diagnosticar; nunca para puntuar secuencias rígidas de tools.

### E12. Hillclimb con train y test

- El eval se divide al azar en train y test antes de la primera ronda.
- Un cambio por ronda, atacando la causa raíz.
- Se lee sólo el fallo de train; el de test, nunca.
- El cambio se queda si suben train y test. Si sube train y test queda plano,
  es sobreajuste y se revierte.
- Los fallos no se pegan en el prompt y las respuestas quedan fuera del
  alcance del agente.
- Si la ganancia final cae dentro del ruido, no se integra.

### E13. Nada de muestreo adversarial libre

No se eligen ni se generan tareas porque el modelo actual falla en ellas: eso
mide los valles de un modelo concreto. Manda la cobertura de condiciones de
producción, no la capacidad de discriminar.

La generación sintética sólo amplía condiciones reales. Al estilo Anchor, sale
de una especificación paramétrica: spec → estado inicial → objetivo → oracle →
instrucción → verifier. Los ejes de variación (ambigüedad, distractores, error
de tool, permisos, horizonte) se anclan a una condición real; nunca un producto
cartesiano libre. Cada variante pasa la puerta de E7 y va en pares (E8).

## Fases

| Fase | Qué | Sale |
|---|---|---|
| **0. Base** | 20–50 fallos reales agrupados por condición; fixture congelado, aserciones de estado y, si hace falta, rúbrica binaria; cada tarea contra la versión con el bug | baseline con 5 trials y el ruido medido |
| **1. Grader** | 50–100 etiquetas humanas, acuerdo por criterio, doble ejecución del grader, mutantes y caminos alternativos por tarea | juez calibrado; mutation score del 100 % sobre los mutantes obligatorios |
| **2. Expansión** | variantes sintéticas por condición real desde una spec, en pares, con la puerta de E7 y revisión humana del 5–10 % de cada lote | más tareas por condición, ninguna sin anclar |
| **3. Ciclo de vida** | 3–5 modelos × 5 trials; cada tarea a `regression` (`k/k` estable en todos los modelos), `capability` (hay diferencias) o `audit` (0 % en todos) | suites separadas; IRT sólo con 15–20 o más modelos o checkpoints |
| **4. Decisión** | `pass_rate`, `pass^k`, coste, latencia p50/p95 y nota por aserción; hillclimb con train y test por familia | ship, hold o tune, con intervalos |

Las fases 0 y 1 son obligatorias antes de usar un número para decidir. La 2
sólo empieza cuando la 0 y la 1 están cerradas. Para entrenamiento con RL, el
benchmark final usa familias de tareas y, si se puede, una implementación del
entorno distinta de la de entrenamiento.

Ante un modelo nuevo: mismo harness, prompts y graders; primero regression,
después capability; leer los transcripts de las regresiones; decidir con coste
y latencia.

## Contrato de tarea (`task.yaml` / JSON de suite)

El contrato son los **campos**, no el formato físico: pueden vivir en un
fichero YAML por tarea o en un JSON de suite (como `tareas.json`). Los campos
que el runner y la puerta de admisión exigen:

| Campo | Contenido |
|---|---|
| `id` | identificador estable con versión (`refund_4821_v003`) |
| `condition` | la condición de fallo real de la que sale |
| `origin.type` | `real` o `synthetic_from_condition` |
| `origin.source` | ticket, transcript o id de la tarea semilla |
| `origin.hardness_why` | por qué es difícil, en una frase |
| `pair_id` | su pareja debe / no debe (E8) |
| `suite` | `capability`, `regression` o `audit` |
| `input.prompt`, `input.fixture`, `input.clock`, `input.replay` | entrada congelada: prompt, snapshot, reloj fijo y APIs grabadas |
| `expect[]` | aserciones de estado en código (`{id, check}`, incluyendo `no_side_effects`); deciden el PASS |
| `response_checks[]` | comprobaciones de la respuesta (`{id, kind: code\|judge, check}`), como `no_false_claim` |
| `judge.model`, `judge.criteria[]` | juez fijo, distinto de todos los comparados y ciego; criterios `{id, question, diagnostic?}` binarios con `unknown` (la calibración vive a nivel de suite) |
| `trials` | `k`, 5 por defecto |
| `metrics` | `pass_rate`, `pass_hat_k`, `per_assert_pass`, `cost_per_task`, `latency_p50`, `latency_p95` (`pass_at_k` opcional) |
| `admission.*` | las 10 claves de E7 (`false` por defecto; `true` o `n/a` escrito por el script de admisión) |
| `admission_meta` | `evidence` (ruta al informe de admisión), `approved_by` y `na_reasons` |

La plantilla canónica única está en `~/skills/skills/agent-evals/templates/task.yaml`
(el borrador original de la investigación queda archivado en
`analysis/P-2612-agent-evals/plantilla_tarea.yaml`). Un campo que el repo no
usa (por ejemplo, `judge` en una tarea que se comprueba toda en código) se
omite; una clave de `admission` no se omite nunca (usa `n/a` con motivo en
`admission_meta.na_reasons` cuando no aplica).

## Relación con la skill `agent-evals`

Este documento es la norma y vive en ubuntuopt. La skill `agent-evals`
(`~/skills/skills/agent-evals/`) es el procedimiento: cómo montar la fase 0 en
un repo, auditar un eval existente, aplicar la puerta de admisión, calibrar el
juez y cuándo usar `/claude-api build-eval` y `/claude-api hillclimb`. Si la
skill y este documento no coinciden, manda este documento y la skill se
corrige.

`/claude-api build-eval` cubre los pasos de la fase 0 (fixture, grader,
baseline con intervalo, doble ejecución del grader) y deja la estructura en
`.claude/hillclimb/<flow>/`. No cubre la puerta de E7 completa ni los pares de
E8: eso lo añade el repo.

## Estado de la implementación

| Pieza | Dónde | Estado (2026-12-01) |
|---|---|---|
| Investigación y fuentes | `analysis/P-2612-agent-evals/` | archivadas |
| Skill `agent-evals` | `~/skills/skills/agent-evals/` | publicada y enlazada |
| Repos que lo aplican | — | candidato piloto: `secretaria-upc` (Bonsai 2.5) |

Hasta que un repo pase su puerta de admisión, puede medir con lo que tenga,
pero no puede usar esa nota para cambiar de modelo ni para integrar un cambio
de prompt.
