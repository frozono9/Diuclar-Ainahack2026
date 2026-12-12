"""Run the load study on one GPU: Whisper, the TTS and vLLM side by side, one vLLM configuration at a time.

    ASR   eval/voz/asr_server.py       (transformers fp16, one transcription at a time, as in mn5/prova.sbatch)
    TTS   eval/carga/tts_server.py     (Matxa ONNX; --tts-cuda for the GPU, else CPU), and/or
          eval/voz/tts_server.py       (OmniVoice fp16 on the same GPU, sentences of concurrent calls batched)
    LLM   vllm serve <merged model>    (prefix caching, hermes tool parser, max-model-len 8192), per config:
            base    bf16
            fp8     + --quantization fp8   (weights in FP8; only on GPUs with FP8, compute capability ≥ 8.9)
            ngram   + n-gram speculative decoding (prompt lookup)

For each config: start vLLM, one warm-up request, the ladder (eval/carga/gen.py), stop vLLM and wait for its memory
to be freed. Then the soak test at the measured capacity of --soak-config. Everything binds 127.0.0.1.

    python -m eval.carga.servir --gpu a100 --model /content/merged --asr-model /content/whisper \
        --configs base,ngram --soak-config base --profiles P --clips C --out /content/carga-out
    python -m eval.carga.servir ... --smoke          # < 5 min: base only, N = 1 and 4, short window

State goes to <out>/status.json after each step, so a poller can follow it.
"""
import argparse
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import time

import httpx

from eval.carga import stats

CONFIGS = {
    "base": [],
    "fp8": ["--quantization", "fp8"],
    "ngram": ["--speculative-config",
              json.dumps({"method": "ngram", "num_speculative_tokens": 4, "prompt_lookup_max": 4,
                          "prompt_lookup_min": 2})],
}
SERVED = "salamandra-7b-fc-lora2"
TTS_BUDGET_MS = 300  # plan.md, "Latencia": first TTS audio 0.2–0.3 s. Without a TTS the GPU's bound is 1.5 − 0.3 s
TTS_BACKENDS = ("matxa", "omnivoice")  # real TTS modes; "none" is the GPU bound without a TTS


def tts_plan(modes, config, all_configs=False):
    """[(mode, ladder key)] for one vLLM config. A real TTS is measured with base only unless all_configs: its cost
    does not depend on the LLM's configuration. Keys: base (Matxa, as before), base-omnivoice, base-sintts."""
    plan = []
    for mode in [m.strip() for m in modes.split(",") if m.strip()]:
        if mode not in TTS_BACKENDS + ("none",):
            raise ValueError(f"unknown TTS mode {mode!r}: {', '.join(TTS_BACKENDS + ('none',))}")
        if mode in TTS_BACKENDS and config != "base" and not all_configs:
            continue
        plan.append((mode, config if mode == "matxa" else f"{config}-{'sintts' if mode == 'none' else mode}"))
    return plan


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_health(url, proc, timeout_s, path="/health"):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        if proc.poll() is not None:
            return False
        try:
            if httpx.get(url + path, timeout=5).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(3)
    return False


class Proc:
    """A server we started, in its own process group, stopped by PID (never by name)."""

    def __init__(self, name, cmd, log, env=None):
        self.name, self.cmd = name, cmd
        self.log = open(log, "a")
        self.log.write(f"\n$ {' '.join(cmd)}\n")
        self.log.flush()
        self.p = subprocess.Popen(cmd, stdout=self.log, stderr=subprocess.STDOUT, env=env, start_new_session=True)

    def poll(self):
        return self.p.poll()

    def stop(self, timeout=60):
        if self.p.poll() is None:
            os.killpg(self.p.pid, signal.SIGTERM)
            try:
                self.p.wait(timeout)
            except subprocess.TimeoutExpired:
                os.killpg(self.p.pid, signal.SIGKILL)
                self.p.wait(30)
        self.log.close()


def gpu_apps():
    try:
        out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=20).stdout
        return {int(x) for x in out.split() if x.strip().isdigit()}
    except (OSError, subprocess.SubprocessError):
        return set()


def compute_capability():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=compute_cap,name", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=20).stdout.strip().splitlines()[0]
        cap, name = [x.strip() for x in out.split(",", 1)]
        return float(cap), name
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None, None


class Study:
    def __init__(self, args):
        self.a = args
        self.out = pathlib.Path(args.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.status = {"gpu": args.gpu, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "configs": {},
                       "state": "starting"}
        self.procs = []

    def save(self, **kw):
        self.status.update(kw)
        tmp = self.out / "status.json.tmp"
        tmp.write_text(json.dumps(self.status, indent=1))
        tmp.replace(self.out / "status.json")

    def env_for_servers(self):
        env = dict(os.environ)
        if self.a.vllm_pythonpath is not None:  # MN5: keep pylib-bench (mcp 1.x) out of vllm serve
            env["PYTHONPATH"] = self.a.vllm_pythonpath
        return env

    def start_side_servers(self):
        py = sys.executable
        self.asr_port = free_port()
        self.tts_ports = {}
        modes = {m.strip() for m in self.a.tts_modes.split(",")}
        env = dict(os.environ)
        if self.a.asr_ld_library_path:  # faster-whisper (CTranslate2) needs CUDA 12 libraries next to a CUDA 13 torch
            env["LD_LIBRARY_PATH"] = self.a.asr_ld_library_path + ":" + env.get("LD_LIBRARY_PATH", "")
        asr = Proc("asr", [py, "-m", "eval.voz.asr_server", "--model", self.a.asr_model, "--port", str(self.asr_port),
                           "--host", "127.0.0.1", "--backend", self.a.asr_backend, "--beam", str(self.a.asr_beam),
                           "--workers", str(self.a.asr_workers)],
                   self.out / "asr.log", env=env)
        self.procs.append(asr)
        tts = {}
        if "matxa" in modes and not self.a.no_tts:
            self.tts_ports["matxa"] = port = free_port()
            cmd = [py, "-m", "eval.carga.tts_server", "--port", str(port), "--sessions",
                   str(self.a.tts_sessions), "--threads", str(self.a.tts_threads)]
            cmd += ["--cuda"] if self.a.tts_cuda else []
            cmd += ["--model", self.a.tts_model] if self.a.tts_model else []
            tts["matxa"] = Proc("tts", cmd, self.out / "tts.log")
        if "omnivoice" in modes:  # on the GPU, loaded (and its fixed lines cached) before vLLM sizes its KV cache
            self.tts_ports["omnivoice"] = port = free_port()
            cmd = [py, "-m", "eval.voz.tts_server", "--backend", "omnivoice", "--host", "127.0.0.1", "--port",
                   str(port), "--steps", str(self.a.omni_steps), "--voice", self.a.omni_voice, "--batch",
                   str(self.a.omni_batch)]
            cmd += ["--model", self.a.omni_model] if self.a.omni_model else []
            env_omni = dict(os.environ)
            if self.a.omni_pythonpath:
                env_omni["PYTHONPATH"] = self.a.omni_pythonpath
            tts["omnivoice"] = Proc("tts-omnivoice", cmd, self.out / "tts-omnivoice.log", env=env_omni)
        self.procs += list(tts.values())
        if not wait_health(f"http://127.0.0.1:{self.asr_port}", asr.p, 900):
            raise RuntimeError("ASR server did not start (asr.log)")
        for backend, proc in tts.items():
            if not wait_health(f"http://127.0.0.1:{self.tts_ports[backend]}", proc.p, 900):
                raise RuntimeError(f"TTS server {backend} did not start ({proc.log.name})")
        self.status["asr_health"] = httpx.get(f"http://127.0.0.1:{self.asr_port}/health", timeout=10).json()
        for backend in tts:
            self.status[f"tts_health_{backend}" if backend != "matxa" else "tts_health"] = httpx.get(
                f"http://127.0.0.1:{self.tts_ports[backend]}/health", timeout=10).json()
        self.save(state="side servers up")

    def start_vllm(self, config):
        port = free_port()
        cmd = (self.a.vllm_cmd.split() + ["serve", self.a.model, "--served-model-name", SERVED, "--host", "127.0.0.1",
                                          "--port", str(port), "--max-model-len", "8192", "--gpu-memory-utilization",
                                          str(self.a.gpu_util), "--enable-prefix-caching",
                                          "--enable-auto-tool-choice", "--tool-call-parser", "hermes"]
               + (["--dtype", self.a.dtype] if self.a.dtype else []) + CONFIGS[config]
               + (self.a.vllm_extra.split() if self.a.vllm_extra else []))
        p = Proc(f"vllm-{config}", cmd, self.out / f"vllm-{config}.log", env=self.env_for_servers())
        t0 = time.time()
        if not wait_health(f"http://127.0.0.1:{port}", p.p, 1500):
            p.stop()
            raise RuntimeError(f"vLLM {config} did not start (vllm-{config}.log)")
        url = f"http://127.0.0.1:{port}/v1"
        httpx.post(f"{url}/chat/completions", timeout=120, json={
            "model": SERVED, "messages": [{"role": "user", "content": "Bon dia"}], "max_tokens": 8})
        return p, url, time.time() - t0

    def run_gen(self, label, url, extra, tts="matxa"):
        """tts: the backend whose server the calls use (matxa, omnivoice), or None/"none" for no TTS."""
        cmd = [sys.executable, "-m", "eval.carga.gen", "--label", label, "--llm-url", url, "--model", SERVED,
               "--asr-url", f"http://127.0.0.1:{self.asr_port}", "--profiles", self.a.profiles, "--clips",
               self.a.clips, "--out", str(self.out), "--ramp", str(self.a.ramp), "--note", self.a.note] + extra
        if tts and tts != "none":
            cmd += ["--tts-url", f"http://127.0.0.1:{self.tts_ports[tts]}"]
        else:
            cmd += ["--slo-ms", str(stats.SLO_P95_MS - TTS_BUDGET_MS)]
        with open(self.out / f"{label}.gen.log", "a") as log:
            subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=False)
        f = self.out / f"{label}.steps.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def run_config(self, config, ladder, window):
        cap, _ = compute_capability()
        if config == "fp8" and cap is not None and cap < 8.9:
            self.status["configs"][config] = {"skipped": f"compute capability {cap} < 8.9: no FP8"}
            self.save()
            return
        self.save(state=f"starting vLLM {config}")
        try:
            vllm, url, start_s = self.start_vllm(config)
        except RuntimeError as e:
            self.status["configs"][config] = {"error": str(e)}
            self.save()
            return
        try:
            for mode, key in tts_plan(self.a.tts_modes, config, self.a.tts_all_configs):
                if mode == "matxa" and self.a.no_tts:
                    continue
                self.save(state=f"ladder {key}")
                label = f"{self.a.gpu}-{key}" + ("-smoke" if self.a.smoke else "")
                lad = ladder if mode != "none" else self.ladder_for(config, ladder, key="base-sintts")
                steps = self.run_gen(label, url, ["--ladder", lad, "--window", str(window)], tts=mode)
                n, failed = stats.capacity(steps, p95_ms=steps[0]["slo_p95_ms"] if steps else stats.SLO_P95_MS)
                self.status["configs"][key] = {"capacity": n, "first_fail": failed, "vllm_start_s": start_s,
                                               "steps": [{k: s.get(k) for k in ("n", "turns", "errors", "pass", "why",
                                                                                "gpu_mem_max_gib")} for s in steps]}
                self.save()
                if key in self.a.soak_config.split(",") and self.a.soak and n > 0 and not self.a.smoke:
                    self.save(state=f"soak {key} N={n}")
                    soak = self.run_gen(f"{self.a.gpu}-{key}-soak", url, ["--soak", str(self.a.soak), "--n", str(n)],
                                        tts=mode)
                    self.status["configs"][key]["soak"] = {k: soak[-1].get(k) for k in
                                                           ("n", "turns", "errors", "pass", "why")} if soak else None
                    self.save()
        finally:
            before = gpu_apps()
            vllm.stop()
            for _ in range(30):  # its memory must be free before the next config loads
                if not (gpu_apps() & before) - {p.p.pid for p in self.procs}:
                    break
                time.sleep(2)

    def ladder_for(self, config, ladder, key="base"):
        """--skip-low: a config after base starts at the step below half of base's capacity, to save GPU time. The
        steps it skips passed with base, and the variants only make the LLM faster or give it more KV cache."""
        base = self.status["configs"].get(key, {}).get("capacity")
        if not self.a.skip_low or config == "base" or not base:
            return ladder
        steps = [int(x) for x in ladder.split(",")]
        low = [x for x in steps if x <= base / 2]
        start = low[-1] if low else steps[0]
        return ",".join(str(x) for x in steps if x >= start)

    def run(self):
        cap, name = compute_capability()
        self.save(state="starting", gpu_name=name, compute_capability=cap)
        try:
            self.start_side_servers()
            configs = ["base"] if self.a.smoke else self.a.configs.split(",")
            ladder = "1,4" if self.a.smoke else self.a.ladder
            window = 40 if self.a.smoke else self.a.window
            for c in configs:
                self.run_config(c, ladder, window)
            self.save(state="done", finished=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        except Exception as e:  # noqa: BLE001
            self.save(state="failed", error=f"{type(e).__name__}: {e}")
            raise
        finally:
            for p in self.procs:
                p.stop()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gpu", required=True, help="label: a100, l4, t4, h100")
    ap.add_argument("--model", required=True, help="merged salamandra-7b-fc + LoRA v2")
    ap.add_argument("--asr-model", required=True)
    ap.add_argument("--asr-backend", default="transformers", choices=("transformers", "faster-whisper"))
    ap.add_argument("--asr-beam", type=int, default=5)
    ap.add_argument("--asr-workers", type=int, default=1)
    ap.add_argument("--asr-ld-library-path", default=None)
    ap.add_argument("--tts-model", default=None)
    ap.add_argument("--tts-cuda", action="store_true")
    ap.add_argument("--tts-sessions", type=int, default=4)
    ap.add_argument("--tts-threads", type=int, default=0)
    ap.add_argument("--no-tts", action="store_true", help="do not start the TTS server (only the sintts mode)")
    ap.add_argument("--tts-modes", default="matxa,none",
                    help="matxa, omnivoice: a real TTS, SLO 1.5 s; none: first audio = sentence ready, SLO 1.5 − 0.3 s")
    ap.add_argument("--omni-model", default=None, help="OmniVoice weights directory (default: Hugging Face)")
    ap.add_argument("--omni-steps", type=int, default=32)
    ap.add_argument("--omni-voice", default="F")
    ap.add_argument("--omni-batch", type=int, default=8, help="most sentences per OmniVoice generate() call")
    ap.add_argument("--omni-pythonpath", default=None, help="PYTHONPATH for the OmniVoice server (MN5: its wheels)")
    ap.add_argument("--tts-all-configs", action="store_true", help="also the matxa ladder for fp8 and ngram")
    ap.add_argument("--configs", default="base,fp8,ngram")
    ap.add_argument("--ladder", default="1,2,4,8,16,24,32,48,64")
    ap.add_argument("--window", type=float, default=120)
    ap.add_argument("--ramp", type=float, default=30)
    ap.add_argument("--soak", type=float, default=600)
    ap.add_argument("--soak-config", default="base", help="comma-separated configs to soak at their capacity")
    ap.add_argument("--gpu-util", type=float, default=0.75)
    ap.add_argument("--dtype", default=None, help="vLLM --dtype (T4 has no bf16: float16)")
    ap.add_argument("--vllm-cmd", default="vllm")
    ap.add_argument("--vllm-extra", default="")
    ap.add_argument("--vllm-pythonpath", default=None)
    ap.add_argument("--profiles", required=True)
    ap.add_argument("--clips", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--note", default="")
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--skip-low", action="store_true", help="configs after base skip the steps below base capacity/2")
    args = ap.parse_args(argv)
    tts_plan(args.tts_modes, "base")  # a typo in --tts-modes fails here, not after the servers have loaded
    Study(args).run()


if __name__ == "__main__":
    main()
