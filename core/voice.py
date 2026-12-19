"""Voice input (Groq Whisper STT) and browser speechSynthesis output helpers."""

from __future__ import annotations

import json
import re
from typing import Any

import streamlit.components.v1 as components

from core.config import get_groq_api_key

GROQ_STT_PRIMARY_MODEL = "whisper-large-v3-turbo"
GROQ_STT_FALLBACK_MODEL = "whisper-large-v3"

_MD_RE = re.compile(r"[`*_>#\[\]]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _create_groq_client() -> Any | None:
    api_key = get_groq_api_key()
    if not api_key:
        return None
    from groq import Groq

    return Groq(api_key=api_key)


def transcribe_audio(
    audio_bytes: bytes,
    filename: str = "voice_query.wav",
    client: Any | None = None,
) -> dict[str, Any]:
    """Transcribe audio bytes via Groq Whisper (`whisper-large-v3-turbo` with fallback)."""
    if not audio_bytes:
        return {"ok": False, "text": "", "error": "No audio captured."}

    if client is None:
        try:
            client = _create_groq_client()
        except Exception as exc:
            return {
                "ok": False,
                "text": "",
                "error": f"Voice transcription unavailable ({type(exc).__name__}). Use text input instead.",
            }

    if client is None:
        return {
            "ok": False,
            "text": "",
            "error": "Groq API key not configured for voice transcription. Use text input instead.",
        }

    last_err = ""
    for model_name in (GROQ_STT_PRIMARY_MODEL, GROQ_STT_FALLBACK_MODEL):
        try:
            resp = client.audio.transcriptions.create(
                model=model_name,
                file=(filename, audio_bytes),
                response_format="json",
                language="en",
                temperature=0.0,
            )
            text = (getattr(resp, "text", None) or "").strip()
            if text:
                return {"ok": True, "text": text, "model": model_name, "error": ""}
            last_err = "Empty transcript returned."
        except Exception as exc:
            last_err = f"{type(exc).__name__}: transcription failed"
            continue

    return {
        "ok": False,
        "text": "",
        "error": f"Speech-to-text failed ({last_err}). Text chat remains available.",
    }


def limit_to_two_sentences(text: str) -> str:
    """Clean markdown and cap spoken output to at most two short sentences."""
    cleaned = _MD_RE.sub("", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return "No summary available."
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(cleaned) if p.strip()]
    short = " ".join(parts[:2])
    if len(short) > 240:
        short = short[:237].rsplit(" ", 1)[0] + "."
    return short


def render_speak_button(text: str, label: str = "Speak", key: str = "speak_btn") -> None:
    """Render a click-triggered Web Speech API (`speechSynthesis`) button via `components.v1.html`."""
    spoken = limit_to_two_sentences(text)
    spoken_json = json.dumps(spoken)
    label_json = json.dumps(label)
    btn_id = re.sub(r"[^a-zA-Z0-9_-]", "_", key)

    html_snippet = f"""
<!DOCTYPE html>
<html>
<head>
<style>
  html, body {{
    margin: 0;
    padding: 0;
    background: transparent;
    font-family: 'Inter', system-ui, -apple-system, sans-serif;
    overflow: hidden;
  }}
  .wrap {{
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  button {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 6px 12px;
    border-radius: 8px;
    border: 1px solid rgba(34, 211, 238, 0.35);
    background: #162038;
    color: #e2e8f0;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: transform 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease;
  }}
  button:hover {{
    transform: translateY(-1px);
    border-color: rgba(34, 211, 238, 0.7);
    box-shadow: 0 4px 14px rgba(34, 211, 238, 0.18);
  }}
  .status {{
    font-size: 12px;
    color: #94a3b8;
  }}
</style>
</head>
<body>
  <div class="wrap">
    <button id="{btn_id}" type="button" onclick="speakNow()"></button>
    <span id="{btn_id}_status" class="status"></span>
  </div>
  <script>
    const btn = document.getElementById("{btn_id}");
    const statusEl = document.getElementById("{btn_id}_status");
    const textToSpeak = {spoken_json};
    const baseLabel = {label_json};
    btn.textContent = "🔊 " + baseLabel;

    function speakNow() {{
      try {{
        if (!("speechSynthesis" in window) || typeof SpeechSynthesisUtterance === "undefined") {{
          statusEl.textContent = "Speech output unsupported in this browser.";
          return;
        }}
        window.speechSynthesis.cancel();
        const utt = new SpeechSynthesisUtterance(textToSpeak);
        utt.rate = 1.03;
        utt.pitch = 1.0;
        utt.onstart = () => {{ statusEl.textContent = "Speaking..."; }};
        utt.onend = () => {{ statusEl.textContent = ""; }};
        utt.onerror = () => {{ statusEl.textContent = "Speech output failed; text shown above."; }};
        window.speechSynthesis.speak(utt);
      }} catch (err) {{
        statusEl.textContent = "Speech output unavailable.";
      }}
    }}
  </script>
</body>
</html>
"""
    components.html(html_snippet, height=38)
