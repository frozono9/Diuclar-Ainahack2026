# Avaluació del repte 4

El banc de proves de xat va fer servir el mateix agent que la demo de veu, amb files congelades de les fonts municipals oficials. Cada perfil va respondre les mateixes vuit consultes cinc vegades en cadascuna de dues tandes. Les proves de xat es van puntuar abans del pas de síntesi.

| Perfil | Primera tanda | Repetició |
| --- | ---: | ---: |
| Salamandra 7B FC + LoRA v2 | 40/40 | 40/40 |
| ALIA 40B amb raonament | 39/40 | 39/40 |
| GLM 5.3 | 40/40 | 39/40 |
| GLM 5.3 Flash | 40/40 | 39/40 |
| ALIA 40B | 34/40 | 35/40 |
| Gemma 4 | 35/40 | 35/40 |
| Prelude 9B amb raonament | 35/40 | 35/40 |
| Qwen 3.6 | 35/40 | 32/40 |
| Prelude 9B | 30/40 | 30/40 |
| Qwen 4 35B A3B | 17/40 | 20/40 |
| DeepSeek V4 Flash | 15/40 | 15/40 |

Salamandra va resoldre els vuit casos en tots cinc intents de la repetició. L'interval del 95 % agrupat per cas és del 67,6 % al 100 %. A la repetició, quatre peticions van tornar un HTTP 503 al primer intent i es van recuperar amb un reintent.

La gravació de la targeta sanitària a la presentació mostra un altre recorregut, amb reconeixement de veu, consulta del tràmit, confirmació per a l'enviament simulat i traspàs a l'operadora. Els altres resultats històrics del 012 i de latència es recullen a [cifras.md](cifras.md).
