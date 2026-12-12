// The demo's two screens driven end to end: the iPhone PWA (/telefon) places a call with a fake microphone that plays
// a Catalan wav, types on the in-call keypad, and hangs up; the operator console (/consola, 1920×1080) follows it,
// plays the room audio and takes the call over. Screenshots of every screen go to <out>.
//
//   node eval/voz/pantalles.cjs <base url> <citizen.wav> <out dir>
// Run by eval/voz/e2e_pantalles.py, which starts the servers. Needs Node Playwright (NODE_PATH to its node_modules).
"use strict";
const { chromium, devices } = require("playwright");
const fs = require("fs");
const path = require("path");

const [base, wav, out] = process.argv.slice(2);
fs.mkdirSync(out, { recursive: true });
const report = { shots: [], checks: {} };
const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a);

// counts what reaches each page over its websockets: media frames to the phone, room audio legs to the console
const COUNT_WS = `(() => {
  window.__ws = { media: 0, mediaAt: [], legs: [0, 0, 0], sent: 0 };
  const W = window.WebSocket;
  window.WebSocket = class extends W {
    constructor(...a) {
      super(...a);
      this.addEventListener("message", (e) => {
        if (typeof e.data === "string") { if (e.data.includes('"media"')) { window.__ws.media++; window.__ws.mediaAt.push(Date.now()); } }
        else { const b = new Uint8Array(e.data); window.__ws.legs[b[0]]++; }
      });
    }
    send(d) {
      if (typeof d !== "string") window.__ws.sent++;
      else if (d.includes('"media"')) (window.__ws.up = window.__ws.up || []).push(JSON.parse(d).media.payload);
      return super.send(d);
    }
  };
})();`;

async function shot(page, name) {
  const file = path.join(out, `${name}.png`);
  await page.screenshot({ path: file });
  report.shots.push(file);
  log("shot", name);
}
async function tap(page, selector) {
  const box = await page.locator(selector).boundingBox();
  await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
}
async function key(page, k, inCall) {
  await tap(page, `${inCall ? "#inkeys" : "#keys"} [aria-label="${k}"]`);
  await page.waitForTimeout(180);
}

(async () => {
  const phoneBrowser = await chromium.launch({ args: [
    "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", `--use-file-for-fake-audio-capture=${wav}%noloop`,
    "--autoplay-policy=no-user-gesture-required"] });
  const roomBrowser = await chromium.launch({ args: [  // the operator's microphone is Chrome's fake beep
    "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"] });
  const iphone = { ...devices["iPhone 13"], viewport: { width: 390, height: 844 }, screen: { width: 390, height: 844 }, deviceScaleFactor: 3 };
  const phoneCtx = await phoneBrowser.newContext({ ...iphone, permissions: ["microphone"] });
  const roomCtx = await roomBrowser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1, permissions: ["microphone"] });
  await phoneCtx.addInitScript(COUNT_WS);
  await roomCtx.addInitScript(COUNT_WS);
  const phone = await phoneCtx.newPage();
  const room = await roomCtx.newPage();
  for (const [p, n] of [[phone, "telefon"], [room, "consola"]]) {
    p.on("pageerror", (e) => log(n, "pageerror", e.message));
    p.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") log(n, m.type(), m.text()); });
  }
  try {
    // ---------------------------------------------------------------- console waiting, audio on
    await room.goto(`${base}/consola?trucada=ultima`);  // the call page, following the foreground call
    await room.click("#audio");
    await room.waitForTimeout(800);
    await shot(room, "consola-0-espera");

    // ---------------------------------------------------------------- dialer
    await phone.goto(`${base}/telefon`);
    await phone.waitForTimeout(600);
    await shot(phone, "telefon-01-teclat");
    for (const k of ["0", "1", "2"]) await key(phone, k);
    await shot(phone, "telefon-02-teclat-012");
    await tap(phone, "#dial");
    await phone.waitForTimeout(450);
    await shot(phone, "telefon-03-trucant");
    await phone.waitForFunction(() => window.__digui.state === "live", null, { timeout: 20000 });
    await phone.waitForTimeout(2300);
    await shot(phone, "telefon-04-en-trucada");

    // ---------------------------------------------------------------- the citizen speaks (wav), the agent offers the keypad
    await room.waitForFunction(() => document.querySelector("#talk").textContent.includes("coixinet"), null, { timeout: 150000 });
    await room.waitForTimeout(1500);
    await shot(room, "consola-1-tramit");
    await tap(phone, "#b-mute");
    await phone.waitForTimeout(400);
    report.checks.mute = await phone.evaluate(() => window.__digui.muted);
    await shot(phone, "telefon-05-silencia");
    await tap(phone, "#b-mute");
    await tap(phone, "#b-keypad");
    await phone.waitForTimeout(500);
    await shot(phone, "telefon-06-teclat-obert");
    for (const k of "*91234567#") await key(phone, k, true);  // a NIE that cannot be: the console flags it
    await room.waitForFunction(() => document.querySelector("#alerts").textContent.includes("DNI no vàlid"), null, { timeout: 30000 });
    for (const k of "12345678") await key(phone, k, true);
    await shot(phone, "telefon-07-teclat-digits");
    await key(phone, "#", true);
    await room.waitForFunction(() => document.querySelector("#talk").textContent.includes("Gràcies"), null, { timeout: 240000 });
    await room.waitForTimeout(2500);
    await shot(room, "consola-2-dni-teclat");
    await tap(phone, "#hide");
    await phone.waitForTimeout(400);

    // ---------------------------------------------------------------- the operator takes the call
    await room.click("#takeover");
    await room.waitForFunction(() => document.querySelector("#state-text").textContent.includes("operador"), null, { timeout: 60000 });
    const liveAt = Date.now();
    await room.waitForTimeout(4000);
    await shot(room, "consola-3-operador");
    report.checks.phoneMediaAfterOperator = await phone.evaluate((t) => window.__ws.mediaAt.filter((x) => x > t).length, liveAt);
    report.checks.consoleMicFramesSent = await room.evaluate(() => window.__ws.sent);
    report.checks.roomLegs = await room.evaluate(() => ({ clear: window.__ws.legs[0], citizen: window.__ws.legs[1], agent: window.__ws.legs[2] }));
    await shot(phone, "telefon-08-en-trucada-operador");

    // ---------------------------------------------------------------- hang up
    await tap(phone, "#b-end");
    await phone.waitForTimeout(350);
    await shot(phone, "telefon-09-finalitzada");
    await phone.waitForTimeout(2200);
    await shot(phone, "telefon-10-tornada");
    await room.waitForTimeout(2500);
    await shot(room, "consola-4-final");

    // ---------------------------------------------------------------- a dropped line
    const drop = await phoneCtx.newPage();
    await drop.routeWebSocket(/\/ws$/, (ws) => { setTimeout(() => ws.close({ code: 1011, reason: "drop" }), 1500); });
    await drop.goto(`${base}/telefon`);
    for (const k of ["0", "1", "2"]) await key(drop, k);
    await tap(drop, "#dial");
    await drop.waitForFunction(() => ["Trucada fallida", "Llamada fallida"].includes(document.querySelector("#status").textContent), null, { timeout: 15000 });
    await shot(drop, "telefon-11-fallida");

    // ---------------------------------------------------------------- the console inside the deck's iframe
    const deck = await roomCtx.newPage();
    await deck.setContent(`<body style="margin:0;background:#222"><iframe src="${base}/consola?trucada=ultima" style="border:0;width:1920px;height:1080px"
                           allow="autoplay; microphone"></iframe></body>`);
    await deck.waitForTimeout(2000);
    report.checks.iframeRendered = await deck.frames().some((f) => f.url().endsWith("/consola?trucada=ultima"));
    const frame = deck.frames().find((f) => f.url().endsWith("/consola?trucada=ultima"));
    report.checks.iframeTalkText = frame ? (await frame.locator("#talk").textContent()).length : 0;
    await shot(deck, "consola-5-iframe");
  } catch (e) {
    log("FAILED", e.message);
    await shot(phone, "error-telefon").catch(() => {});
    await shot(room, "error-consola").catch(() => {});
    report.error = e.message;
  }
  // what the phone sent up the line (μ-law 8 kHz), to listen to or transcribe when a turn goes missing
  const up = await phone.evaluate(() => (window.__ws.up || []).join("|")).catch(() => "");
  if (up) fs.writeFileSync(path.join(out, "linia-telefon.ulaw"), Buffer.concat(up.split("|").map((b) => Buffer.from(b, "base64"))));
  fs.writeFileSync(path.join(out, "report.json"), JSON.stringify(report, null, 1));
  console.log(JSON.stringify(report.checks));
  await phoneBrowser.close();
  await roomBrowser.close();
  process.exit(report.error ? 1 : 0);
})();
