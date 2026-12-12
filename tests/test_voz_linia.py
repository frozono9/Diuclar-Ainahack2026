"""The browser line's microphone resampler (gencat/voz/web/linia.js), run in Node: what is above the telephone band
must not fold back into it, and speech-band tones must come through at their level and at 8 kHz."""
import json
import pathlib
import shutil
import subprocess
import unittest

LINIA = pathlib.Path(__file__).resolve().parents[1] / "gencat" / "voz" / "web" / "linia.js"

SCRIPT = r"""
const { Downsampler } = await import(process.argv.at(-1));
const rms = (y) => Math.sqrt(y.reduce((a, v) => a + v * v, 0) / y.length);
function run(rateIn, hz, block = 128) {
  const d = new Downsampler(rateIn), out = [];
  const total = rateIn * 2;                                   // 2 s
  for (let start = 0; start < total; start += block) {
    const x = new Float32Array(Math.min(block, total - start));
    for (let i = 0; i < x.length; i++) x[i] = 0.5 * Math.sin(2 * Math.PI * hz * (start + i) / rateIn);
    out.push(...d.push(x));
  }
  return { n: out.length, rms: rms(out.slice(4000)) };       // skip the filter's start
}
const result = {};
for (const rate of [48000, 44100, 16000])
  for (const hz of [1000, 3000, 5000, 6500]) result[`${rate}:${hz}`] = run(rate, hz);
result.dc = (() => { const d = new Downsampler(48000); let y = []; for (let i = 0; i < 400; i++) y = d.push(new Float32Array(128).fill(0.5)); return Math.abs(y[y.length - 1]); })();
console.log(JSON.stringify(result));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class DownsamplerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run(["node", "--input-type=module", "-e", SCRIPT, LINIA.as_uri()],
                             capture_output=True, text=True, timeout=60, check=True)
        cls.result = json.loads(out.stdout)

    def test_two_seconds_in_give_two_seconds_at_8_khz(self):
        for rate in (48000, 44100, 16000):
            self.assertAlmostEqual(self.result[f"{rate}:1000"]["n"], 16000, delta=60)

    def test_speech_band_keeps_its_level(self):
        tone = 0.5 / 2 ** 0.5
        for rate in (48000, 44100, 16000):
            for hz in (1000, 3000):
                self.assertAlmostEqual(self.result[f"{rate}:{hz}"]["rms"], tone, delta=0.03, msg=f"{rate} {hz}")

    def test_above_the_band_does_not_fold_back(self):
        for rate in (48000, 44100, 16000):
            for hz in (5000, 6500):  # at 48 kHz a box average leaves these at about -6 and -13 dB, aliased to 3 and 1.5 kHz
                self.assertLess(self.result[f"{rate}:{hz}"]["rms"], 0.5 / 2 ** 0.5 / 300, msg=f"{rate} {hz}")  # < -50 dB

    def test_dc_is_removed(self):
        self.assertLess(self.result["dc"], 0.01)


if __name__ == "__main__":
    unittest.main()
