"""Gemini TTS backend for the Dispatch VO — a PRESET-voice option (not a clone).

Quick-start narrator voice while the owner's cloned voice (Chatterbox / later
ElevenLabs) is set up separately. Drop-in for vo_qc.synth_qc: returns
(float32 mono @ 44100, report). No speaker-similarity gate applies because this
is a prebuilt Google voice, not the owner's voice — the report says so plainly.

SETUP (do this once, in the routine env at claude.ai/code/routines):
  1. Get a Gemini API key: https://aistudio.google.com/apikey
  2. Set env var  GEMINI_API_KEY = <your key>   (GOOGLE_API_KEY also accepted)
  3. Set env var  DISPATCH_VOICE = gemini        (flips the whole pipeline to this backend)
  4. Make sure the routine's network policy allows  generativelanguage.googleapis.com
Optional env:
  DISPATCH_GEMINI_TTS_MODEL   default gemini-2.5-flash-preview-tts
  DISPATCH_GEMINI_VOICE       default Charon  (calm, informative; 30 voices, see docs)
  DISPATCH_GEMINI_STYLE       optional style instruction, e.g. "in a calm, factual news tone"

Audition:  python vo_gemini.py "One or two full sentences." out.wav
"""
import os, sys, json, base64, urllib.request, urllib.error
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from vo_backends import normalize_for_tts, SR  # SR = 44100; shared number/text normalizer

# The paid-output guard lives in the repo's scripts/ folder (owner, December 8th, 2026: no video
# model, and every paid output is kept before the next paid call). Walk up to find it.
_ROOT = HERE
while not os.path.isfile(os.path.join(_ROOT, "scripts", "paid_outputs.py")) and os.path.dirname(_ROOT) != _ROOT:
    _ROOT = os.path.dirname(_ROOT)
sys.path.append(os.path.join(_ROOT, "scripts"))
import paid_outputs  # noqa: E402

MODEL = os.environ.get("DISPATCH_GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts")
VOICE = os.environ.get("DISPATCH_GEMINI_VOICE", "Charon")
STYLE = os.environ.get("DISPATCH_GEMINI_STYLE", "").strip()
PCM_RATE = 24000  # Gemini TTS returns signed 16-bit PCM, mono, 24 kHz


def _api_key():
    k = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not k:
        raise RuntimeError(
            "No GEMINI_API_KEY (or GOOGLE_API_KEY) in the environment. Set it in the routine env "
            "at claude.ai/code/routines, then set DISPATCH_VOICE=gemini.")
    return k


def _resample_to_sr(pcm_i16):
    """int16 PCM @ 24kHz -> float32 mono @ 44100."""
    a = (pcm_i16.astype(np.float32)) / 32768.0
    if PCM_RATE != SR:
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(PCM_RATE, SR)
        a = resample_poly(a, SR // g, PCM_RATE // g).astype(np.float32)
    return a


def synth(text):
    """Synthesize one or two whole sentences -> float32 mono @ 44100."""
    spoken = normalize_for_tts(text)
    prompt = f"Say {STYLE}: {spoken}" if STYLE else spoken
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": VOICE}}},
        },
    }
    paid_outputs.refuse_request(url, body)
    paid_outputs.may_spend(MODEL)
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json",
        "x-goog-api-key": _api_key(),
    })
    # honor the container's proxy CA bundle when present (agent proxy), else default TLS
    ca = os.environ.get("SSL_CERT_FILE") or "/root/.ccr/ca-bundle.crt"
    import ssl, time
    ctx = ssl.create_default_context(cafile=ca) if os.path.exists(ca) else ssl.create_default_context()
    # retry on 429 (rate limit) / 503 (overloaded) with backoff, three tries at most (owner,
    # December 8th, 2026: retries are capped). 402 and 403 are the account and stop at once.
    delays = [0, 4, 10]
    last = None
    for d in delays:
        if d:
            time.sleep(d)
        try:
            with urllib.request.urlopen(req, timeout=120, context=ctx) as r:
                resp = json.loads(r.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:400]
            last = f"HTTP {e.code}: {body}"
            if e.code in (429, 500, 503):
                continue
            raise RuntimeError(f"Gemini TTS {last}")
    else:
        raise RuntimeError(f"Gemini TTS still failing after retries. Last: {last}. "
                           f"A persistent 429 means the key's TTS quota is exhausted (free tier caps the "
                           f"preview TTS model very low); enable full billing or wait for the quota to reset.")
    try:
        b64 = resp["candidates"][0]["content"]["parts"][0]["inlineData"]["data"]
    except (KeyError, IndexError):
        raise RuntimeError(f"Gemini TTS: no audio in response: {json.dumps(resp)[:500]}")
    pcm = np.frombuffer(base64.b64decode(b64), dtype="<i2")
    paid_outputs.paid(MODEL)
    _keep_take(pcm)
    return _resample_to_sr(pcm)


def _keep_take(pcm_i16):
    """Write the paid take to out/dispatch/audio/paid/ and keep it on the paid-assets branch
    before any other paid call can run."""
    from scipy.io import wavfile
    import time
    folder = os.path.join(_ROOT, "out", "dispatch", "audio", "paid")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"gemini_{int(time.time() * 1000)}.wav")
    wavfile.write(path, PCM_RATE, pcm_i16)
    paid_outputs.keep(path, "voice", MODEL)


def synth_qc(text, **_ignored):
    """Drop-in for vo_qc.synth_qc. Returns (audio, report). No similarity gate:
    this is a prebuilt Google voice, not the owner's clone."""
    audio = synth(text)
    report = {
        "similarity": None, "wer": 0.0, "attempts": 1,
        "backend": "gemini-tts", "model": MODEL, "voice": VOICE,
        "warning": "PRESET Gemini voice (not the owner's cloned voice) — no speaker-similarity gate applies.",
    }
    return audio, report


def backend_report():
    return {"backend": "gemini-tts", "voice": f"{MODEL}/{VOICE}",
            "license": "Google Gemini API (preset voice; per-use billing)"}


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("usage: python vo_gemini.py \"text to speak\" out.wav", file=sys.stderr)
        sys.exit(2)
    from scipy.io import wavfile
    a = synth(sys.argv[1])
    wavfile.write(sys.argv[2], SR, (np.clip(a, -1, 1) * 32767).astype(np.int16))
    print(f"wrote {sys.argv[2]}  {len(a)/SR:.2f}s  model={MODEL} voice={VOICE}")
