"""plugins/seslendirme.py - turns a script into a voice-over file (WAV) with
Google's speech models, in the same family of voices Jarvis speaks with.

Also from PowerShell:  py -3.12 plugins\\seslendirme.py metin.txt"""
import base64
import io
import os
import re
import sys
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
API = "https://generativelanguage.googleapis.com/v1beta/"
VOICES = ("Charon", "Puck", "Kore", "Fenrir", "Aoede")
STYLE = "sıcak, merak uyandıran bir hikâye anlatıcısı; doğal Türkçe, canlı ama abartısız, akıcı tempo"
LIMIT = 6000
_busy = threading.Lock()

PLUGIN = {
    "name": "make_voiceover",
    "description": ("Records a script as a voice-over sound file (WAV) for the user's videos. Use for 'bunu "
                    "seslendir', 'ses dosyası yap', 'senaryoyu seslendir'. Give the exact words to be spoken in "
                    "`text`, or a .txt file's path in `file`. It makes sound only: it cannot edit or publish a "
                    "video, so never promise that. Works in the background and reports by itself."),
    "parameters": {"type": "OBJECT", "properties": {
        "text": {"type": "STRING", "description": "The words to speak, complete, without headings or stage directions"},
        "file": {"type": "STRING", "description": "Full path of a .txt file holding the script, instead of text"},
        "voice": {"type": "STRING", "description": "Charon (default), Puck, Kore, Fenrir or Aoede"},
        "style": {"type": "STRING", "description": "How it should sound, such as 'gizemli ve sakin'"},
        "name": {"type": "STRING", "description": "Name of the sound file"}}, "required": []},
}


def clean(text: str) -> str:
    """Only what should be heard: no headings, marks, links or [directions]."""
    text = re.sub(r"\[[^\]\n]{0,80}\]|https?://\S+", " ", text)
    text = re.sub(r"(?m)^\s*#.*$|^\s*\d+\s*[-–:]\s*\d+\s*(sn|saniye|s)\b[:.]?", " ", text)
    text = re.sub(r"(?m)^\s*[-*•]\s+", "", text)
    text = re.sub(r"[*_`#>]+", "", text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]{2,}", " ", text)).strip()


def find_audio(node):
    """(bytes, mime) of the first sound anywhere in a reply."""
    if isinstance(node, dict):
        mime = str(node.get("mime_type") or node.get("mimeType") or "")
        if isinstance(node.get("data"), str) and (mime.startswith("audio") or node.get("type") == "audio"):
            return base64.b64decode(node["data"]), mime
        node = list(node.values())
    if isinstance(node, list):
        for v in node:
            hit = find_audio(v)
            if hit:
                return hit
    return None


def as_wav(data: bytes, mime: str) -> bytes:
    if data[:4] == b"RIFF":
        return data
    rate = re.search(r"rate=(\d+)", mime)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate[1]) if rate else 24000)
        w.writeframes(data)
    return out.getvalue()


def attempts(text, voice, style):
    for model in ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"):
        yield "interactions", {
            "model": model,
            "input": [{"type": "user_input", "content": [{
                "type": "text", "text": text,
                "annotations": [{"type": "speech_metadata", "style": style}]}]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": voice}]}}
    yield "models/gemini-3.1-flash-tts-preview:generateContent", {
        "contents": [{"parts": [{"text": f"Şu tarzda oku ({style}):\n{text}"}]}],
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}


def record(text, voice="Charon", style=STYLE, post=None) -> bytes:
    from core import gemini
    key = gemini.api_key()
    if not key:
        raise RuntimeError("Gemini anahtarı girilmemiş")
    if post is None:
        import requests
        post = lambda url, body: requests.post(url, json=body, timeout=240, headers={"x-goog-api-key": key})
    problem = ""
    for path, body in attempts(text, voice, style):
        r = post(API + path, body)
        if r.status_code == 200:
            hit = find_audio(r.json())
            if hit and len(hit[0]) > 2000:
                return as_wav(*hit)
            problem = "yanıtta ses yok"
            continue
        try:
            problem = str(r.json()["error"]["message"])[:160]
        except Exception:
            problem = f"hata {r.status_code}"
        if r.status_code == 429:
            problem = "ücretsiz ses kotası doldu, daha sonra tekrar dene"
    raise RuntimeError(problem.replace(key, "***"))


def save(wav: bytes, name: str) -> tuple:
    folder = Path.home() / "Videos" / "Jarvis Seslendirme"
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name).strip(" .")[:60] or f"seslendirme {time.strftime('%d.%m %H.%M')}"
    p, n = folder / f"{stem}.wav", 2
    while p.exists():
        p, n = folder / f"{stem} ({n}).wav", n + 1
    p.write_bytes(wav)
    with wave.open(io.BytesIO(wav)) as w:
        secs = min(w.getnframes(), (len(wav) - 44) // 2) / w.getframerate()
    return p, secs


def load(parameters) -> str:
    raw = str(parameters.get("text") or "")
    if parameters.get("file"):
        from actions import file_controller as fc
        p = fc._to_look_at(fc._resolve_path(str(parameters["file"])))
        if not fc._is_readable_path(p) or p.suffix.lower() != ".txt" or not p.is_file():
            raise ValueError("The script must be an existing .txt file.")
        data = p.read_bytes()
        try:
            raw = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raw = data.decode("cp1254", "replace")
    text = clean(raw)
    if len(text) < 3:
        raise ValueError("There is no text to record. Ask for the script.")
    if len(text) > LIMIT:
        raise ValueError(f"The script is too long ({len(text)} characters); at most {LIMIT} at a time.")
    return text


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        text = load(parameters)
    except Exception as e:
        return str(e)
    voice = str(parameters.get("voice") or "Charon").strip().capitalize()
    voice = voice if voice in VOICES else "Charon"
    if not _busy.acquire(blocking=False):
        return "The previous recording is still being made."

    def work():
        ok = True
        try:
            p, secs = save(record(text, voice, str(parameters.get("style") or STYLE)), str(parameters.get("name") or ""))
            note = f"Ses dosyası hazır: {p} ({secs:.0f} saniye, ses: {voice})"
            if sys.platform == "win32":
                os.startfile(str(p.parent))
        except Exception as e:
            ok, note = False, f"Seslendirme yapılamadı: {e}"
        finally:
            _busy.release()
        try:
            player.show_content("SESLENDİRME", note + "\n\n" + text)
        except Exception:
            pass
        say = getattr(player, "request_say", None)
        if say:
            say("[TOOL_RESULT] The voice-over " + ("is ready" if ok else "did NOT succeed")
                + ". Tell the user in one short Turkish sentence. Do not call any tools.\n" + note)
    threading.Thread(target=work, daemon=True, name="seslendirme").start()
    return "The recording has started; it reports by itself. Say so in a few words."


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Kullanım: py -3.12 plugins\\seslendirme.py metin.txt [Charon|Puck|Kore|Fenrir|Aoede]")
    try:
        v = sys.argv[2].capitalize() if len(sys.argv) > 2 else "Charon"
        out, seconds = save(record(load({"file": str(Path(sys.argv[1]).resolve())}), v if v in VOICES else "Charon"),
                            Path(sys.argv[1]).stem)
        print(f"TAMAM - {out} ({seconds:.0f} saniye)")
    except Exception as e:
        sys.exit(f"Olmadi: {e}")
