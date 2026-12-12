"""Exercise the 012 or municipal phone and operator UIs on a running private Digui instance."""
import argparse
import audioop
import base64
import io
import json
import re
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from playwright.sync_api import sync_playwright

from eval.aina.demo_scenes import FIXTURES
from eval.aina.demo_smoke import caller_audio

# Feed the real AudioWorklet. Keep low-level ambient noise going between utterances.
MICROPHONE = """
navigator.mediaDevices.getUserMedia = async () => {
    const ctx = new AudioContext();
    await ctx.resume();
    const mic = ctx.createMediaStreamDestination();
    mic.channelCount = 1;
    const room = ctx.createBufferSource();
    room.buffer = ctx.createBuffer(1, ctx.sampleRate * 3, ctx.sampleRate);
    const noise = room.buffer.getChannelData(0);
    let seed = 123;
    for (let i = 0; i < noise.length; i++) {
        seed = seed * 16807 % 2147483647;
        noise[i] = (seed / 2147483647 - 0.5) * 0.012;
    }
    room.loop = true;
    room.connect(mic);
    room.start();
    window.speak = async wav => {
        const source = ctx.createBufferSource();
        const bytes = Uint8Array.from(atob(wav), c => c.charCodeAt(0));
        source.buffer = await ctx.decodeAudioData(bytes.buffer);
        source.connect(mic);
        source.start();
        return performance.now() + source.buffer.duration * 1000;
    };
    window.micTrack = mic.stream.getAudioTracks()[0];
    return mic.stream;
};
window.eventsHeard = [];
window.heardAt = [];
window.framesIn = 0;
function observe(callSid) {
    window.sid = callSid;
    const feed = new EventSource('/prova/events/' + sid);
    feed.onmessage = e => {
        heardAt.push(performance.now());
        eventsHeard.push(JSON.parse(e.data));
    };
    return feed;
}
const send = WebSocket.prototype.send;
WebSocket.prototype.send = function(data) {
    const message = JSON.parse(data);
    if (message.event === 'start') {
        const feed = observe(message.start.callSid);
        this.addEventListener('message', e => {
            if (JSON.parse(e.data).event === 'media') framesIn++;
        });
        this.addEventListener('close', () => feed.close());
    }
    return send.call(this, data);
};
"""

# Reproduce Safari's stalled upgrade without changing the operator's connection.
BLOCK_UPGRADE = """
window.WebSocket = class { readyState = 0; close() {} };
const request = window.fetch;
let feed;
window.fetch = async (url, opts) => {
    if (!String(url).endsWith('/telefon/audio')) return request(url, opts);
    const batch = JSON.parse(opts.body);
    if (!batch.token) feed = observe(batch.callSid);
    const response = await request(url, opts);
    const reply = await response.clone().json();
    framesIn += reply.frames.filter(f => f.event === 'media').length;
    if (reply.closed) feed.close();
    return response;
};
"""

# A second call may have taken the foreground. Only accept the row for our own WebSocket.
MATCH_CALL = """() => new Promise(resolve => {
    const feed = new EventSource('/consola/events');
    let id;
    const timeout = setTimeout(() => { feed.close(); resolve(null); }, 4000);
    feed.onmessage = e => {
        const event = JSON.parse(e.data);
        if (event.console_id) id = event.console_id;
        if (event.tipus === 'trucada') {
            feed.close();
            clearTimeout(timeout);
            resolve(event.call_id === sid ? id : null);
        }
    };
})"""


def microphone_clip(folder, case, snr_db):
    ulaw = caller_audio(folder, case, snr_db=snr_db)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setparams((1, 2, 8000, 0, 'NONE', ''))
        wav.writeframes(audioop.ulaw2lin(ulaw, 2))
    return base64.b64encode(buf.getvalue()).decode()


def family_clips(tts_url, snr_db):
    """Interrupt the menu and the offer. Never say yes or supply a phone number."""
    turns = [
        ("Necessito demanar el títol de família nombrosa.", "Opció 1", 3600),
        ("Necessito demanar-lo per primera vegada.", "internet o presencialment", 5000),
        ("Em pots enviar el link?", "número de prova", 3500),
        ("On es gestiona tot això?", "internet o presencialment", 2500),
    ]
    clips = []
    with TemporaryDirectory() as tmp, httpx.Client(timeout=25) as client:
        for n, (phrase, _, _) in enumerate(turns):
            response = client.post(tts_url.rstrip('/') + '/synthesize', json={'text': phrase, 'language': 'ca'})
            response.raise_for_status()
            pcm, _ = audioop.ratecv(response.content, 2, 1, 24000, 8000, None)
            with wave.open(str(Path(tmp) / f'caller-family{n}.wav'), 'wb') as wav:
                wav.setparams((1, 2, 8000, 0, 'NONE', ''))
                wav.writeframes(pcm)
            clips.append(microphone_clip(Path(tmp), f'family{n}', snr_db))
    return turns, clips


def exercise(browser, url, clips, snr_db, procedure=False, block_upgrade=False, family_tts=None):
    phone = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
    operator = browser.new_page(permissions=['microphone'])
    errors = []
    for page in (phone, operator):
        page.on('pageerror', lambda error: errors.append(str(error)))
    phone.add_init_script(MICROPHONE + (BLOCK_UPGRADE if block_upgrade else ""))
    if family_tts:
        turns, audio = family_clips(family_tts, snr_db)
    operator.goto(url + '/trucades?nom=Marta')
    phone.goto(url + '/telefon?idioma=ca')
    if procedure and phone.locator('html').get_attribute('data-repte') != '012':
        raise RuntimeError('This scene needs a DIGUI_REPTE=012 instance')
    if not procedure and 2024 not in phone.request.get(url + '/health/arc').json()['years']:
        raise RuntimeError('The municipal index for 2024 is not ready')
    if procedure:
        phone.keyboard.type('012')
        assert phone.locator('#number').input_value() == '012'
        phone.keyboard.press('Enter')
    else:
        for digit in '012':
            phone.tap('#keys .k' + digit)
        assert phone.locator('#number').input_value() == '012'
        phone.tap('#dial')
    phone.wait_for_function('__digui.state === "live" && framesIn > 2', timeout=17000)
    console_id = phone.evaluate(MATCH_CALL)
    if not re.fullmatch('[a-f0-9]{32}', console_id or ''):
        raise RuntimeError('Could not match this phone to the foreground call')
    if block_upgrade:
        # Simulate iOS replacing the audio input after the line has opened.
        phone.evaluate('''() => {
            window.oldMic = micTrack;
            oldMic.dispatchEvent(new Event('ended'));
            oldMic.stop();
        }''')
        phone.wait_for_function('micTrack !== oldMic && micTrack.readyState === "live"', timeout=4000)
    phone.wait_for_timeout(5400)  # let the greeting play

    if family_tts:
        latencies = []
        for n, ((_, expected, pause), clip) in enumerate(zip(turns, audio), 1):
            end = phone.evaluate('wav => speak(wav)', clip)
            phone.wait_for_function('n => eventsHeard.some(e => e.audio_start?.turn === n && e.audio_start.answer)',
                                    arg=n, timeout=16000)
            line, at = phone.evaluate('''n => {
                const i = eventsHeard.findIndex(e => e.audio_start?.turn === n && e.audio_start.answer);
                return [eventsHeard[i].audio_start.text, heardAt[i]];
            }''', n)
            assert expected in line, (n, line)
            latencies.append(round(at - end))
            phone.wait_for_timeout(pause)
        events = phone.evaluate('eventsHeard.filter(e => e.ciutada || e.audio_start || e.interrupcio)')
        phone.tap('#b-end')
        phone.wait_for_function('__digui.state === "idle"')
        assert any(e.get('interrupcio', {}).get('parlava') for e in events)
        assert not errors, errors
        return {'caller_snr_db': snr_db, 'end_to_audio_start_event_ms': latencies, 'events': events}

    def say(folder, case, answer):
        phone.evaluate('wav => speak(wav)', microphone_clip(folder, case, snr_db))
        phone.wait_for_function('t => eventsHeard.some(e => e.audio_start?.text.includes(t))',
                                arg=answer, timeout=24000)

    if procedure:
        say(FIXTURES, 'tsi', 'Sol·licitar una reedició')
        phone.wait_for_timeout(11000)  # let Digui finish the two options
        say(FIXTURES, 'segona', "centre d'atenció primària")
        phone.wait_for_timeout(6000)
        # Interrupt for the offer, then request an operator. Never consent on a live bridge.
        say(FIXTURES, 'passos', 'número de prova')
        phone.wait_for_timeout(6500)
    else:
        say(clips, 'lookup', 'Barcelona, el 2024, un 42,14')
        say(clips, 'long-followup', 'Badalona, el 2024, un 33,2')
        phone.wait_for_function('eventsHeard.some(e => e.audio_start?.turn === 2 && e.audio_start.text.startsWith("La font"))')
        phone.wait_for_timeout(3800)
    say(FIXTURES, 'handoff-direct', 'He demanat')
    if not phone.evaluate('eventsHeard.some(e => e.interrupcio?.parlava)'):
        raise AssertionError('The caller did not interrupt a spoken answer')
    operator.locator(f'#queue .row.atencio[data-id="{console_id}"]').click(timeout=5000)
    detail = operator.frame_locator('#frame')
    detail.get_by_text('Cal atenció', exact=True).first.wait_for(timeout=6000)
    panel, topic = ('#file', 'targeta sanitària') if procedure else ('#dades', 'Badalona')
    detail.locator(panel).get_by_text(topic, exact=False).first.wait_for(timeout=6000)
    detail.locator('#accept-request').click()
    detail.get_by_text("En línia amb l'operador", exact=True).first.wait_for(timeout=20000)
    phone.wait_for_function('eventsHeard.some(e => e.operador === "en_linia")')
    before = phone.evaluate('framesIn')
    phone.wait_for_function('n => framesIn > n + 90', arg=before, timeout=6000)
    frames = phone.evaluate('framesIn') - before
    phone.tap('#b-end')
    phone.wait_for_function('__digui.state === "idle"')
    if errors:
        raise AssertionError(errors)
    return {'caller_snr_db': snr_db, 'operator_frames': frames, 'blocked_upgrade': block_upgrade,
            'events': phone.evaluate('eventsHeard.filter(e => e.ciutada || e.audio_start || e.interrupcio)')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, help='Private HTTPS origin or localhost')
    parser.add_argument('--scene', choices=['municipal', 'tsi', 'familia'], default='municipal')
    parser.add_argument('--caller-tts', help='Vermut 24 kHz origin for the synthetic family caller')
    parser.add_argument('--clips', type=Path)
    parser.add_argument('--block-upgrade', action='store_true', help='Stall the phone WebSocket to exercise HTTPS')
    parser.add_argument('--snr-db', type=int, choices=range(-10, 41), metavar='DB', default=10)
    args = parser.parse_args()
    procedure = args.scene != 'municipal'
    if args.scene == 'familia' and not args.caller_tts:
        parser.error('--caller-tts is required for the familia scene')
    if not procedure and args.clips is None:
        parser.error('--clips is required for the municipal scene')
    operator_clip = 'caller-operator-tsi.wav' if procedure else 'caller-operator.wav'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=[
            '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream',
            f'--use-file-for-fake-audio-capture={FIXTURES / operator_clip}',
            '--autoplay-policy=no-user-gesture-required',
        ])
        try:
            report = exercise(browser, args.url.rstrip('/'), args.clips, args.snr_db, procedure, args.block_upgrade,
                              args.caller_tts if args.scene == 'familia' else None)
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            browser.close()


if __name__ == '__main__':
    main()
