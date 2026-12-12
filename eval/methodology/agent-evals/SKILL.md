---
name: agent-evals
description: >-
  Evals de agentes con modelo (bot, flujo con tools, harness): montar o auditar
  la suite, admitir tareas, calibrar el juez LLM y decidir con pass^k,
  intervalo, coste y latencia. Úsala para «montar evals», «auditar el eval»,
  «¿cambio de modelo?», «sale un modelo nuevo», «el juez no es fiable», «¿64 %
  frente a 71 % es real?», «tareas sintéticas», «comparar prompts/LoRAs»,
  «hillclimb», «el eval está saturado». No es para tests deterministas: eso es
  `agent-ready-tests` y `tdd`.
---

# Evals de agentes

Norma vigente en esta caja: `~/src/ubuntuopt/docs/patron-evals.md`. Si choca
con esta skill, manda el patrón; esta skill es cómo ejecutarlo en un repo.

Tres ideas sostienen todo lo demás:

- **El resultado es el producto.** El PASS lo decide el estado final (la BD,
  el archivo, la API simulada y los invariantes de seguridad/orden en el
  registro de efectos del entorno, como «nunca X» o «aprobación antes de
  acción irreversible»), nunca la secuencia exacta de tools. Afirmar algo que
  no ocurrió (`no_false_claim`) va en `response_checks` con juez calibrado.
- **Lo real define las condiciones; lo sintético las amplía.** Nunca al revés.
- **Ningún número vale sin leer transcripts** y sin saber cuánto ruido tiene.

Una tarea es buena si dos expertos del dominio darían el mismo veredicto y
cada assert está respaldado por **prompt + política/system prompt + hechos
visibles del fixture**.

Plantilla canónica: [templates/task.yaml](templates/task.yaml) (el contrato
son los campos, no el formato físico: sirve un YAML por tarea o un JSON de
suite como `tareas.json`). Admisión, mutantes, juez y tabla de riesgos:
[references/admission-and-judge.md](references/admission-and-judge.md).
Sintético, ruido y hillclimb:
[references/synthetic-and-hillclimb.md](references/synthetic-and-hillclimb.md).

## Antes de empezar

1. Busca el eval que ya exista (`evals/`, `.claude/hillclimb/<flow>/`,
   `tests/evals`, scripts `eval*`). Auditar y extender va antes que reescribir.
2. Localiza el agente **real** que se despliega: mismo harness, prompts y
   tools. Evaluar una copia mide lo que no envías.
3. Cada trial empieza de cero (estado, ficheros, historial de git). Si no se
   puede garantizar, para y arréglalo antes de medir.
4. Las ejecuciones que gastan modelo hacen una ronda y paran con un informe
   corto (nota, IC, peores tareas, siguiente paso propuesto). La siguiente
   ronda, con permiso, salvo que la tarea ya la autorice.

## Flujo 0 — Auditar un eval existente

Si el repo ya tiene evals, pásales las invariantes **E1–E13** del patrón y
entrega una **tabla de huecos** (`Invariante | Estado actual | Riesgo | Arreglo mínimo`)
antes de tocar nada:

- **Notas continuas (p. ej. 0–10) → PASS binario:** convierte los requisitos
  críticos en puertas binarias (`expect[]` + topes de seguridad) y deja el
  resto como `per_assert_pass` o criterios binarios de juez.
- **Decisiones de no-inferioridad** (p. ej. modelo local frente a cloud:
  diferencia pareada ≥ −0,3 y puertas de tolerancia cero): válidas si se
  informa la cota superior por regla del tres (`3/n`; 0 fallos en 48 corridas
  sólo garantiza < 6,2 %).
- **Coste en modelos locales:** mide segundos de GPU y tokens por tarea en
  `cost_per_task`, además de latencia p50/p95 y VRAM.

## Flujo A — Fase 0: de fallos reales a baseline

1. **Intake.** Reúne 20–50 fallos reales: tickets, pulgares abajo,
   transcripts de producción (pregunta antes por retención y datos
   sensibles), bug reports. Una fila por fallo con enlace a la evidencia.
   Casos escritos a mano (5–10) y sintéticos solo después, en ese orden.
2. **Condiciones, no tickets.** Agrupa y deduplica por patrón de fallo
   (258 escalados → 9 patrones → 31 tareas). Cada condición lleva una frase de
   *por qué* es difícil (`hardness_why`) y su pareja **debe / no debe**
   (`pair_id`, E8).
3. **Congela el entorno.** Lo que controlas: snapshot de BD/fixture, cuentas
   de prueba, reloj fijo. Lo que no: graba la API una vez y sírvela en
   replay. Si nada sirve: margen de tolerancia **en el grader**, no en el
   input.
4. **Asserts.** Primero en código, uno por paso de razonamiento para que el
   fallo diga dónde (`FAIL @ rule_selection · 2/4`):
   - estado final (`refund_issued`, `no_double_pay`, `amount_ok`, `no_side_effects`);
   - `response_checks` con `kind: code | judge`: `no_false_claim` como criterio
     de juez calibrado (evitar regex frágiles); decide FAIL en «no debe» y
     etiqueta diagnóstico en «debe»;
   - juez LLM solo para lo que el código no puede comprobar (Flujo B).
   Crédito parcial por assert en tareas con varias partes; el PASS de la
   tarea exige todos los asserts de estado.
5. **Verifica la tarea contra la versión con el bug:** debe dar FAIL. Si hay
   versión arreglada, PASS. Una persona aprueba cada tarea real.
6. **Baseline:** ~30 tareas (orientativo) × 5 trials sobre el agente real.
   Mide el ruido con el semiancho del bootstrap por tarea y contrástalo con
   una doble ejecución idéntica. Separa errores de infraestructura (timeouts,
   429/5xx, truncados) del resultado del modelo; no cuentan como FAIL.

**Atajo `/claude-api build-eval`** (Claude Code ≥ 2.1.259): úsalo cuando el
agente llama a la API de Claude y aún no hay eval, o para arrancar un flujo
nuevo. Entrevista, propone el grader más barato, genera casos, runner,
JSONL y transcripts por caso, ejecuta la baseline con IC y deja
`.claude/hillclimb/<flow>/baseline/`. No sustituye la puerta de admisión del
Flujo B ni los pares de E8: aplícalos a lo que genere. Si el agente usa otro
proveedor o modelo local, sigue los pasos a mano con el mismo contrato.

## Flujo B — Fase 1: admisión de tareas y calibración del juez

**Puerta de admisión** (las 10 claves de `admission:` empiezan en `false` y
las escribe el **script** que ejecutó las comprobaciones, nunca a mano,
dejando la ruta en `admission_meta.evidence`; si una clave no aplica, lleva
`n/a` y motivo en `admission_meta.na_reasons`):

- `oracle_passes`: el oracle pasa.
- `null_agent_fails`: el agente nulo falla (`n/a` en tareas «no debe», donde
  se prueba un mutante que actúa de más).
- `buggy_version_fails`: la versión con el bug falla (`n/a` en sintéticas sin
  versión buggy histórica).
- `mutants_all_fail`: 100 % de mutantes obligatorios fallan (estado
  incorrecto, duplicado, efectos secundarios, «dice Done sin actuar»).
- `alternative_paths_pass`: soluciones alternativas válidas pasan.
- `deterministic_3_runs`: 3 ejecuciones limpias del oracle dan igual.
- `no_answer_leak`: sin fuga en fixture, contexto, historial ni nombres.
- `verifier_checks_stated_in_task`: cada assert anclado a prompt + política /
  system prompt + hechos visibles del fixture.
- `not_duplicate`: cubre una condición o borde distinto.
- `human_approved`: persona aprueba (reales: siempre; sintéticas: `true` en
  la muestra del 5–10 %, `n/a` con ref de lote en el resto).

**Juez LLM:**

- Criterios binarios `yes` / `no` / `unknown`, una llamada por criterio,
  rúbrica de afirmaciones comprobables (nunca escala 1–5). Todos los criterios
  bloquean el PASS salvo los marcados `diagnostic: true`.
- `unknown` no cuenta como PASS ni como FAIL del agente: se reporta aparte
  como `ungraded` / `unknown_rate` (> ~10 % orientativo → reescribir).
- Calibración **a nivel de suite**: etiqueta a mano 50–100 salidas reales con
  negativos; acuerdo por criterio ≥85 % (regla práctica), mirando también el
  acuerdo en negativos; estabilidad en doble pasada ≥95 % (orientativo). Por
  debajo: endurecer, dividir o pasar a código y recalibrar.
- Juez fijo (modelo y versión anclados), distinto de **todos** los modelos
  comparados, ciego a qué variante juzga (salidas mezcladas), con contexto
  separado y veredicto estructurado. Cambiar el juez invalida comparaciones
  previas: recalibra y repite la baseline.

## Flujo C — Fase 2: expansión sintética alrededor de fallos reales

Solo cuando el Flujo A tiene baseline y el Flujo B tiene juez calibrado.

1. Por cada condición real, escribe una **spec paramétrica** (estilo Anchor):
   de una sola spec salen estado inicial (seed), objetivo, oracle,
   instrucción en lenguaje natural y verifier de estado. Nunca generes
   instrucción y verifier por separado: divergen.
2. Varía solo ejes que la condición real justifica (ambigüedad, distractores,
   errores de tool, permisos, horizonte, formato de datos), no un producto
   cartesiano libre.
3. **Siempre en pares:** cada «debe actuar» lleva su «no debe actuar / debe
   pedir confirmación» (`pair_id`). Una suite de un solo lado premia actuar de
   más.
4. **Prohibido el muestreo adversarial libre:** no generes ni filtres tareas
   por «dónde falla mi modelo actual». Genera por «qué condición de
   producción no cubro todavía», con la dificultad justificada en
   `hardness_why`.
5. Cada candidata pasa la puerta del Flujo B entera. Revisión humana del
   5–10 % de cada lote; si la muestra encuentra fallos, se revisa el lote
   entero o se descarta.
6. Marca `origin.type: synthetic_from_condition` y `origin.source` con la
   tarea semilla, para poder medir aparte lo real y lo sintético.

## Flujo D — Fases 3–4: medir, decidir y mejorar

**Medir.**

- 5 trials por tarea como mínimo. Reporta `pass_rate` por trial (conserva
  resolución en `capability`), `pass^k` (consistencia en producción) y
  `per_assert_pass`. `pass@k` solo cuando basta un éxito verificable. Con
  75 % por trial, pass^3 ≈ 42 %.
- Reporta siempre la nota con IC (bootstrap por tarea; cerca del 0 % o del
  100 %, intervalo de Wilson o regla del tres `3/n`) y compara variantes
  **pareadas** sobre las mismas tareas. Si la diferencia cae dentro del ruido,
  no hay diferencia: más tareas o trials.
- Junto a la calidad: coste por tarea (o segundos de GPU + tokens en local) y
  latencia p50/p95. El modelo se decide con las tres.

**Ciclo de vida.**

- `capability`: tareas difíciles, pass rate bajo por diseño, la colina.
- `regression`: tareas congeladas que deben seguir en `k/k`, el suelo.
- Una tarea de capability que pasa `k/k` de forma estable en todos los
  modelos candidatos **gradúa** a regression; repón con tareas más difíciles
  para conservar margen.
- Tareas al 0 % en todos los modelos van a `audit`, no se borran: revisa
  oracle, instrucción y grader. 0/100 suele ser una tarea rota.
- Suite saturada (todo en `k/k`): gradúa, añade tareas o pasa a optimizar
  coste y latencia.

**Decidir ante un modelo nuevo:** mismo harness, prompts, tools y graders →
regression (el suelo) → capability (el techo) → lee los transcripts de cada
regresión → ship, hold o tune con coste y latencia.

**Leer transcripts es obligatorio** antes de dar cualquier número: los de
cada regresión, las tareas al 0 % y al 100 % sospechoso, y una muestra de los
PASS. Tabla completa de señales de alarma y antídotos en
[references/admission-and-judge.md](references/admission-and-judge.md).

**Hillclimb** (a mano o con `/claude-api hillclimb`):

- Split train/test aleatorio **por familia de tareas** (todas las variantes de
  una spec y su pareja `pair_id` en el mismo lado). Los fallos de test no se
  leen nunca.
- Antes de empezar: ruido (semiancho del bootstrap) < mejora mínima útil.
- Un cambio por ronda (prompt, skill, descripción de tool, modelo, effort,
  código del harness), atacando la causa raíz.
- Se queda si suben train **y** test. Train sube con test plano, baja el lado
  «no debe», o cualquier nota baja: revertir.
- Nunca pegues fallos ni respuestas en el prompt; las respuestas quedan fuera
  del alcance estructural del modelo.
- Estancado 2–3 rondas: clasifica los fallos de train por causa (tarea
  ambigua, harness, varianza, fallo legítimo) y sigue solo con los legítimos.
- Al cierre, informe frente a la baseline con IC en test. Ganancia dentro del
  ruido: recomendar no hacer merge.
- **RL o LoRA:** el benchmark final reserva familias de tareas enteras y, si
  se puede, una implementación de entorno distinta de la de entrenamiento.

## Informe de salida

Entrega siempre: suites y nº de tareas (reales/sintéticas), modelo y juez
anclados, trials, `pass_rate` y `pass^k` con IC por suite, `unknown_rate` e
infraestructura aparte, coste (o GPU-s/tokens) y latencia p50/p95, ruido
medido, tareas graduadas o enviadas a `audit`, transcripts leídos y qué
mostraron, y la decisión (ship, hold, tune) o el siguiente cambio propuesto.
