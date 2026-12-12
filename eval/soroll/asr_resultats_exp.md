Split: all. WER % (itn + normalised) · entities % · speech the rule calls `soroll` %; noise only: % with text · % the rule lets through as `ok`. ms: p50/p95 on this GPU.

| config | canal | net | 10 dB | 5 dB | 0 dB | soroll sol: text / ok | ms |
|---|---|---|---|---|---|---|---|
| base | lp8k | 8.5 · 84.0 · 1.6 | 11.2 · 80.0 · 0.0 | 24.6 · 77.3 · 1.6 | 65.8 · 36.0 · 9.4 | 75.0 / 8.9 | 1170/3398 |
| beam5 | lp8k | 8.9 · 84.0 · 1.6 | 11.2 · 80.0 · 0.0 | 22.1 · 77.3 · 1.6 | 61.1 · 44.0 · 7.8 | 75.0 / 9.8 | 1176/2541 |
| ctx | lp8k | 7.2 · 84.0 · 0.0 | 11.4 · 80.0 · 0.0 | 23.7 · 78.7 · 0.5 | 59.8 · 40.0 · 7.8 | 52.7 / 5.4 | 1034/3242 |
| lexic | lp8k | 7.6 · 84.0 · 1.6 | 12.3 · 80.0 · 1.6 | 24.9 · 78.7 · 1.6 | 60.3 · 44.0 · 21.9 | 72.3 / 8.0 | 1308/3898 |
| rnnoise | lp8k | 8.9 · 84.0 · 1.6 | 36.2 · 52.0 · 9.4 | 50.5 · 56.0 · 8.3 | 135.3 · 0.0 · 45.3 | 75.0 / 8.0 | 1358/4907 |
| t0 | lp8k | 8.5 · 84.0 · 1.6 | 10.8 · 80.0 · 1.6 | 24.0 · 77.3 · 3.1 | 81.2 · 36.0 · 23.4 | 56.2 / 8.9 | 496/690 |
| vad | lp8k | 8.5 · 84.0 · 0.0 | 11.8 · 76.0 · 0.0 | 24.1 · 74.7 · 2.1 | 66.2 · 28.0 · 9.4 | 31.2 / 8.9 | 564/1371 |

Per noise (WER %):

| config | canal | soroll | 10 | 5 | 0 | només: text / ok |
|---|---|---|---|---|---|---|
| base | lp8k | babble | 11.2 | 21.6 | 65.8 | 43.8 / 0.0 |
| base | lp8k | cafeteria |  | 14.4 |  | 68.8 / 0.0 |
| base | lp8k | meeting |  |  |  | 93.8 / 6.2 |
| base | lp8k | restaurant |  |  |  | 81.2 / 0.0 |
| base | lp8k | square |  |  |  | 75.0 / 6.2 |
| base | lp8k | talker |  | 37.8 |  | 87.5 / 50.0 |
| base | lp8k | traffic |  |  |  | 75.0 / 0.0 |
| beam5 | lp8k | babble | 11.2 | 19.7 | 61.1 | 37.5 / 0.0 |
| beam5 | lp8k | cafeteria |  | 13.5 |  | 81.2 / 0.0 |
| beam5 | lp8k | meeting |  |  |  | 93.8 / 12.5 |
| beam5 | lp8k | restaurant |  |  |  | 75.0 / 0.0 |
| beam5 | lp8k | square |  |  |  | 68.8 / 6.2 |
| beam5 | lp8k | talker |  | 33.0 |  | 93.8 / 50.0 |
| beam5 | lp8k | traffic |  |  |  | 75.0 / 0.0 |
| ctx | lp8k | babble | 11.4 | 24.9 | 59.8 | 68.8 / 0.0 |
| ctx | lp8k | cafeteria |  | 14.2 |  | 43.8 / 0.0 |
| ctx | lp8k | meeting |  |  |  | 87.5 / 0.0 |
| ctx | lp8k | restaurant |  |  |  | 37.5 / 0.0 |
| ctx | lp8k | square |  |  |  | 37.5 / 0.0 |
| ctx | lp8k | talker |  | 32.1 |  | 81.2 / 37.5 |
| ctx | lp8k | traffic |  |  |  | 12.5 / 0.0 |
| lexic | lp8k | babble | 12.3 | 26.0 | 60.3 | 100.0 / 0.0 |
| lexic | lp8k | cafeteria |  | 14.0 |  | 56.2 / 0.0 |
| lexic | lp8k | meeting |  |  |  | 100.0 / 6.2 |
| lexic | lp8k | restaurant |  |  |  | 56.2 / 0.0 |
| lexic | lp8k | square |  |  |  | 56.2 / 0.0 |
| lexic | lp8k | talker |  | 34.7 |  | 93.8 / 50.0 |
| lexic | lp8k | traffic |  |  |  | 43.8 / 0.0 |
| rnnoise | lp8k | babble | 36.2 | 68.9 | 135.3 | 68.8 / 0.0 |
| rnnoise | lp8k | cafeteria |  | 22.2 |  | 68.8 / 0.0 |
| rnnoise | lp8k | meeting |  |  |  | 93.8 / 0.0 |
| rnnoise | lp8k | restaurant |  |  |  | 75.0 / 0.0 |
| rnnoise | lp8k | square |  |  |  | 68.8 / 0.0 |
| rnnoise | lp8k | talker |  | 60.5 |  | 87.5 / 56.2 |
| rnnoise | lp8k | traffic |  |  |  | 62.5 / 0.0 |
| t0 | lp8k | babble | 10.8 | 21.4 | 81.2 | 12.5 / 0.0 |
| t0 | lp8k | cafeteria |  | 14.2 |  | 56.2 / 0.0 |
| t0 | lp8k | meeting |  |  |  | 62.5 / 6.2 |
| t0 | lp8k | restaurant |  |  |  | 56.2 / 0.0 |
| t0 | lp8k | square |  |  |  | 68.8 / 6.2 |
| t0 | lp8k | talker |  | 36.6 |  | 81.2 / 50.0 |
| t0 | lp8k | traffic |  |  |  | 56.2 / 0.0 |
| vad | lp8k | babble | 11.8 | 20.3 | 66.2 | 43.8 / 0.0 |
| vad | lp8k | cafeteria |  | 13.7 |  | 6.2 / 0.0 |
| vad | lp8k | meeting |  |  |  | 87.5 / 12.5 |
| vad | lp8k | restaurant |  |  |  | 0.0 / 0.0 |
| vad | lp8k | square |  |  |  | 6.2 / 0.0 |
| vad | lp8k | talker |  | 38.3 |  | 75.0 / 50.0 |
| vad | lp8k | traffic |  |  |  | 0.0 / 0.0 |
