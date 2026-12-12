// The phone line in the browser, shared by /prova, /telefon and /consola.
//
// Microphone → AudioWorklet → 8 kHz → G.711 μ-law (Sun's algorithm, as Python's audioop and Twilio) in 20 ms
// frames → /ws with the Twilio Media Streams protocol (connected, start, media, dtmf, stop). What comes back
// ("media", "clear") is decoded and scheduled on the same AudioContext.
//
// The AudioContext must be created inside a user gesture (Safari only plays audio from such a context), so the
// pages create it in their click handler and pass it in.
"use strict";

// ---------------------------------------------------------------- G.711 μ-law
const SEG_END = [0x3f, 0x7f, 0xff, 0x1ff, 0x3ff, 0x7ff, 0xfff, 0x1fff];
export function linToUlaw(pcm) {  // 16-bit sample → μ-law byte (14-bit, segment search)
  pcm >>= 2;
  let mask = 0xff;
  if (pcm < 0) { pcm = -pcm; mask = 0x7f; }
  if (pcm > 8159) pcm = 8159;
  pcm += 0x21;
  let seg = 0;
  while (seg < 8 && pcm > SEG_END[seg]) seg++;
  if (seg >= 8) return 0x7f ^ mask;
  return ((seg << 4) | ((pcm >> (seg + 1)) & 0xf)) ^ mask;
}
export function ulawToLin(u) {
  u = ~u & 0xff;
  const sign = u & 0x80, exp = (u >> 4) & 7, mant = u & 0x0f;
  const s = (((mant << 3) + 0x84) << exp) - 0x84;
  return sign ? -s : s;
}
export const ULAW_SILENCE = 0xff;
export const b64 = (bytes) => { let s = ""; for (const b of bytes) s += String.fromCharCode(b); return btoa(s); };
export const unb64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));

/** The directory of the current page ("/" for /prova, /telefon or /consola): the server's routes hang from it. */
export const base = () => location.pathname.replace(/[^/]*$/, "");
export const wsUrl = (path) => `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${base()}${path}`;

// ---------------------------------------------------------------- capture
async function microphoneNode(ctx, process) {
  try {
    if (!ctx.__capLoaded) {
      await ctx.audioWorklet.addModule(new URL("./cap-worklet.js", import.meta.url).href);
      ctx.__capLoaded = true;
    }
    const node = new AudioWorkletNode(ctx, "cap");
    node.port.onmessage = (event) => process(event.data);
    return node;
  } catch (error) {
    // Older WebViews and restricted WebKit sessions may block AudioWorklet.
    if (!ctx.createScriptProcessor) throw error;
    const node = ctx.createScriptProcessor(1024, 1, 1);
    node.onaudioprocess = (event) => process(event.inputBuffer.getChannelData(0));
    return node;
  }
}

/**
 * The microphone's rate (44.1 or 48 kHz) down to the line's 8 kHz: a windowed-sinc low-pass at 3.7 kHz, evaluated
 * only where an output sample falls, then a one-pole high-pass at 80 Hz (rumble, handling noise). A plain average
 * of each output sample's span folds the sibilants above 4 kHz back into the band, and the ASR hears them as noise.
 *   const d = new Downsampler(ctx.sampleRate); const y = d.push(block);   // Float32Array in, Float32Array out
 */
export class Downsampler {
  constructor(rateIn, rateOut = 8000, cutoff = 3700) {
    this.step = rateIn / rateOut;
    const taps = Math.max(31, Math.round(48 * this.step) | 1), mid = (taps - 1) / 2, fc = cutoff / rateIn;
    const h = new Float32Array(taps);
    let sum = 0;
    for (let k = 0; k < taps; k++) {
      const t = k - mid, sinc = t === 0 ? 2 * fc : Math.sin(2 * Math.PI * fc * t) / (Math.PI * t);
      const blackman = 0.42 - 0.5 * Math.cos(2 * Math.PI * k / (taps - 1)) + 0.08 * Math.cos(4 * Math.PI * k / (taps - 1));
      h[k] = sinc * blackman; sum += h[k];
    }
    for (let k = 0; k < taps; k++) h[k] /= sum;
    this.h = h; this.taps = taps;
    this.buf = new Float32Array(0);
    this.pos = taps - 1;                        // the newest input sample the next output needs
    this.hp = Math.exp(-2 * Math.PI * 80 / rateOut); this.x1 = 0; this.y1 = 0;
  }
  _at(i) {                                      // the low-pass output whose newest input sample is buf[i]
    const h = this.h, buf = this.buf;
    let acc = 0;
    for (let k = 0, j = i; k < this.taps; k++, j--) acc += h[k] * buf[j];
    return acc;
  }
  push(x) {
    const joined = new Float32Array(this.buf.length + x.length);
    joined.set(this.buf); joined.set(x, this.buf.length);
    this.buf = joined;
    const out = [];
    for (;;) {
      const i = Math.floor(this.pos), f = this.pos - i;
      if (i + (f > 1e-9 ? 1 : 0) >= joined.length) break;
      let s = this._at(i);
      if (f > 1e-9) s += (this._at(i + 1) - s) * f;   // a fractional step (44.1 kHz): between two low-passed samples
      const y = this.hp * (this.y1 + s - this.x1);
      this.x1 = s; this.y1 = y;
      out.push(y);
      this.pos += this.step;
    }
    const drop = Math.max(0, Math.floor(this.pos) - (this.taps - 1));
    if (drop) { this.buf = joined.slice(drop); this.pos -= drop; }
    return Float32Array.from(out);
  }
}

export const WIDE_RATE = 16000;  // the browser line's wideband uplink: 16 kHz PCM16, what the ASR listens at

/**
 * Microphone → 20 ms frames. onFrame(Uint8Array), onLevel(peak 0..1). Returns {stop()}.
 * Frames are 160 bytes of 8 kHz μ-law (a telephone line, as Twilio sends it) or, with { wide: true }, 640 bytes of
 * 16 kHz PCM16 little endian: a browser is not a telephone line, and the ASR hears much better with the full band.
 */
export async function capture(ctx, stream, onFrame, onLevel, { wide = false } = {}) {
  if (ctx.state !== "running") await ctx.resume();
  const source = ctx.createMediaStreamSource(stream);
  const size = wide ? 320 : 160;
  let pcm = new Int16Array(size), ulaw = new Uint8Array(size), n = 0;
  const down = wide ? new Downsampler(ctx.sampleRate, WIDE_RATE, 7400) : new Downsampler(ctx.sampleRate);
  const node = await microphoneNode(ctx, (x) => {
    let peak = 0;
    for (const v of x) peak = Math.max(peak, Math.abs(v));
    if (onLevel) onLevel(peak);
    for (const s of down.push(x)) {
      const v = Math.max(-32768, Math.min(32767, Math.round(s * 32767)));
      if (wide) pcm[n++] = v; else ulaw[n++] = linToUlaw(v);
      if (n === size) {                                    // 20 ms
        if (wide) {
          const bytes = new Uint8Array(size * 2), view = new DataView(bytes.buffer);
          for (let i = 0; i < size; i++) view.setInt16(2 * i, pcm[i], true);
          onFrame(bytes);
        } else { onFrame(ulaw); ulaw = new Uint8Array(size); }
        n = 0;
      }
    }
  });
  // Keep the graph active in WebKit without playing the microphone locally.
  const silent = ctx.createGain();
  silent.gain.value = 0;
  source.connect(node).connect(silent).connect(ctx.destination);
  return {
    stop() {
      if (node.port) node.port.onmessage = null;
      else node.onaudioprocess = null;
      source.disconnect();
      node.disconnect();
      silent.disconnect();
    },
  };
}

/** Opens the microphone for a call (echo cancellation: the phone's speaker must not reach the line). */
export async function openMic() {
  if (!navigator.mediaDevices?.getUserMedia) throw new DOMException("Microphone unavailable", "NotSupportedError");
  try {
    return await navigator.mediaDevices.getUserMedia({ audio: {
      channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
    } });
  } catch (error) {
    if (!["OverconstrainedError", "NotReadableError", "NotSupportedError", "AbortError"].includes(error.name)) throw error;
    return navigator.mediaDevices.getUserMedia({ audio: true });
  }
}

// ---------------------------------------------------------------- playback
/** μ-law 8 kHz chunks played back to back on one timeline; clear() drops what is queued. */
export class Player {
  constructor(ctx, { lead = 0.05, maxAhead = 0, dest = null } = {}) {
    this.ctx = ctx; this.lead = lead; this.maxAhead = maxAhead; this.dest = dest || ctx.destination;
    this.at = 0; this.playing = new Set(); this.native8k = true;
    this.boost = false;
  }
  _buffer(u) {
    if (this.native8k) {
      try {
        const buf = this.ctx.createBuffer(1, u.length, 8000);
        const ch = buf.getChannelData(0);
        for (let i = 0; i < u.length; i++) ch[i] = ulawToLin(u[i]) / 32768;
        return buf;
      } catch (e) { this.native8k = false; }  // an engine without 8 kHz buffers: upsample here
    }
    const r = this.ctx.sampleRate / 8000, n = Math.floor(u.length * r);
    const buf = this.ctx.createBuffer(1, n, this.ctx.sampleRate), ch = buf.getChannelData(0);
    for (let i = 0; i < n; i++) {
      const p = i / r, j = Math.floor(p), f = p - j;
      const a = ulawToLin(u[j]) / 32768, b = j + 1 < u.length ? ulawToLin(u[j + 1]) / 32768 : a;
      ch[i] = a + (b - a) * f;
    }
    return buf;
  }
  push(u) {
    const ctx = this.ctx;
    if (!ctx || ctx.state === "closed" || !u.length) return;
    const buf = this._buffer(u);
    if (this.boost) {
      // Bring quiet speech up by about 6 dB and roll off peaks below full scale.
      const pcm = buf.getChannelData(0);
      for (let i = 0; i < pcm.length; i++) pcm[i] = Math.tanh(2 * pcm[i]);
    }
    const src = ctx.createBufferSource();
    src.buffer = buf; src.connect(this.dest);
    const now = ctx.currentTime;
    if (this.at < now + 0.005) this.at = now + this.lead;          // underrun: start again with some lead
    else if (this.maxAhead && this.at > now + this.maxAhead) this.at = now + this.lead;  // drifted: catch up
    src.start(this.at); this.at += buf.duration;
    this.playing.add(src);
    src.onended = () => this.playing.delete(src);
  }
  clear() {
    for (const s of this.playing) { try { s.stop(); } catch (e) {} }
    this.playing.clear(); this.at = 0;
  }
  get busy() { return this.ctx && this.at > this.ctx.currentTime; }
}

// ---------------------------------------------------------------- tones
const DTMF = { "1": [697, 1209], "2": [697, 1336], "3": [697, 1477], "4": [770, 1209], "5": [770, 1336], "6": [770, 1477],
  "7": [852, 1209], "8": [852, 1336], "9": [852, 1477], "*": [941, 1209], "0": [941, 1336], "#": [941, 1477] };

/** A short key tone (dual tone, as a phone keypad), or a European ringback beep (425 Hz) with tone(ctx, null, s). */
export function tone(ctx, key, seconds = 0.12, volume = 0.08) {
  if (!ctx || ctx.state === "closed") return;
  const freqs = key ? DTMF[key] : [425];
  if (!freqs) return;
  const t = ctx.currentTime + 0.01, g = ctx.createGain();
  g.gain.setValueAtTime(0, t);
  g.gain.linearRampToValueAtTime(volume, t + 0.01);
  g.gain.setValueAtTime(volume, t + seconds - 0.02);
  g.gain.linearRampToValueAtTime(0, t + seconds);
  g.connect(ctx.destination);
  for (const f of freqs) {
    const o = ctx.createOscillator();
    o.frequency.value = f; o.connect(g); o.start(t); o.stop(t + seconds + 0.02);
  }
}

// ---------------------------------------------------------------- the call
/**
 * One call on /ws, as Twilio would place it.
 *   const call = new PhoneLine({ onStatus, onOpen, onClose, onEvent, onLevel, events: true });
 *   await call.start(ctx);   // ctx created in the click
 * onStatus("mic" | "mic-slow" | "connecting"), onOpen(), onClose({ code, failed, why }), onEvent(ev) (with events: true,
 * the call log from /prova/events), onLevel(peak).
 */
export class PhoneLine {
  constructor(handlers = {}) {
    this.h = handlers;
    const id = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
    this.sid = "MZ" + id();
    this.callSid = "CAprova" + id().slice(0, 25);
    this.ws = null; this.ctx = null; this.stream = null; this.cap = null; this.events = null; this.player = null;
    this.muted = false; this.closed = false; this.opened = false;
    this.wide = handlers.wide !== false;  // 16 kHz PCM uplink unless a page asks for the telephone's 8 kHz μ-law
  }
  _emit(name, ...a) { if (this.h[name]) this.h[name](...a); }

  /** Microphone first (its permission prompt), then the line. */
  async start(ctx) {
    this.ctx = ctx;
    this.player = new Player(ctx);
    this._emit("onStatus", "mic");
    const slow = setTimeout(() => { if (!this.closed) this._emit("onStatus", "mic-slow"); }, 4000);
    try { this.stream = await openMic(); } finally { clearTimeout(slow); }
    if (this.closed) { this.stream.getTracks().forEach((t) => t.stop()); return; }
    this._emit("onStatus", "capture");
    await this.attachMic();
  }

  async attachMic() {
    this.setMuted(this.muted);
    const stream = this.stream;
    const cap = await capture(this.ctx, stream, (frame) => this._send(frame), (peak) => this._emit("onLevel", this.muted ? 0 : peak),
      { wide: this.wide });
    if (this.closed) { cap.stop(); return; }
    this.cap = cap;
    const track = stream.getAudioTracks()[0];
    if (!track || track.readyState === "ended") throw new DOMException("Microphone lost", "NotReadableError");
    track.addEventListener("ended", () => this.recoverMic(stream), { once: true });
  }

  async recoverMic(stream) {
    if (this.closed || stream !== this.stream) return;
    // iOS may replace the input device mid-call. Keep the same line and consent state.
    if (this.recovering || !this.opened) { this.close({ failed: true, why: "mic" }); return; }
    this.recovering = true;
    this.cap.stop();
    const timeout = setTimeout(() => this.close({ failed: true, why: "mic", reason: "timeout" }), 8000);
    try {
      if (document.hidden) {
        await new Promise(resolve => {
          this.resumeMic = resolve;
          document.addEventListener("visibilitychange", resolve, { once: true });
        });
      }
      if (this.closed || document.hidden) return;
      this.stream = await openMic();
      if (this.closed) { this.stream.getTracks().forEach(t => t.stop()); return; }
      await this.attachMic();
    } catch (error) {
      this.close({ failed: true, why: "mic", reason: error.name });
    } finally {
      clearTimeout(timeout);
      this.recovering = false;
      this.resumeMic = null;
    }
  }

  /** Opens the websocket (after start(); /telefon waits for the ringback first). */
  connect() {
    if (this.closed || this.ws) return;
    this._emit("onStatus", "connecting");
    if (this.h.events) {
      this.events = new EventSource(`${base()}prova/events/${this.callSid}`);
      this.events.onmessage = (e) => this._emit("onEvent", JSON.parse(e.data));
    }
    let ws, timer;
    const fallback = () => {
      if (this.closed || this.opened || this.http) return;
      clearTimeout(timer);
      if (ws) {
        ws.onopen = ws.onclose = ws.onerror = ws.onmessage = null;
        ws.close();
        this.ws = null;
      }
      this.http = { frames: [] };
      this.exchange();
    };
    try { ws = this.ws = new WebSocket(wsUrl("ws")); }
    catch { fallback(); return; }
    timer = setTimeout(fallback, 1500);
    ws.onopen = () => {
      clearTimeout(timer);
      ws.send(JSON.stringify({ event: "connected", protocol: "Call", version: "1.0.0" }));
      ws.send(JSON.stringify({ event: "start", sequenceNumber: "1", streamSid: this.sid,
        start: { streamSid: this.sid, callSid: this.callSid, accountSid: "ACprova", tracks: ["inbound"],
                 customParameters: this.wide ? { uplink: "l16-16000" } : {},
                 mediaFormat: { encoding: "audio/x-mulaw", sampleRate: 8000, channels: 1 } } }));
      this.opened = true;
      this._emit("onOpen");
    };
    ws.onmessage = (e) => this.receive(JSON.parse(e.data));
    // Never re-dial an active call, which could duplicate a handoff or a message.
    ws.onclose = (e) => this.opened
      ? this.close({ code: e.code, failed: ![1000, 1005].includes(e.code), why: "closed", remote: true })
      : fallback();
    ws.onerror = () => this.opened ? this.close({ failed: true, why: "error", remote: true }) : fallback();
  }

  receive(m) {
    if (m.event === "media") this.player.push(unb64(m.media.payload));
    else if (m.event === "clear") this.player.clear();
    else if (m.event === "sms") this._emit("onSms", m.sms);  // no SMS gateway: the page shows it (telefon.html)
  }

  // Serial HTTPS batches keep audio and DTMF in order on networks that stall the upgrade.
  async exchange() {
    const http = this.http;
    if (this.closed) return;
    const abort = new AbortController();
    const timeout = setTimeout(() => abort.abort(), 5000);
    const start = performance.now();
    try {
      const response = await fetch(base() + "telefon/audio", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: abort.signal,
        body: JSON.stringify({ callSid: this.callSid, token: http.token, frames: http.frames.splice(0),
                               uplink: this.wide ? "l16-16000" : undefined }),
      });
      if (!response.ok) throw new Error("audio");
      const batch = await response.json();
      http.token = batch.token;
      if (this.closed) { this.stopHttp(); return; }
      for (const frame of batch.frames) this.receive(frame);
      if (batch.closed) { this.close({ remote: true }); return; }
      if (!this.opened) { this.opened = true; this._emit("onOpen"); }
      http.timer = setTimeout(() => this.exchange(), Math.max(0, 60 - (performance.now() - start)));
    } catch {
      this.close({ failed: true, why: abort.signal.aborted ? "http-timeout" : "http-error" });
    } finally { clearTimeout(timeout); }
  }

  stopHttp() {
    const http = this.http;
    clearTimeout(http.timer);
    if (!http.token || http.stopped) return;
    http.stopped = true;
    fetch(base() + "telefon/audio", {
      method: "POST", headers: { "Content-Type": "application/json" }, keepalive: true,
      body: JSON.stringify({ token: http.token, frames: [], stop: true }),
    }).catch(() => {});
  }

  send(frame) {
    if (this.closed || !this.opened) return;
    if (this.http) {
      if (this.http.frames.length >= 100) this.close({ failed: true, why: "http-slow" });
      else this.http.frames.push(frame);
    } else if (this.ws?.readyState === 1) this.ws.send(JSON.stringify(frame));
  }

  _send(frame) {
    if (this.muted) frame = this.wide ? new Uint8Array(640) : new Uint8Array(160).fill(ULAW_SILENCE);
    const media = this.wide ? { payload: b64(frame), rate: WIDE_RATE } : { payload: b64(frame) };
    this.send({ event: "media", streamSid: this.sid, media });
  }

  setMuted(on) {
    this.muted = !!on;
    if (this.stream) for (const t of this.stream.getAudioTracks()) t.enabled = !on;
  }

  digit(k) {
    this.send({ event: "dtmf", streamSid: this.sid, dtmf: { track: "inbound_track", digit: k } });
  }

  /** Hang up (or the line dropped). Closes the old call's feed and audio a bit later (last events, last audio). */
  close(info = {}) {
    if (this.closed) return;
    this.closed = true;
    if (this.resumeMic) {
      document.removeEventListener("visibilitychange", this.resumeMic);
      this.resumeMic();
    }
    if (this.http && !info.remote) this.stopHttp();
    const ws = this.ws;
    if (ws) {
      ws.onopen = ws.onclose = ws.onerror = ws.onmessage = null;
      if (ws.readyState === 1) { ws.send(JSON.stringify({ event: "stop", streamSid: this.sid, stop: {} })); ws.close(); }
      else if (ws.readyState === 0) ws.close();
    }
    const events = this.events;
    if (events) setTimeout(() => events.close(), 3000);
    if (this.stream) this.stream.getTracks().forEach((t) => t.stop());
    if (this.cap) this.cap.stop();
    if (this.player && !info.remote) this.player.clear();
    this._emit("onClose", { opened: this.opened, ...info });
  }
}
