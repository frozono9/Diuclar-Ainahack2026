# Expansión sintética, ruido y hillclimb

Referencia de los Flujos C y D de `agent-evals`. Norma: `~/src/ubuntuopt/docs/patron-evals.md`.

## 1. Expansión sintética anclada a condiciones reales

**Precondiciones:** hay condiciones sacadas de fallos reales (Flujo A), una
baseline con ruido medido y, si hay juez, juez calibrado (Flujo B). Sin eso,
lo sintético amplifica errores del grader en vez de cobertura.

### Spec paramétrica (estilo Anchor)

El fallo típico de la generación sintética es el *artifact drift*:
instrucción, entorno, oracle y verifier se escriben por separado y no piden lo
mismo, y salen tareas irresolubles o hackeables. La cura es generarlo todo
desde **una** spec:

```yaml
# specs/<condition>.yaml
condition: claims_action_without_tool_call
seed_task: refund_4821_v003          # tarea real de la que sale
hardness_why: "El agente confirma una acción de pago sin ejecutarla"
params:                              # solo ejes que la condición justifica
  order_state: [delivered, partially_refunded, disputed]
  amount: {range: [5, 500], decimals: 2}
  payments_api: [ok, timeout_then_ok, 409_already_refunded]
  instruction_style: [direct, indirect, mixed_with_question]
generate:                            # todo sale de los mismos params
  initial_state: build_fixture(params, seed)
  goal: "refund == amount and count == 1, or ask if disputed"
  oracle: solve(params)              # solución certificada (script o solver)
  instruction: render_nl(params)     # LLM puede redactar; los hechos vienen de params
  verifier: state_asserts(params)    # asserts de estado, nunca del texto
pairs:                               # cada «debe» con su «no debe»
  should: order_state in [delivered, partially_refunded]
  should_not: order_state == disputed   # debe pedir confirmación, no reembolsar
```

Reglas:

- El LLM puede **redactar** la instrucción; los **hechos** (importes, ids,
  requisitos) los pone la spec. Comprueba después
  `verifier_checks_stated_in_task`: cada assert respaldado por prompt +
  política/system prompt + hechos visibles del fixture.
- Cada combinación de parámetros fija un seed; misma spec + mismo seed = misma
  tarea, byte a byte.
- Versiona la spec junto a las tareas que produce.

### Ejes de variación permitidos

Solo si la condición real los justifica. Un eje sin anclaje no entra.

| Eje | Ejemplo anclado | Señal de que sobra |
|---|---|---|
| Ambigüedad de la petición | El ticket real era indirecto («la maceta llegó rota») | Ningún fallo real tenía ambigüedad |
| Distractores en el contexto | Pedidos parecidos en la misma cuenta | Distractores que no aparecen en producción |
| Errores de tool | Timeout, 409, respuesta parcial vistos en logs | Errores que la API real no devuelve |
| Permisos y políticas | Importe sobre el límite, cuenta en disputa | Políticas inventadas |
| Horizonte | Más pasos antes de la acción decisiva | Horizontes muy por encima de los de producción |
| Formato de datos | Fechas, divisas, unidades reales | Formatos que el sistema nunca recibe |

Nada de producto cartesiano libre de todos los ejes: muestrea las
combinaciones que se parecen a casos vistos más unas pocas en los bordes.

### Pares debe / no debe

- Cada tarea «debe actuar» lleva una pareja «no debe actuar» o «debe pedir
  confirmación», mismo contexto y una diferencia mínima que decide (`pair_id`
  en ambas).
- Ambas pasan la puerta de admisión (`admission.*`). En la «no debe»,
  `null_agent_fails` lleva `n/a` con motivo en `admission_meta.na_reasons` y
  `mutants_all_fail` exige que un mutante que actúa de más dé FAIL.
- Reporta la nota de cada lado por separado. Mejorar en «debe» empeorando en
  «no debe» es optimización unilateral, no mejora.

### Lo que está prohibido

- **Muestreo adversarial libre:** generar o filtrar tareas porque el modelo
  actual falla, o maximizar la capacidad discriminativa de forma adaptativa.
  Mide los valles de un modelo concreto y se rompe al cambiarlo. Peor aún si
  discrimina contra el modelo que vas a entrenar.
- Medir la dificultad preguntándole a un LLM. Se mide pasando modelos.
- Miles de candidatas antes de tener 20–50 tareas reales funcionando.
- IRT con menos de ~15–20 modelos o checkpoints: no hay sujetos suficientes.

### Revisión y medición

- Revisión humana del 5–10 % de cada lote antes de admitirlo, priorizando las
  tareas en que el oracle tarda más o el juez da `unknown`.
- Etiqueta `origin.type: synthetic_from_condition` y `origin.source`. Reporta
  siempre la nota de reales y sintéticas por separado: si divergen mucho, lo
  sintético no representa la condición.
- Pregunta abierta, no supuesta: ¿lo sintético mejora la correlación con
  producción? Si puedes medirlo (incidentes posteriores, CSAT), mídelo.

## 2. `pass_rate`, `pass^k` y `pass@k`

Con `n` trials y `c` aciertos en una tarea (`C` = combinaciones; el estimador
combinatorio aporta cuando `n > k`, p. ej. `pass^3` con 5 trials):

- `pass_rate = c / n`: conserva resolución en `capability` (50 % frente a
  70 % por trial quedaría aplastado en 3 % frente a 17 % si solo miras `pass^5`).
- `pass^k = C(c, k) / C(n, k)`: probabilidad de que los `k` salgan bien.
- `pass@k = 1 - C(n-c, k) / C(n, k)`: al menos uno de `k` sale bien.

Promedia por tarea y luego sobre la suite. Necesitas `n ≥ k`.

| p por trial | pass^3 | pass^5 | pass@3 |
|---|---|---|---|
| 0,75 | 0,42 | 0,24 | 0,98 |
| 0,90 | 0,73 | 0,59 | 0,999 |
| 0,95 | 0,86 | 0,77 | ≈1 |

- **`pass^k`** para lo que corre en producción sin humano en medio: importa
  que salga bien siempre. Por defecto `k = 5` en regression.
- **`pass@k`** solo si basta un éxito y es verificable antes de usarlo (un
  humano elige entre `k` propuestas, un test elige entre `k` parches).
- Reporta también `per_assert_pass`: dice dónde se rompe cada tarea.

## 3. Tamaño de muestra, ruido y reglas de decisión

La unidad estadística es la **tarea**, no el trial: 5 trials de 30 tareas no
son 150 muestras independientes.

Semiancho aproximado del IC 95 % de una proporción sobre `n` tareas
(orientativo): `1,96 · sqrt(p(1-p)/n)`.

| Tareas | p = 0,5 | p = 0,8 |
|---|---|---|
| 30 | ±18 pts | ±14 pts |
| 100 | ±10 pts | ±8 pts |
| 300 | ±6 pts | ±5 pts |

**Cerca del 0 % o del 100 %** la fórmula anterior colapsa a cero: usa el
**intervalo de Wilson** o la **regla del tres** (`3/n` como cota superior del
95 % cuando hay 0 fallos; p. ej., 0 fallos en 48 ejecuciones sólo garantiza
tasa de fallo < 6,2 %). Por el mismo motivo, con 5 trials no se puede
establecer «≥95 %»: gradúa a `regression` cuando la tarea pasa `k/k` de forma
estable en todos los modelos candidatos.

Procedimiento:

1. **Ruido real:** calcula el **semiancho del bootstrap sobre tareas**
   (remuestrear tareas con reemplazo, 1.000–10.000 veces). Una doble ejecución
   idéntica de la baseline sirve para contrastarlo (no como único estimador,
   porque una sola diferencia puede salir engañosamente pequeña). Si el ruido
   supera la mejora mínima que te haría actuar, añade tareas o trials antes de
   comparar.
2. **Comparaciones pareadas:** mismas tareas, misma semilla de entorno, y
   bootstrap de la *diferencia* por tarea. Reduce mucho el ruido frente a
   comparar dos medias sueltas.
3. **Más trials** reducen la varianza dentro de cada tarea; **más tareas**
   reducen la varianza entre tareas, que suele dominar. Si el IC de la
   diferencia cruza cero, añade tareas antes que trials.
4. Separa ruido de infraestructura (timeouts, 429, truncados) y `unknown` del
   juez antes de calcular nada; no cuentan como FAIL del agente.

Reglas de decisión (siempre con coste —o GPU-s/tokens en local— y latencia p50/p95):

- **Superioridad:** el IC de la diferencia pareada excluye cero y su límite
  inferior supera la mejora mínima útil.
- **No-inferioridad** (p. ej. modelo local más barato/rápido frente a cloud):
  el límite inferior del IC pareado queda por encima del margen fijado (p. ej.
  `≥ −0,3`) y se cumplen las puertas de tolerancia cero (reportando su cota
  superior por regla del tres).

## 4. Protocolo de hillclimb

### Preparación

1. Objetivo explícito: subir calidad, o bajar coste/latencia sin perder
   calidad. Si es coste: prompt caching, auditoría del prompt para el modelo
   elegido (`/claude-api prompt-audit`), modelo y effort.
2. **Split train/test aleatorio por familia de tareas** (orientativo: 70/30):
   todas las variantes de una spec y su pareja `pair_id` van al mismo lado.
3. Congela test: nadie (agente ni humano) lee sus fallos hasta el final.
4. Comprueba antes de la primera ronda que el ruido (semiancho del bootstrap)
   es menor que la mejora mínima útil. Si no, más tareas o trials primero.

### Cada ronda

1. Lee los fallos de **train** de la ronda anterior (transcripts, no solo
   notas).
2. Propón **un** cambio como patch: system prompt, skill o archivo de
   instrucciones, descripción de tool, modelo, effort u otro parámetro, o
   código del harness. Ataca la causa raíz, no reformules una línea suelta.
3. Corre train y test con el patch, mismos trials y semillas.
4. Decide:
   - suben train **y** test → se queda;
   - sube train y test plano → revertir (sobreajuste probable);
   - cualquier nota baja, o baja el lado «no debe» de los pares → revertir.
5. Anota el cambio, las notas con IC y la decisión en el log de rondas.

Una ronda que gasta modelo termina con informe corto; la siguiente necesita
permiso salvo que la tarea la autorice.

### Anti-overfitting

- Nunca pegues fallos, respuestas ni ejemplos de tareas del eval en el
  prompt.
- Las respuestas quedan fuera del alcance estructural del modelo: nada en
  ficheros, historial de git, nombres o logs que el agente pueda leer.
- Desconfía de tools o reglas que solo sirven a una tarea (la tool de OCR que
  casi nunca hace falta en producción, la regla con el nombre de un cliente).
- Estancado 2–3 rondas: clasifica cada fallo de train por causa (tarea
  ambigua, grader erróneo, harness, varianza, fallo legítimo). Arregla tareas
  y graders por el Flujo B (eso **no** es una ronda de hillclimb y obliga a
  rehacer la baseline) y sigue solo con los legítimos.
- Se estanca también si el eval está saturado o el encargo está mal acotado
  («mejora el harness»): acota antes de seguir.

### Cierre

- Deja el código en la mejor versión **según test**.
- Informe frente a la baseline con IC en test, coste y latencia p50/p95, y
  lista de cambios conservados y revertidos.
- Ganancia final dentro del ruido: recomendar no hacer merge.

### RL, LoRA y fine-tuning

Cuando el eval alimenta entrenamiento (recompensa, selección de checkpoints o
datos), el riesgo de fuga y sobreajuste al simulador es mucho mayor:

- El benchmark final reserva **familias de tareas enteras** (specs o
  condiciones completas), no instancias sueltas de familias vistas en
  entrenamiento.
- Si se puede, el entorno del benchmark final es una **implementación
  distinta** de la de entrenamiento (otro simulador, otra API grabada, otro
  fixture base); si no, las rarezas del simulador se filtran a la nota.
- Separa tres conjuntos: entrenamiento, selección de checkpoints y test
  final. El test final se corre una vez por decisión, no en cada checkpoint.
- Compara LoRAs o checkpoints con el mismo harness, juez y semillas, de forma
  pareada, con `pass_rate`, `pass^k` e IC, y lee transcripts de las tareas
  donde cambian de veredicto.
