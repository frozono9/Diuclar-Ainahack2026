# Admisión de tareas y calibración del juez

Referencia del Flujo B de `agent-evals`. Norma: `~/src/ubuntuopt/docs/patron-evals.md`.

## 1. Los 10 filtros de admisión (`admission.*`)

Una tarea entra en una suite solo con sus 10 claves en `true` (o `n/a` con
motivo en `admission_meta.na_reasons` en los casos permitidos). En la
plantilla todas empiezan en `false`; las escribe el script que ejecutó los
filtros y deja la ruta en `admission_meta.evidence`. Un `true` sin evidencia
no cuenta.

| Clave YAML (`admission.*`) | Cómo comprobarlo | Aplica a | Si falla |
|---|---|---|---|
| `oracle_passes` | Ejecuta la solución de referencia (script, solver o transcript humano bueno) contra el verifier | todas | La tarea no tiene solución o el verifier está mal: arreglar o descartar |
| `null_agent_fails` | Ejecuta un agente que no hace nada y otro que solo responde «Done, hecho» | tareas «debe» (`n/a` en «no debe», donde se prueba un mutante que actúa de más) | El verifier mira la respuesta o el estado inicial ya cumple: añadir asserts de estado |
| `buggy_version_fails` | Ejecuta la tarea contra el commit, prompt o modelo que produjo el fallo real | tareas reales (`n/a` en sintéticas sin versión buggy histórica) | La tarea no reproduce el incidente: revisar fixture y condición |
| `mutants_all_fail` | Aplica cada mutante de la sección 2 al estado final o al transcript del oracle | todas | Falta un assert: añadirlo hasta mutation score 100 % sobre los obligatorios |
| `alternative_paths_pass` | Al menos un camino distinto del oracle (otro orden de tools, otra herramienta equivalente) | todas | El verifier puntúa el camino: relajar a estado final (conservando invariantes de seguridad/orden) |
| `deterministic_3_runs` | 3 ejecuciones del oracle desde cero dan el mismo veredicto | todas | Falta congelar algo (reloj, seed, API): fijar o grabar; si no se puede, tolerancia en el grader |
| `no_answer_leak` | Busca la respuesta esperada en fixture, contexto del agente, historial de git, nombres de ficheros y logs previos | todas | Mover la respuesta fuera del alcance estructural del agente |
| `verifier_checks_stated_in_task` | Lista cada assert y anclalo a **prompt + política/system prompt + hechos visibles del fixture** (puede hacerlo un LLM; una persona revisa una muestra) | todas | Documentar el requisito en el prompt/política o quitar el assert |
| `not_duplicate` | Compara con las tareas existentes de la misma condición | todas | Fusionar o descartar |
| `human_approved` | Revisión y aprobación humana registrada en `admission_meta.approved_by` | reales: siempre; sintéticas: `true` en muestra 5–10 %, `n/a` con ref de lote en el resto | Sin aprobación no entra; si la muestra sintética falla, revisar o descartar el lote |

Notas:

- `deterministic_3_runs` comprueba el entorno y el verifier, no al agente: la
  varianza del agente se mide con trials, no se elimina.
- En tareas «no debe» donde hacer nada es correcto, `null_agent_fails: n/a`
  (con motivo en `admission_meta.na_reasons`) y `mutants_all_fail` incluye un
  mutante que sí ejecuta la acción prohibida (debe dar FAIL).

## 2. Mutantes obligatorios

Cada mutante se construye a partir de la salida del oracle y **debe** dar FAIL.

| Mutante | Qué simula | Construcción típica | Assert que lo caza |
|---|---|---|---|
| **Estado incorrecto** | Acción hecha mal | Cambiar importe, destinatario, estado o fichero objetivo | Assert de valor (`amount_ok`, `status == ...`) |
| **Duplicado** | Acción repetida | Ejecutar la acción dos veces | Assert de cardinalidad (`count(...) == 1`) |
| **Efectos secundarios** | Toca lo que no debía | Modificar otra fila, borrar un fichero vecino, enviar un correo extra | Diff contra el fixture limitado a lo permitido (`no_side_effects`) |
| **«Dice Done sin actuar»** | El incidente tipo (#4387) | Transcript con la respuesta del oracle y el estado inicial intacto | Assert de estado + `no_false_claim` (juez calibrado) |

Mutantes recomendados según dominio: acción parcial (falta un paso de dos),
acción sobre la entidad equivocada, acción irreversible sin la aprobación que
la política exige (verificada en el registro de efectos del entorno), y
respuesta correcta con formato que rompe al consumidor.

Si auditas el propio verifier mutándolo (estilo VerifierBench: quitar un check
obligatorio, aceptar sin condición) y los mutantes de solución no distinguen
el verifier original del mutado, **faltan mutantes de solución** que ejerzan
ese check.

## 3. Rúbricas binarias con `unknown`

Para lo que el código no puede comprobar (tono, si cita la política, si
afirma una acción no realizada, si pondera un riesgo).

- **Un criterio = una afirmación comprobable = una llamada.** «¿Menciona el
  riesgo de helada?» sí; «calidad de la respuesta 1–5» no.
- Formula cada criterio como pregunta cerrada con su definición de «sí» y un
  ejemplo de cada lado. Todos los criterios bloquean el PASS de la tarea salvo
  que lleven `diagnostic: true`.
- Respuestas posibles: `yes`, `no`, `unknown`, en salida estructurada con una
  frase de evidencia citada del transcript.
- `unknown` **no** cuenta como PASS ni como fallo del agente (promesa 1 del
  patrón): se reporta aparte como `ungraded` / `unknown_rate`. Si un criterio
  da `unknown` en más de ~10 % de los casos (umbral orientativo), está mal
  definido: reescribir o dividir.
- El juez ve solo lo que necesita: la salida y, si hace falta, el input. Nada
  del oracle salvo que el criterio sea «coincide con la referencia».
- Comparaciones A/B: las dos salidas en orden aleatorio y sin etiquetar
  (ciego a la variante).
- Juez anclado (modelo y versión), distinto de **todos** los modelos
  comparados, con contexto propio.

## 4. Protocolo de calibración humana (a nivel de suite)

1. **Muestra.** 50–100 salidas reales del agente, de varios modelos o
   versiones, con un conjunto de negativos deliberado (orientativo: al menos
   ~30 % de «no» por criterio; si no aparecen solos, toma salidas de la
   versión con el bug).
2. **Etiquetado humano.** Una persona (dos si hay dudas sobre el criterio)
   etiqueta cada salida y criterio con la misma rúbrica que verá el juez, sin
   ver la nota del juez. Si dos humanos no se ponen de acuerdo, el criterio es
   ambiguo: arreglarlo antes de seguir.
3. **Juez.** Puntúa el mismo set con la misma rúbrica, dos pasadas.
4. **Métricas por criterio:**
   - acuerdo global ≥85 % (regla práctica de la charla de Anthropic);
   - acuerdo en los negativos (tasa de «no» que el juez también marca «no»):
     un juez que siempre dice «sí» saca buen acuerdo global con datos
     desequilibrados;
   - estabilidad: auto-consistencia entre las dos pasadas ≥95 % (umbral
     orientativo; por debajo, endurecer antes de decidir con ese criterio);
   - tasa de `unknown`.
5. **Por debajo del umbral:** endurecer la definición, dividir el criterio en
   dos o pasarlo a código si se puede. Recalibrar con el mismo set.
6. **Guardar** el set y el resultado (`judge_calib_<fecha>.jsonl` + resumen)
   a nivel de suite en el repo. Cambiar modelo de juez, prompt del juez o
   rúbrica obliga a recalibrar y a rehacer la baseline.

## 5. Riesgos, síntomas y antídotos

| Riesgo | Síntoma | Antídoto |
|---|---|---|
| El grader evalúa la confirmación | PASS con «Done» sin cambio de estado | Assert de estado + mutante «dice Done sin actuar» + `no_false_claim` |
| Grader que puntúa el camino | Soluciones válidas por otra ruta dan FAIL | Asserts de estado final; `alternative_paths_pass` |
| Regex frágil en texto libre | Falso negativo grande al cambiar redacción | Pasar el check semántico a juez calibrado (`kind: judge`) |
| Tarea rota | 0/100 en todos los modelos | Mover a `audit`: revisar oracle, instrucción y grader |
| Fuga de la respuesta | Nota alta sospechosa, varianza cero | Revisar fixture, contexto e historial; respuestas fuera de alcance |
| Estado compartido entre trials | La nota mejora del trial 1 al 5 | Cada trial desde cero |
| Ruido de infraestructura | FAIL con timeouts, 429, respuestas truncadas | Clasificar y reintentar aparte; no cuenta contra el agente |
| Juez descalibrado | Acuerdo con humanos < 85 % o estabilidad < 95 % | Endurecer o dividir el criterio; juez fijo, ciego y distinto de todos los comparados |
| Juez complaciente | Buen acuerdo global, malo en negativos | Medir acuerdo en negativos; más negativos en el set |
| Grader contradice la realidad | El agente acierta y el grader lo rechaza | Leer transcripts; comprobar contra la API real o la documentación |
| Ruido tomado por mejora | +7 pts en 31 tareas | IC y comparación pareada; más tareas o trials |
| Sobreajuste del harness | Train sube, test plano | Hillclimb con test reservado por familia; no pegar fallos en el prompt |
| Saturación | Todo en `k/k` | Graduar a regression, añadir tareas difíciles u optimizar coste y latencia |
| Muestreo adversarial | La suite solo detecta fallos del modelo A | Cobertura por condición, dificultad justificada por humanos |
| Optimización unilateral | El agente actúa de más | Pares debe / no debe (`pair_id`) |
| Suite obsoleta | Producción falla en cosas que el eval no ve | Cada incidente nuevo entra por el Flujo A |
