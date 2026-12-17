#!/usr/bin/env python3
"""
Imibo voice assistant server (no wake word).

  * Audio is paced against a real-time timeline.
  * A short pause is inserted between spoken sentences so you can interrupt.
  * Whisper segments with no speech, repetitive hallucinations and unexpected languages are rejected.
  * Clips that are just flat noise are rejected before they reach Whisper.
  * Songs come from the local "music" folder, or a YouTube search.
  * Replies are cancelled immediately on "interrupt" / a new "start_listening".
"""
import asyncio
import difflib
import io
import json
import logging
import os
import random
import re
import sqlite3
import subprocess
import sys
import time
import wave
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import av
import edge_tts
import httpx
import noisereduce as nr
import numpy as np
import websockets
import yaml
import yt_dlp
from ddgs import DDGS
from openai import AsyncOpenAI
from websockets.server import WebSocketServerProtocol

# ==================== TUNING ====================
SAMPLE_RATE = 16000
CHUNK_BYTES = 2048                  # 64 ms of 16 kHz 16-bit mono per WebSocket frame
CHUNK_SECONDS = (CHUNK_BYTES / 2) / SAMPLE_RATE
LEAD_SECONDS = 0.35                 # how far ahead of real time we may send (device buffers ~1 s)
PAUSE_BETWEEN_SENTENCES_MS = 450    # listening window for voice interruption

MIN_AUDIO_SEC = 0.3
MIN_AUDIO_RMS = 100                 # overall RMS of the clip as received from the device
MIN_FRAME_P90 = 250                 # 90th percentile of 20 ms frame RMS (speech must reach this)
MIN_DYNAMIC_RATIO = 1.8             # p90 / p20: speech has louder and quieter parts, flat noise does not
USE_DENOISE = True
LLM_MAX_TOKENS = 300                # reasoning models spend tokens thinking; keep headroom
STT_MODELS = ["whisper-large-v3-turbo", "whisper-large-v3"]

# Languages you speak. Whisper often "detects" Portuguese/Japanese in noise: those are rejected.
ALLOWED_LANGUAGES = {
    "english", "en", "tamil", "ta", "hindi", "hi", "kannada", "kn",
    "telugu", "te", "malayalam", "ml", "multi",
}
IGNORE_THANK_YOU = True             # a lone "Thank you." is Whisper's favourite hallucination

MUSIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "music")
AUDIO_EXTENSIONS = (".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus")
MUSIC_VOLUME = 0.75                 # 1.0 = original level. Lower = easier to interrupt by voice
SONG_MATCH_THRESHOLD = 0.6


def load_config(path: str = "config.yaml") -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


CONFIG = load_config()

logging.basicConfig(
    level=getattr(logging, CONFIG["logging"]["level"]),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(CONFIG["logging"]["file"], encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("AIAssistant")

api_key = os.getenv("GROQ_API_KEY") or os.getenv("OPENAI_API_KEY")
if not api_key:
    print("ERROR: GROQ_API_KEY environment variable not set!")
    sys.exit(1)

groq_client = AsyncOpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")


# ==================== TEXT HELPERS ====================
_PUNCT = re.compile(r"[!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~\u0964\u2018\u2019\u201c\u201d]")


def normalize_text(s: str) -> str:
    s = _PUNCT.sub(" ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def compact_ascii(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


HALLUCINATION_EXACT = {
    "you", "bye", "okay", "hmm", "the", "and", "thanksforwatching", "thankyouforwatching",
}
if IGNORE_THANK_YOU:
    HALLUCINATION_EXACT |= {"thankyou", "thanks"}
HALLUCINATION_CONTAINS = ("imgoingtogoahead", "subscribe", "suscr")


def is_hallucination(text: str) -> bool:
    t = text.strip(" .!?,;:-")
    if len(t) < 2:
        return True
    c = compact_ascii(text)
    nonascii = sum(1 for ch in text if ord(ch) > 127)
    if not c and nonascii == 0:
        return True
    if c in HALLUCINATION_EXACT:
        return True
    return any(p in c for p in HALLUCINATION_CONTAINS)


STOP_PHRASES = {
    "stop", "stop it", "stop the song", "stop music", "stop the music", "be quiet", "quiet",
    "silence", "shut up", "enough", "ok stop", "okay stop", "pause",
}


def pick_tts_voice(text: str) -> str:
    for ch in text:
        code = ord(ch)
        if 0x0B80 <= code <= 0x0BFF:
            return "ta-IN-PallaviNeural"
        elif 0x0900 <= code <= 0x097F:
            return "hi-IN-SwaraNeural"
        elif 0x0C80 <= code <= 0x0CFF:
            return "kn-IN-SapnaNeural"
        elif 0x0C00 <= code <= 0x0C7F:
            return "te-IN-ShrutiNeural"
        elif 0x0D00 <= code <= 0x0D7F:
            return "ml-IN-SobhanaNeural"
    return "en-IN-NeerjaNeural"


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?\u0964\u3002])\s+", text.strip())
    return [p for p in parts if p]


# ==================== SONGS (local music folder) ====================
PLAY_WORDS = {
    "play", "\u0baa\u0bcb\u0b9f\u0bc1", "\u0b87\u0baf\u0b95\u0bcd\u0b95\u0bc1",   # Tamil: podu, iyakku
    "\u091a\u0932\u093e\u0913", "\u092c\u091c\u093e\u0913", "\u0932\u0917\u093e\u0913",  # Hindi: chalao, bajao, lagao
    "chalao", "bajao", "podu",
}
SONG_WORDS = {
    "song", "songs", "music", "tune", "track",
    "\u0baa\u0bbe\u0b9f\u0bcd\u0b9f\u0bc1", "\u0baa\u0bbe\u0b9f\u0bb2\u0bcd",           # Tamil: paattu, paadal
    "\u0917\u093e\u0928\u093e", "\u0917\u093e\u0928\u0947", "\u0938\u0902\u0917\u0940\u0924",  # Hindi: gaana, gaane, sangeet
    "\u0cb9\u0cbe\u0ca1\u0cc1", "\u0c2a\u0c3e\u0c1f", "\u0d2a\u0d3e\u0d1f\u0d4d\u0d1f\u0d4d",  # Kannada, Telugu, Malayalam
    "gaana", "paatu",
}
FILLER_WORDS = PLAY_WORDS | SONG_WORDS | {
    "the", "a", "an", "some", "this", "that", "me", "please", "for", "called", "named",
    "can", "you", "could", "i", "want", "to", "hear", "listen", "now", "again", "one",
    "any", "something", "by",
}


def list_songs() -> list[str]:
    if not os.path.isdir(MUSIC_DIR):
        return []
    return [f for f in os.listdir(MUSIC_DIR) if f.lower().endswith(AUDIO_EXTENSIONS)]


def _score(query: str, name: str) -> float:
    if not query:
        return 0.0
    score = difflib.SequenceMatcher(None, query, name).ratio()
    if query in name:
        score = max(score, 0.9)
    q_words, n_words = set(query.split()), set(name.split())
    if q_words:
        score = max(score, (len(q_words & n_words) / len(q_words)) * 0.95)
    return score


def search_youtube_audio(query: str):
    """Searches YouTube for `query` and returns (video_page_url, video_title)."""
    ydl_opts = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,                       # only need the video URL; stream_song does the download
        "cookiefile": os.getenv("YTDLP_COOKIES"),
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch1:{query} audio", download=False)
            entries = info.get("entries") or []
            if not entries:
                return None, None
            video = entries[0]
            return video.get("url"), video.get("title", query)
    except Exception as e:
        logger.error(f"yt-dlp search failed for '{query}': {e}")
        return None, None


def find_song(text: str):
    """Returns (is_song_request, path_or_None, cleaned_query)."""
    words = normalize_text(text).split()
    if not any(w in PLAY_WORDS for w in words):
        return False, None, ""
    has_song_word = any(w in SONG_WORDS for w in words)
    query = " ".join(w for w in words if w not in FILLER_WORDS)
    songs = list_songs()

    if not query:                                   # "play a song" / "play some music"
        if has_song_word:
            pick = os.path.join(MUSIC_DIR, random.choice(songs)) if songs else None
            return True, pick, ""
        return False, None, ""

    best, best_score = None, 0.0
    for f in songs:
        s = _score(query, normalize_text(os.path.splitext(f)[0]))
        if s > best_score:
            best, best_score = f, s
    if best and best_score >= SONG_MATCH_THRESHOLD:
        return True, os.path.join(MUSIC_DIR, best), query
    return has_song_word, None, query


# ==================== PACING ====================
class Pacer:
    """Keeps the amount of audio buffered on the device at about LEAD_SECONDS (real-time streaming)."""

    def __init__(self):
        self.start = time.monotonic()
        self.sent = 0.0

    async def pace(self, seconds: float):
        now = time.monotonic()
        ahead = (self.start + self.sent) - now      # seconds of audio still buffered on the device
        if ahead < 0:                               # the device ran dry: restart the timeline
            self.start = now - self.sent
            ahead = 0.0
        self.sent += seconds
        over = (ahead + seconds) - LEAD_SECONDS
        if over > 0:
            await asyncio.sleep(over)


# ==================== AUDIO BUFFER ====================
@dataclass
class AudioBuffer:
    sample_rate: int = 16000
    channels: int = 1
    dtype: np.dtype = np.int16
    _buffer: deque = None
    _max_chunks: int = 2000

    def __post_init__(self):
        self._buffer = deque(maxlen=self._max_chunks)

    def add_chunk(self, chunk: bytes):
        if len(chunk) % 2:
            chunk = chunk[:-1]
        if chunk:
            self._buffer.append(np.frombuffer(chunk, dtype=self.dtype))

    def get_audio(self) -> np.ndarray:
        if not self._buffer:
            return np.array([], dtype=self.dtype)
        return np.concatenate(list(self._buffer))

    def clear(self):
        self._buffer.clear()


# ==================== AUDIO CHECKS / CLEANUP ====================
def speech_check(a: np.ndarray):
    """Is there something louder than flat background noise? Returns (ok, p20, p90)."""
    x = a.astype(np.float32)
    n = (len(x) // 320) * 320                       # 20 ms frames
    if n < 320 * 5:
        return False, 0.0, 0.0
    rms = np.sqrt(np.mean(x[:n].reshape(-1, 320) ** 2, axis=1))
    p20, p90 = np.percentile(rms, [20, 90])
    ok = p90 >= MIN_FRAME_P90 and p90 >= MIN_DYNAMIC_RATIO * max(float(p20), 1.0)
    return bool(ok), float(p20), float(p90)


def clean_audio(a: np.ndarray) -> np.ndarray:
    """Denoise + normalize so quiet speech reaches Whisper at a good level."""
    x = a.astype(np.float32) / 32768.0
    try:
        if USE_DENOISE:
            x = nr.reduce_noise(y=x, sr=SAMPLE_RATE, stationary=True, prop_decrease=0.8, n_fft=512)
    except Exception as e:
        logger.warning(f"Denoise failed, using raw audio: {e}")
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak > 1e-4:
        x = x * (0.7 / peak)
    return (np.clip(x, -1.0, 1.0) * 32767).astype(np.int16)


def _get(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


DEEPGRAM_API_KEY = os.getenv("DEEPGRAM_API_KEY")   # optional fallback when Groq rate-limits


async def speech_to_text(audio_data: np.ndarray):
    """Returns (text, language). Falls back to Deepgram if Groq hits 429."""
    if audio_data.dtype != np.int16:
        audio_data = (audio_data * 32767).astype(np.int16)

    wav_buffer = io.BytesIO()
    with wave.open(wav_buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(SAMPLE_RATE)
        wav_file.writeframes(audio_data.tobytes())
    wav_buffer.name = "audio.wav"

    resp = None
    last_err = None
    for stt_model in STT_MODELS:
        try:
            wav_buffer.seek(0)
            logger.info(f"Sending audio to Whisper ({stt_model})...")
            resp = await groq_client.audio.transcriptions.create(
                model=stt_model,
                file=wav_buffer,
                response_format="verbose_json",
                temperature=0.0,
            )
            break
        except Exception as e:
            if "429" in str(e):
                last_err = e
                logger.warning(f"{stt_model} hit rate limit (429): {e}")
                continue
            raise

    if resp is None:
        if DEEPGRAM_API_KEY:
            logger.info("Groq STT rate-limited; falling back to Deepgram...")
            wav_buffer.seek(0)
            dg_url = "".join(["https://", "api.", "deepgram", ".com/v1/listen"])
            async with httpx.AsyncClient(timeout=10.0) as client:
                r = await client.post(
                    dg_url,
                    params={
                        "model": "nova-3",
                        "language": "multi",
                        "smart_format": "true",
                        "keyterm": "Imibo",
                    },
                    headers={
                        "Authorization": f"Token {DEEPGRAM_API_KEY}",
                        "Content-Type": "audio/wav",
                    },
                    content=wav_buffer.read(),
                )
                r.raise_for_status()
                dg = r.json()
                channel = dg["results"]["channels"][0]
                alt = channel["alternatives"][0]
                lang = str(channel.get("detected_language", "") or "").lower().split("-")[0]
                text = (alt.get("transcript", "") or "").strip()
                logger.info(f"Deepgram STT [{lang or '?'}]: '{text}'")
                return text, lang
        raise last_err

    if isinstance(resp, str):
        return resp.strip(), ""

    text = (_get(resp, "text", "") or "").strip()
    language = str(_get(resp, "language", "") or "").strip().lower()
    segments = _get(resp, "segments", None) or []

    if segments:
        kept = []
        for seg in segments:
            no_speech = float(_get(seg, "no_speech_prob", 0.0) or 0.0)
            avg_logprob = float(_get(seg, "avg_logprob", 0.0) or 0.0)
            compression = float(_get(seg, "compression_ratio", 0.0) or 0.0)
            seg_text = (_get(seg, "text", "") or "").strip()
            if no_speech > 0.6 and avg_logprob < -0.7:
                logger.info(f"Dropped segment (no_speech={no_speech:.2f}, logprob={avg_logprob:.2f}): '{seg_text}'")
                continue
            if compression > 2.4:
                logger.info(f"Dropped repetitive segment (compression={compression:.2f}): '{seg_text}'")
                continue
            kept.append(seg_text)
        text = " ".join(kept).strip()

    logger.info(f"STT [{language or '?'}]: '{text}'")
    return text, language


# ==================== LLM ====================
DB_PATH = os.getenv("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "imibo_memory.db")


def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_facts (
                device_id TEXT NOT NULL,
                fact_key TEXT NOT NULL,
                fact_value TEXT NOT NULL,
                PRIMARY KEY (device_id, fact_key)
            )
        """)


def save_message(device_id: str, role: str, content: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO chat_history (device_id, role, content) VALUES (?, ?, ?)",
            (device_id, role, content),
        )


def get_recent_history(device_id: str, limit: int = 6) -> list[dict]:
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT role, content FROM chat_history
            WHERE device_id = ? AND created_at >= datetime('now', '-15 minutes')
            ORDER BY id DESC LIMIT ?
            """,
            (device_id, limit),
        ).fetchall()
    return [{"role": r[0], "content": r[1]} for r in reversed(rows)]


def save_user_fact(device_id: str, key: str, value: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO user_facts (device_id, fact_key, fact_value) VALUES (?, ?, ?)",
            (device_id, key.lower().strip(), value.strip()),
        )


def get_user_facts(device_id: str) -> str:
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT fact_key, fact_value FROM user_facts WHERE device_id = ?",
            (device_id,),
        ).fetchall()
    if not rows:
        return "None saved yet."
    return ", ".join(f"{k}: {v}" for k, v in rows)


init_db()
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get live current weather, temperature, humidity, wind speed, rain chance, and daily high/low for any city.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {
                        "type": "string",
                        "description": "City name, e.g. Bengaluru, Chennai, Coimbatore, Mumbai",
                    }
                },
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the live internet for recent news, cricket scores, gold rates, stock prices, movies, or current events.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Concise search query for live information",
                    }
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember_fact",
            "description": "Save permanent user details when the user shares their name, city, or personal preferences (e.g., 'My name is Bevin').",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Fact category, e.g. name, city, favorite_language"},
                    "value": {"type": "string", "description": "The value to remember, e.g. Bevin"},
                },
                "required": ["key", "value"],
            },
        },
    },
]

WMO_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Foggy", 48: "Depositing rime fog",
    51: "Light drizzle", 53: "Moderate drizzle", 55: "Dense drizzle",
    61: "Slight rain", 63: "Moderate rain", 65: "Heavy rain",
    80: "Light rain showers", 81: "Moderate rain showers", 82: "Heavy rain showers",
    95: "Thunderstorm", 96: "Thunderstorm with slight hail", 99: "Thunderstorm with heavy hail",
}


async def fetch_live_weather(city: str = "Bengaluru") -> str:
    geo_url = "".join(["https://", "geocoding-api.", "open-meteo", ".com/v1/search"])
    weather_url = "".join(["https://", "api.", "open-meteo", ".com/v1/forecast"])
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            geo = await client.get(geo_url, params={"name": city, "count": 1})
            results = geo.json().get("results")
            if not results:
                return f"Could not find weather data for {city}."

            lat, lon = results[0]["latitude"], results[0]["longitude"]
            name = results[0]["name"]
            region = results[0].get("admin1", "")

            w = await client.get(
                weather_url,
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
                    "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                    "timezone": "auto",
                    "forecast_days": 1,
                },
            )
            data = w.json()
            cur = data["current"]
            daily = data["daily"]
            condition = WMO_CODES.get(cur.get("weather_code", 0), "Clear")

            return (
                f"Weather in {name} ({region}): {condition}. "
                f"Current temperature {cur['temperature_2m']}°C (feels like {cur['apparent_temperature']}°C). "
                f"Today's high {daily['temperature_2m_max'][0]}°C, low {daily['temperature_2m_min'][0]}°C. "
                f"Humidity {cur['relative_humidity_2m']}%, wind {cur['wind_speed_10m']} km/h, "
                f"rain probability {daily['precipitation_probability_max'][0]}%, "
                f"current precipitation {cur['precipitation']} mm."
            )
    except Exception as e:
        logger.error(f"Weather API error: {e}")
        return "Sorry, the weather service is temporarily unavailable."


def _ddg_search_sync(query: str) -> str:
    with DDGS() as ddgs:
        results = list(ddgs.text(query, max_results=3))
    if not results:
        return "No live search results found."
    return "\n".join(f"- {r.get('title', '')}: {r.get('body', '')[:250]}" for r in results)


async def fetch_web_search(query: str) -> str:
    try:
        return await asyncio.to_thread(_ddg_search_sync, query)
    except Exception as e:
        logger.error(f"DuckDuckGo search error: {e}")
        return "Sorry, live web search is temporarily unavailable."


async def query_llm(user_text: str, device_id: str = "xiao_esp32c3", history: list[dict] = None) -> str:
    now_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%A, %B %d, %Y at %I:%M %p IST")
    saved_facts = await asyncio.to_thread(get_user_facts, device_id)
    system_prompt = (
        f"Current local date & time: {now_str}. User's current location: Bengaluru, India. "
        f"Known permanent facts about the user: {saved_facts}. "
        "Use the user's name naturally occasionally when known. "
        "If the user asks to repeat or read something again, repeat your previous response from the conversation history. "
        "For normal questions, answer in at most 2 short sentences (unless asked to read a paragraph or full weather). "
        "When the user asks for weather, include all key details (condition, current temp, feels-like, high/low, humidity, wind, and rain chance) in 3 to 4 natural spoken sentences. "
        + CONFIG["llm"]["system_prompt"]
        +"\nIMPORTANT: Reply ONLY in the language of the user's LATEST message above—ignore the language of older messages in history. "
          "If the latest message uses English letters (ASCII), you MUST reply in English. "
          "If it uses Tamil script, reply in Tamil; Devanagari -> Hindi; Kannada -> Kannada; Telugu -> Telugu; Malayalam -> Malayalam. "
          "No lists, no markdown."

    )
    models = CONFIG["llm"].get("models") or [
        "qwen/qwen3.8-27b",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
    ]
    messages = [
        {"role": "system", "content": system_prompt},
        *(history or []),
        {"role": "user", "content": user_text},
    ]

    last_error = None
    for model_name in models:
        try:
            kwargs = {}
            if "gpt-oss" in model_name:
                kwargs["extra_body"] = {"reasoning_effort": "low"}

            resp = await groq_client.chat.completions.create(
                model=model_name,
                messages=messages,
                tools=TOOLS,
                tool_choice="auto",
                temperature=CONFIG["llm"]["temperature"],
                max_tokens=max(LLM_MAX_TOKENS, int(CONFIG["llm"].get("max_tokens", 0) or 0)),
                **kwargs,
            )
            msg = resp.choices[0].message

            if msg.tool_calls:
                # work on a copy so a failed model does not leave half a tool exchange behind
                tool_messages = messages + [msg]
                for tc in msg.tool_calls:
                    args = json.loads(tc.function.arguments or "{}")
                    if tc.function.name == "get_weather":
                        tool_result = await fetch_live_weather(args.get("city", "Bengaluru"))
                    elif tc.function.name == "web_search":
                        tool_result = await fetch_web_search(args.get("query", user_text))
                    elif tc.function.name == "remember_fact":
                        k, v = args.get("key", "note"), args.get("value", "")
                        await asyncio.to_thread(save_user_fact, device_id, k, v)
                        tool_result = f"Saved {k} = {v}."
                    else:
                        tool_result = "Unknown tool."
                    logger.info(f"Tool [{tc.function.name}] result: {tool_result[:120]}")
                    tool_messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": tool_result,
                    })

                follow_up = await groq_client.chat.completions.create(
                    model=model_name,
                    messages=tool_messages,
                    temperature=CONFIG["llm"]["temperature"],
                    max_tokens=max(LLM_MAX_TOKENS, int(CONFIG["llm"].get("max_tokens", 0) or 0)),
                    **kwargs,
                )
                content = (follow_up.choices[0].message.content or "").strip()
            else:
                content = (msg.content or "").strip()

            content = _THINK.sub("", content).strip()
            if content:
                return content
            logger.warning(f"{model_name} returned an empty reply, trying the next model")
        except Exception as e:
            if any(code in str(e) for code in ("429", "404", "400")):
                last_error = e
                logger.warning(f"{model_name} failed ({str(e)[:120]}), trying the next model")
                continue
            raise
    if last_error:
        raise last_error
    return "Sorry, I didn't catch that."


# ==================== TEXT TO SPEECH ====================
async def text_to_speech(text: str) -> bytes:
    t0 = time.perf_counter()
    clean_text = re.sub(r"[*#_`]", "", text).strip()
    if not clean_text:
        return b""
    voice = pick_tts_voice(clean_text)
    logger.info(f"Edge-TTS ({voice}): '{clean_text[:50]}'")
    try:
        communicate = edge_tts.Communicate(clean_text, voice)
        mp3_buffer = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                mp3_buffer.write(chunk["data"])

        mp3_buffer.seek(0)
        if mp3_buffer.getbuffer().nbytes == 0:
            return b""
        container = av.open(mp3_buffer, format="mp3")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        pcm_chunks = []
        for frame in container.decode(audio=0):
            for resampled_frame in resampler.resample(frame):
                pcm_chunks.append(resampled_frame.to_ndarray().tobytes())
        samples = np.frombuffer(b"".join(pcm_chunks), dtype=np.int16)
        audio_bytes = (np.tanh((samples / 32768.0) * 2.6) * 31000).astype(np.int16).tobytes()
        logger.info(f"TTS: {len(audio_bytes)} bytes in {time.perf_counter() - t0:.2f}s")
        return audio_bytes
    except Exception as e:
        logger.warning(f"TTS failed for '{clean_text[:30]}': {e}")
        return b""


def _decode_batch(frames_iter, resampler, count: int = 16):
    """Decode up to `count` frames to 16 kHz mono s16 PCM. Returns (bytes, finished)."""
    out = bytearray()
    for _ in range(count):
        frame = next(frames_iter, None)
        if frame is None:
            return bytes(out), True
        for rf in resampler.resample(frame):
            out += rf.to_ndarray().tobytes()
    return bytes(out), False


# ==================== CLIENT HANDLER ====================
class ClientHandler:
    def __init__(self, websocket: WebSocketServerProtocol):
        self.ws = websocket
        self.audio_buffer = AudioBuffer(
            sample_rate=CONFIG["audio"]["sample_rate"],
            channels=CONFIG["audio"]["channels"],
            dtype=np.int16,
        )
        self.is_listening = False
        self.gen = 0                                  # bumped on interrupt and on every new turn
        self.reply_task = None
        self.client_id = id(websocket)
        self.device_id = "xiao_esp32c3"
        logger.info(f"Client {self.client_id} connected")

    # ---------- incoming ----------
    async def handle_message(self, message):
        if isinstance(message, str):
            await self.handle_text(message)
        else:
            await self.handle_binary(message)

    def cancel_reply(self):
        self.gen += 1
        if self.reply_task and not self.reply_task.done():
            self.reply_task.cancel()
        self.reply_task = None

    async def handle_text(self, message: str):
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            logger.warning(f"Invalid JSON from client {self.client_id}")
            return
        msg_type = data.get("type")

        if msg_type == "hello":
            logger.info(f"Client {self.client_id} hello")
            await self.send_json({"type": "welcome", "status": "ready"})

        elif msg_type == "interrupt":
            self.cancel_reply()
            self.is_listening = False
            logger.info(f"Client {self.client_id} interrupted")

        elif msg_type == "start_listening":
            self.cancel_reply()                       # kills any old reply still running
            self.is_listening = True
            self.audio_buffer.clear()
            logger.info(f"Client {self.client_id} started listening")
            await self.send_json({"type": "listening_started"})

        elif msg_type == "stop_listening":
            self.is_listening = False
            logger.info(f"Client {self.client_id} stopped listening")
            self.reply_task = asyncio.create_task(self.process_audio())

        elif msg_type == "ping":
            await self.send_json({"type": "pong"})

    async def handle_binary(self, data: bytes):
        if self.is_listening:
            self.audio_buffer.add_chunk(data)

    # ---------- outgoing audio ----------
    async def stream_pcm(self, pcm: bytes, pacer: Pacer, alive) -> bool:
        """Send PCM paced in real time. Returns False if interrupted."""
        for i in range(0, len(pcm), CHUNK_BYTES):
            if not alive():
                return False
            chunk = pcm[i:i + CHUNK_BYTES]
            await self.ws.send(chunk)
            await pacer.pace((len(chunk) / 2) / SAMPLE_RATE)
        return True

    async def stream_song(self, path: str, alive) -> bool:
        proc = container = None
        if path.startswith("http"):
            # yt-dlp pipes the audio itself: YouTube rejects plain fetches of the raw stream URL (403 on VPS IPs)
            cmd = [sys.executable, "-m", "yt_dlp", "-f", "bestaudio", "--no-playlist", "-q", "-o", "-", path]
            if os.getenv("YTDLP_COOKIES"):
                cmd[3:3] = ["--cookies", os.environ["YTDLP_COOKIES"]]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        try:
            container = await asyncio.to_thread(av.open, proc.stdout if proc else path)
            resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            frames_iter = container.decode(audio=0)
            pacer = Pacer()
            buf = bytearray()
            finished = False
            while alive():
                pcm, finished = await asyncio.to_thread(_decode_batch, frames_iter, resampler)
                if pcm:
                    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) * MUSIC_VOLUME
                    buf.extend(np.clip(samples, -32768, 32767).astype(np.int16).tobytes())
                while len(buf) >= CHUNK_BYTES and alive():
                    await self.ws.send(bytes(buf[:CHUNK_BYTES]))
                    del buf[:CHUNK_BYTES]
                    await pacer.pace(CHUNK_SECONDS)
                if finished:
                    break
            if alive() and buf:
                await self.ws.send(bytes(buf))
                await pacer.pace((len(buf) / 2) / SAMPLE_RATE)
            return alive()
        finally:
            if container:
                container.close()
            if proc:
                proc.kill()

    # ---------- main pipeline ----------
    async def process_audio(self):
        my_gen = self.gen

        def alive() -> bool:
            return my_gen == self.gen

        audio = self.audio_buffer.get_audio()
        if len(audio) == 0:
            logger.warning("No audio data received")
            await self.send_json({"type": "error", "message": "No audio received"})
            return

        duration = len(audio) / SAMPLE_RATE
        rms = float(np.sqrt(np.mean(audio.astype(np.float32) ** 2)))
        has_voice, p20, p90 = speech_check(audio)
        logger.info(f"Audio {duration:.2f}s | RMS {rms:.0f} | frame p20 {p20:.0f} p90 {p90:.0f} | speech={has_voice}")

        if duration < MIN_AUDIO_SEC or rms < MIN_AUDIO_RMS or not has_voice:
            await self.send_json({"type": "error", "message": "No speech detected"})
            return

        try:
            audio = await asyncio.to_thread(clean_audio, audio)

            await self.send_json({"type": "stt_start"})
            text, language = await speech_to_text(audio)
            if not alive():
                return

            allowed = language == "" or language in ALLOWED_LANGUAGES
            if not text or not allowed or is_hallucination(text):
                logger.info(f"Rejected transcript (lang={language or '?'}): '{text}'")
                await self.send_json({"type": "error", "message": "No speech detected"})
                return

            await self.send_json({"type": "stt_result", "text": text})
            normalized = normalize_text(text)

            # ---------- songs ----------
            is_song, song_path, song_query = find_song(text)
            song_title = None

            if is_song and song_path:
                song_title = os.path.splitext(os.path.basename(song_path))[0]
            elif is_song and song_query:
                await self.send_json({"type": "llm_start"})
                song_path, song_title = await asyncio.to_thread(search_youtube_audio, song_query)
                if not alive():
                    return

            if is_song and song_path:
                logger.info(f"Playing song: {song_title}")
                await self.send_json({"type": "llm_result", "text": f"Playing {song_title}"})
                await self.send_json({"type": "tts_start", "music": True})
                try:
                    completed = await self.stream_song(song_path, alive)
                except Exception as song_err:
                    logger.error(f"Song playback error: {song_err}")
                    completed = False
                if alive():
                    await self.send_json({"type": "tts_end"})
                    logger.info(f"Song finished ({'complete' if completed else 'stopped'})")
                return

            # ---------- reply text ----------
            if is_song and not song_path:
                response = "Sorry, I couldn't find that song."
            elif normalized in STOP_PHRASES:
                response = "Okay."
            else:
                await self.send_json({"type": "llm_start"})
                history = await asyncio.to_thread(get_recent_history, self.device_id, 6)
                response = await query_llm(text, self.device_id, history)
                if alive():
                    await asyncio.to_thread(save_message, self.device_id, "user", text)
                    await asyncio.to_thread(save_message, self.device_id, "assistant", response)
            if not alive():
                return
            await self.send_json({"type": "llm_result", "text": response})

            sentences = split_sentences(response) or [response]
            await self.send_json({"type": "tts_start"})

            # Synthesize all sentences at once, play them in order (no gaps beyond the pause).
            tasks = [asyncio.create_task(text_to_speech(s)) for s in sentences]
            pacer = Pacer()
            pause_pcm = bytes(int(SAMPLE_RATE * 2 * PAUSE_BETWEEN_SENTENCES_MS / 1000) // 2 * 2)
            try:
                for index, task in enumerate(tasks):
                    pcm = await task
                    if not alive():
                        return
                    if pcm and not await self.stream_pcm(pcm, pacer, alive):
                        logger.info("TTS stream stopped (interrupted)")
                        return
                    if pcm and index < len(tasks) - 1:
                        # silence = listening window for voice interruption
                        if not await self.stream_pcm(pause_pcm, pacer, alive):
                            return
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()

            if alive():
                await self.send_json({"type": "tts_end"})
                logger.info(f"Client {self.client_id} response complete")

        except asyncio.CancelledError:
            logger.info("Reply cancelled")
            raise
        except Exception as e:
            logger.error(f"Error processing audio: {e}")
            if alive():
                await self.send_json({"type": "error", "message": str(e)[:120]})

    async def send_json(self, data: dict):
        msg = json.dumps(data)
        websockets.broadcast(VIEWERS, msg)            # live page sees every device event
        try:
            await self.ws.send(msg)
        except websockets.exceptions.ConnectionClosed:
            pass

    async def run(self):
        try:
            async for message in self.ws:
                await self.handle_message(message)
        except websockets.exceptions.ConnectionClosed:
            logger.info(f"Client {self.client_id} disconnected")
        except Exception as e:
            logger.error(f"Client {self.client_id} error: {e}")
        finally:
            self.cancel_reply()


# ==================== LIVE WEB PAGE ====================
VIEWERS: set = set()
INDEX_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
VIEWER_KEY = os.getenv("VIEWER_KEY")                  # optional: page then needs ?key=<VIEWER_KEY>


def key_ok(path: str) -> bool:
    return not VIEWER_KEY or parse_qs(urlsplit(path).query).get("key") == [VIEWER_KEY]


async def serve_page(path: str, headers):
    """Plain HTTP requests get the live page; WebSocket upgrades go on to `handler`."""
    if headers.get("Upgrade", "").lower() == "websocket":
        return None
    if urlsplit(path).path != "/":
        return HTTPStatus.NOT_FOUND, [], b"Not found\n"
    if not key_ok(path):
        return HTTPStatus.FORBIDDEN, [], b"Forbidden\n"
    with open(INDEX_HTML, "rb") as f:
        return HTTPStatus.OK, [("Content-Type", "text/html; charset=utf-8")], f.read()


async def handler(websocket: WebSocketServerProtocol):
    if urlsplit(websocket.path).path == "/viewer":
        if not key_ok(websocket.path):
            await websocket.close(1008, "bad key")
            return
        VIEWERS.add(websocket)
        try:
            await websocket.wait_closed()
        finally:
            VIEWERS.discard(websocket)
        return
    client = ClientHandler(websocket)
    await client.run()


async def main():
    host = CONFIG["server"]["host"]
    port = CONFIG["server"]["port"]
    os.makedirs(MUSIC_DIR, exist_ok=True)

    logger.info(f"Starting AI Assistant Server on {host}:{port}")
    logger.info("Groq (Whisper + LLM) + Edge-TTS + local music folder")
    logger.info(f"Music folder: {MUSIC_DIR} ({len(list_songs())} songs)")

    async with websockets.serve(handler, host, port, max_size=10_000_000, ping_interval=None,
                                process_request=serve_page):
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Server stopped")
