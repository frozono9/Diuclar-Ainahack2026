# Cómo mejorar la generación de evals: conclusiones

1 de diciembre de 2026. Base: hilo de Anmol Tukrel, su charla (31 slides), el post "Demystifying evals" de Anthropic, el post de build-eval/hillclimb de claude.dev, la respuesta de ChatGPT y los papers verificados. El material en bruto está en el zip `evals_raw`.

---

## 0. TL;DR

1. **El hilo es corto y práctico, no un tratado.** 5 ideas: usar build-eval/hillclimb, evaluar respuesta y resultado, juzgar al juez, separar capability de regression, y medir calidad, coste y latencia. La charla las desarrolla con un único caso: un agente que dice "reembolso hecho" sin haberlo hecho.
2. **La respuesta de ChatGPT resume mal el hilo, pero tiene buenas ideas de diseño.** Inventa 3 principios, se salta 3 y uno de los inventados (evaluar la trayectoria) va contra lo que dice Anthropic. Sus papers existen y los datos que da de ellos son correctos.
3. **Choque principal entre ChatGPT y Anthropic: de dónde salen las tareas.** ChatGPT propone una fábrica que genera miles de tareas y optimiza que discriminen. Anthropic dice que las tareas deben reflejar producción, que se empieza con 20–50 fallos reales y que generar tareas donde el modelo actual falla es muestreo adversarial que mide los valles de un modelo concreto.
4. **Mi síntesis:** lo sintético sirve para *ampliar condiciones* alrededor de fallos reales, no para *sustituirlos*. La verificación por estado y la validación del grader (que suspenda la versión rota, que acepte caminos alternativos, que esté calibrado con humanos) importan más que el volumen.
5. **Siguiente paso concreto:** 20 fallos reales → `/claude-api build-eval` → baseline con 5 trials → medir el ruido. Solo después, generación sintética guiada por condiciones.

---

## 1. Lo que recomienda Anthropic (consolidado)

Junto lo que coincide entre hilo, charla y los dos posts:

| # | Principio | Detalle accionable | Fuente |
|---|---|---|---|
| 1 | **Empezar por fallos reales** | 20 fallos de tickets y pulgares abajo; 20–50 tareas es "a great start" | Charla s30, Demystifying |
| 2 | **Cubrir condiciones, no tickets** | Agrupar y deduplicar: 258 escalados → 9 patrones → 31 tareas, más casos límite | Charla s11 |
| 3 | **Evaluar el resultado final** | Mirar la BD o el archivo. "Same reply. The end state decides." No puntuar la secuencia de tools | Hilo 2, charla s8/s17, Demystifying |
| 4 | **…pero sin ignorar la respuesta** | El hilo dice "judge *both*". Que el agente diga que hizo algo que no hizo es un fallo en sí | Hilo 2 |
| 5 | **Probar el agente real** | Harness real, empezando de cero en cada ejecución; ~30 tareas × 5 trials | Charla s12 |
| 6 | **Entorno determinista** | Congelar lo que controlas (snapshots, reloj fijo), reproducir lo que no (APIs grabadas) y, si nada sirve, margen de tolerancia en el grader | Charla s13 |
| 7 | **Código si se puede, juez si no** | Código para respuestas verificables; juez para salidas abiertas; humanos para construir el set (nunca como filtro en cada ejecución) | Hilo 3, charla s14 |
| 8 | **Una comprobación por paso** | Localiza el fallo: `FAIL @ rule_selection · 2/4` | Charla s15 |
| 9 | **Juez con criterios binarios** | Una llamada por criterio, sí/no, con opción "Unknown"; rúbrica de afirmaciones comprobables, no escala 1–5 | Charla s16/s28, claude.dev |
| 10 | **Validar el juez con humanos** | 50–100 salidas etiquetadas (con negativos); si el acuerdo baja de ~85% en un criterio, endurecerlo o dividirlo; juez fijo y distinto del modelo evaluado; veredicto estructurado | Charla s28, claude.dev |
| 11 | **Verificar cada tarea al darla de alta** | Ejecutarla contra la versión con el bug (debe fallar), y que una persona la apruebe; rechazar las que filtran la respuesta en el fixture | Charla s10/s19 |
| 12 | **Pares debe / no debe** | Contra graders engañables y optimización unilateral | Charla s19, Demystifying |
| 13 | **Capability y regression** | Las de capacidad gradúan a regresión cuando se aprueban con regularidad; luego se añaden tareas más difíciles | Hilo 4, charla s20/s29 |
| 14 | **Varios trials, pass^k** | Con 75% por trial, pass^3 ≈ 42%. Para producción importa la consistencia | Charla s27 |
| 15 | **Comprobar el ruido** | Comparar 64% con 71% en 31 tareas suele ser ruido; el ruido debe ser menor que la mejora mínima que te haría actuar | Charla s23, claude.dev |
| 16 | **Leer transcripts** | "Read transcripts before trusting any number." 0 aciertos en 100 intentos suele ser una tarea rota | Charla s19, Demystifying |
| 17 | **Calidad, coste y latencia** | Decidir el modelo con las tres | Hilo 5, charla s18/s25 |
| 18 | **Hillclimb sin overfitting** | Train y test; un cambio por ronda; quedárselo solo si suben los dos; no pegar fallos en el prompt; respuestas fuera del alcance del modelo | Hilo 1, claude.dev |
| 19 | **Evitar muestreo adversarial** | No elegir casos solo porque el modelo actual falla; elegir casos que una persona considere difíciles, sabiendo explicar por qué | claude.dev |
| 20 | **Cuatro propiedades** | Reflejar producción · la nota sube con la capacidad · margen alcanzable · poca varianza | claude.dev |

**Criterio de calidad de una tarea (el más útil de todo el material):**
> dos expertos del dominio llegarían al mismo veredicto, y todo lo que comprueba el grader está dicho en la tarea.

---

## 2. Veredicto sobre la respuesta de ChatGPT

### Como resumen del hilo: 3/10
- Inventa "Difficulty calibration", "Capability decomposition" y "Trajectory evaluation". Esta última contradice a Anthropic.
- Se salta los puntos 1 (skills), 4 (capability/regression) y 5 (coste y latencia).
- Simplifica el punto 2 como si el resultado sustituyera a la respuesta.
- Es honesto al decir que no pudo leer el hilo, pero después presenta una tabla como "reconstrucción" sin serlo.

### Como diseño de un generador: 6–7/10

**Qué conservar:**
- Generar instrucción, entorno, oracle y verifier desde **una única especificación**. Lo respalda Anchor, que es real, está en NeurIPS 2026 y hasta su benchmark es de ERP.
- Comprobar que la tarea se puede resolver con un oracle antes de admitirla.
- Comprobar que un agente que no hace nada no aprueba.
- Mutation testing del grader. Es la versión sistemática de la slide 10 de la charla ("Buggy version: FAIL, as it should").
- Determinismo y reproducibilidad por seed.
- Medir la dificultad empíricamente (pasando modelos), no preguntándole a un LLM.
- Holdout por familias de tareas.
- Entender pass@k frente a pass^k (sus cálculos están bien).

**Qué descartar o rebajar:**
- **Maximizar la capacidad discriminativa de forma adaptativa** (su R(t)): es el muestreo adversarial del que avisa Anthropic. Sobre todo si discrimina contra el modelo que vas a entrenar.
- **5.000 candidatas sintéticas desde el día 1:** invierte las prioridades. build-eval pone lo sintético en último lugar de 4 fuentes.
- **IRT 2PL con 5 modelos:** no hay sujetos suficientes para estimar la discriminación de cada ítem. Hay que dejarlo para más adelante.
- **Gráfico de "hipótesis 70%":** números inventados.
- **"Trajectory evaluation" como principio:** no hay que puntuar el camino. Las trazas se usan para *marcar casos raros y diagnosticar*, no para puntuar.

**Lo que falta:**
- Calibrar el juez con humanos (50–100 etiquetas, 85% por criterio).
- Pares debe / no debe.
- Reproducir APIs externas y fijar el reloj.
- Rechazar casos con la respuesta filtrada en el fixture.
- Comprobar el ruido antes de comparar.
- Leer transcripts (su pipeline es 100% automático).
- Coste y latencia.
- El ciclo capability → regression.

---

## 3. Lo que construiría (mi propuesta)

La idea es **sintético alrededor de lo real**: los fallos reales definen las *condiciones*, y la generación las *expande* con verificación por estado.

### Fase 0 — Base (1 semana)
1. Recoger 20–50 fallos reales: tickets, pulgares abajo, transcripts.
2. Agruparlos en patrones de fallo, es decir, en condiciones. Cada condición va con una descripción en lenguaje natural de *por qué* es difícil.
3. Por condición: fixture congelado, comprobaciones de estado en código y, solo si hace falta, rúbrica binaria.
4. Ejecutar la tarea contra la versión con el bug: debe fallar. Si existe una versión arreglada, debe pasar.
5. Baseline con 5 trials. Medir el ruido: ¿cuánto varía la nota entre dos ejecuciones idénticas?
6. Atajo: `/claude-api build-eval` hace los pasos 3–5 y te deja una estructura de proyecto (`.claude/hillclimb/<flow>/baseline/`) sobre la que crecer.

### Fase 1 — Calibrar el grader (en paralelo)
- Etiquetar a mano 50–100 salidas, con negativos.
- Acuerdo juez–humano por criterio; por debajo de ~85%, endurecer o dividir.
- Ejecutar el grader dos veces sobre la misma salida y comprobar que el veredicto es estable.
- **Mutation testing**, por tarea:
  - Mutantes de *solución* (estado incorrecto, efectos secundarios, duplicados, "dice que lo hizo pero no lo hizo") → deben dar FAIL.
  - Soluciones alternativas válidas → deben dar PASS.
  - Mutation score mínimo para admitir la tarea: 100% sobre los mutantes obligatorios.

### Fase 2 — Expansión sintética por condición
Por cada condición real, generar variantes desde una **especificación paramétrica** (al estilo Anchor):
- spec → estado inicial (seed) → objetivo → oracle que lo resuelve → instrucción en lenguaje natural → verifier de estado.
- **Ejes de variación:** las dimensiones de ChatGPT valen (ambigüedad, distractores, errores de tools, permisos, horizonte), pero **ancladas a una condición real**, no un producto cartesiano libre.
- **Siempre en pares:** cada "debe actuar" lleva un "no debe actuar / debe pedir confirmación".
- **Filtros de admisión** (la checklist de ChatGPT, más lo que añade Anthropic):
  - Tiene solución (el oracle pasa).
  - Un agente que no hace nada falla.
  - Los mutantes fallan y las soluciones alternativas pasan.
  - Es determinista (3 ejecuciones del oracle dan lo mismo).
  - La respuesta no está en el fixture ni en el contexto del agente.
  - **Todo lo que comprueba el verifier está dicho en la instrucción.** Esto lo puede revisar un LLM y luego una muestra humana.
  - No es un duplicado semántico de otra tarea.
- **Muestra humana:** revisar el 5–10% de cada lote nuevo antes de admitirlo.

### Fase 3 — Dificultad y ciclo de vida
- Ejecutar 3–5 modelos × 5 trials. Clasificar cada tarea en *regression* (todos ≥95%), *capability* (hay diferencias entre modelos) o *a auditar* (0% en todos, o inversiones raras).
- **No borrar las tareas al 0%: auditarlas.** Pueden estar rotas.
- **No generar en base a "dónde falla mi modelo",** sino en base a "qué condiciones de producción no cubro todavía". La cobertura manda sobre la discriminación.
- IRT solo cuando haya 15–20 o más checkpoints o modelos.

### Fase 4 — Decisión y mejora
- Métricas por tarea: pass^k (k=5), coste por tarea, latencia p50/p95 y nota por comprobación individual.
- `/claude-api hillclimb` con train y test para prompt, tools y modelo; un cambio por ronda.
- Para RL: **el benchmark final debe usar familias de tareas y, si se puede, una implementación de entorno distinta** de la usada para entrenar. Si no, las rarezas del simulador se filtran.

### Esquema de tarea recomendado
Ver `plantilla_tarea.yaml`.

---

## 4. Riesgos y cómo detectarlos

| Riesgo | Síntoma | Antídoto |
|---|---|---|
| El grader evalúa la confirmación | PASS con "Done" sin cambio de estado | Comprobación de estado + mutante "dice que lo hizo pero no lo hizo" |
| Tarea rota | 0/100 en todos los modelos | Auditar: ¿oracle?, ¿instrucción?, ¿grader? |
| Fuga de la respuesta | Nota alta sospechosa, varianza cero | Revisar fixture y contexto; poner las respuestas fuera de alcance |
| Estado compartido entre trials | Mejora del trial 1 al 5 | Empezar de cero en cada ejecución |
| Juez descalibrado | Acuerdo con humanos < 85% | Endurecer o dividir el criterio; juez fijo y distinto |
| Ruido tomado por mejora | +7 pts en 31 tareas | Intervalo de confianza; más trials o más tareas |
| Sobreajuste del harness | Train sube, test plano | Hillclimb con test reservado; no pegar fallos en el prompt |
| Saturación | Todo ≥95% | Graduar a regression y añadir tareas más difíciles; o pasar a optimizar coste y latencia |
| Muestreo adversarial | La suite solo "detecta" fallos del modelo A | Cobertura por condición, con dificultad justificada por humanos |
| Optimización unilateral | El agente actúa de más | Pares debe / no debe |

---

## 5. Preguntas abiertas

- **Cuánto pesar la respuesta frente al resultado.** El hilo dice "both" y la charla "the end state decides". Mi lectura: el resultado manda para PASS/FAIL, y "afirmar algo falso" cuenta como fallo aparte, incluso con el estado correcto. Merece confirmarlo en el transcript.
- **Tamaño mínimo para que la generación sintética aporte algo.** Ninguna fuente da cifras. Hay que medirlo: ¿mejora la correlación con producción cuando añades sintético?
- **Validez externa.** Ninguna fuente mide cuánto predice el eval el rendimiento real. Para un paper o un blog post, *esa* sería la contribución: comparar el eval sintético con métricas de producción, no solo cuántas tareas se generan.
- **El transcript de los 43 minutos** puede traer matices: el Q&A, más ejemplos, cifras dichas pero no escritas.

---

## 6. Si quieres hacer de esto un post o un experimento

La versión de ChatGPT ("Self-Evolving Verifiable Evals") compite con Anchor, AutoSciBench, SEBGen, Benchmark Factory y AutoBenchmark, que ya existen. Un ángulo menos trillado:

> **"Synthetic around real": ¿la expansión sintética anclada en fallos de producción predice mejor el rendimiento en producción que la generación libre o la adversarial?**

Brazos del experimento:
- (a) Solo fallos reales.
- (b) Reales + sintético anclado por condición.
- (c) Sintético libre por plantillas.
- (d) Sintético adversarial contra el modelo actual.

Métricas: validez (las comprobaciones de la Fase 1 y 2), correlación con métricas de producción, estabilidad del ranking de modelos y coste por tarea admitida.

---

## Fuentes

- Hilo: https://x.com/anmoltukrel/status/2127533657036366246
- Charla: https://anthropic.ondemand.goldcast.io/on-demand/097d2ea4-05cc-4e8b-b41d-5041a744307f
- Slides: https://staticassets.public-pr50.goldcast.io/event/097d2ea4-05cc-4e8b-b41d-5041a744307f/resources/n88U3GvSSAitHVjje6s0_evals-deck-slides-only-nov13.pdf
- Demystifying evals: https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents
- build-eval / hillclimb: https://claude.dev/blog/automating-eval-design-and-hillclimbing/
- Papers: ver `evals_raw/04_fuentes_web/papers_verificados.md`
