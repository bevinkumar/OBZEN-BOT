#!/usr/bin/env python3
import asyncio
import io
import json
import logging
import os
import re
import subprocess
import sys
import wave
from collections import deque
from dataclasses import dataclass

import av
import edge_tts
import numpy as np
import websockets
import yaml
from openai import AsyncOpenAI
from websockets.server import WebSocketServerProtocol

def pick_tts_voice(text: str) -> str:
    for ch in text:
        code = ord(ch)
        if 0x0B80 <= code <= 0x0BFF:      # Tamil
            return "ta-IN-PallaviNeural"
        elif 0x0900 <= code <= 0x097F:    # Hindi
            return "hi-IN-SwaraNeural"
        elif 0x0C80 <= code <= 0x0CFF:    # Kannada
            return "kn-IN-SapnaNeural"
        elif 0x0C00 <= code <= 0x0C7F:    # Telugu
            return "te-IN-ShrutiNeural"
        elif 0x0D00 <= code <= 0x0D7F:    # Malayalam
            return "ml-IN-SobhanaNeural"
    return "en-IN-NeerjaNeural"           # English (India)

def extract_song_query(text: str) -> str | None:
    lower = text.lower().strip()
    triggers = [
        "play the song", "play song", "sing the song", "sing song",
        "play ", "sing ", "\u0baa\u0bbe\u0b9f\u0bcd\u0b9f\u0bc1 \u0baa\u0bbe\u0b9f\u0bc1", "\u0baa\u0bbe\u0b9f\u0bc1"
    ]
    for trig in triggers:
        if trig in lower:
            idx = lower.find(trig)
            song_name = text[idx + len(trig):].strip(" .!?,")
            if not song_name or song_name.lower() in ("a song", "something", "music", "song"):
                return "peaceful acoustic melody song audio"
            return f"{song_name} song audio"
    return None

def open_youtube_audio(search_query: str) -> subprocess.Popen:
    # yt-dlp downloads and pipes the audio itself: YouTube rejects plain fetches of the raw stream URL
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bestaudio",
        "--no-playlist",
        "-q", "-o", "-",
        f"ytsearch1:{search_query}"
    ]
    if os.getenv("YTDLP_COOKIES"):  # YouTube often blocks VPS IPs; a cookies.txt gets around it
        cmd[3:3] = ["--cookies", os.environ["YTDLP_COOKIES"]]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE)

def load_config(path: str = "config.yaml") -> dict:
    with open(path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)

CONFIG = load_config()

logging.basicConfig(
    level=getattr(logging, CONFIG['logging']['level']),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(CONFIG['logging']['file'], encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("AIAssistant")

@dataclass
class AudioBuffer:
    sample_rate: int = 16000
    channels: int = 1
    dtype: np.dtype = np.int16
    _buffer: deque = None
    _max_chunks: int = 500

    def __post_init__(self):
        self._buffer = deque(maxlen=self._max_chunks)

    def add_chunk(self, chunk: bytes):
        arr = np.frombuffer(chunk, dtype=self.dtype)
        self._buffer.append(arr)

    def get_audio(self) -> np.ndarray:
        if not self._buffer:
            return np.array([], dtype=self.dtype)
        return np.concatenate(list(self._buffer))

    def clear(self):
        self._buffer.clear()

api_key = os.getenv("GROQ_API_KEY") or os.getenv("OPENAI_API_KEY")
if not api_key:
    print("ERROR: GROQ_API_KEY environment variable not set!")
    sys.exit(1)

groq_url = "https://" + "api." + "groq." + "com/openai/v1"
groq_client = AsyncOpenAI(
    api_key=api_key,
    base_url=groq_url
)

async def speech_to_text(audio_data: np.ndarray) -> str:
    if audio_data.dtype != np.int16:
        audio_data = (audio_data * 32767).astype(np.int16)

    wav_buffer = io.BytesIO()
    with wave.open(wav_buffer, 'wb') as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(audio_data.tobytes())

    wav_buffer.seek(0)
    wav_buffer.name = "audio.wav"

    logger.info("Sending audio to Groq Whisper API (auto-detect language)...")
    response = await groq_client.audio.transcriptions.create(
        model="whisper-large-v3-turbo",
        file=wav_buffer,

        response_format="text"
    )

    text = response.strip()
    logger.info(f"STT: '{text}'")
    return text

async def query_llm(user_text: str) -> str:
    multilingual_prompt = (
        CONFIG['llm']['system_prompt']
        + "\nIMPORTANT: Always reply in the exact same language and native script that the user spoke "
          "(e.g., if the user speaks Tamil, reply in Tamil script \u0ba4\u0bae\u0bbf\u0bb4\u0bcd; if Hindi, reply in Devanagari; "
          "if Kannada, reply in Kannada script; if English, reply in English). Keep replies concise and natural for voice."
    )
    response = await groq_client.chat.completions.create(
        model="llama-3.1-8b-instant",
        messages=[
            {"role": "system", "content": multilingual_prompt},
            {"role": "user", "content": user_text}
        ],
        temperature=CONFIG['llm']['temperature'],
        max_tokens=CONFIG['llm']['max_tokens']
    )
    return to_display_text(response.choices[0].message.content)

# OLED font is ASCII-only: map the typographic spaces/punctuation LLMs emit to plain ASCII
_ASCII_PUNCT = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                              "–": "-", "—": "-", "…": "..."})

def to_display_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).translate(_ASCII_PUNCT).strip()

async def text_to_speech(text: str) -> bytes:
    clean_text = re.sub(r'[*#_`]', '', text)
    voice = pick_tts_voice(clean_text)
    logger.info(f"Generating Edge-TTS ({voice}) for: '{clean_text[:50]}...'")
    communicate = edge_tts.Communicate(clean_text, voice)
    mp3_buffer = io.BytesIO()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            mp3_buffer.write(chunk["data"])

    mp3_buffer.seek(0)
    container = av.open(mp3_buffer, format="mp3")
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)

    pcm_chunks = []
    for frame in container.decode(audio=0):
        for resampled_frame in resampler.resample(frame):
            pcm_chunks.append(resampled_frame.to_ndarray().tobytes())

    audio_bytes = b"".join(pcm_chunks)
    samples = np.frombuffer(audio_bytes, dtype=np.int16)
    audio_bytes = (np.tanh((samples / 32768.0) * 2.6) * 31000).astype(np.int16).tobytes()
    logger.info(f"TTS generated: {len(audio_bytes)} bytes")
    return audio_bytes

class ClientHandler:
    def __init__(self, websocket: WebSocketServerProtocol):
        self.ws = websocket
        self.audio_buffer = AudioBuffer(
            sample_rate=CONFIG['audio']['sample_rate'],
            channels=CONFIG['audio']['channels'],
            dtype=np.int16
        )
        self.is_listening = False
        self.interrupted = False
        self.client_id = id(websocket)
        logger.info(f"Client {self.client_id} connected")

    async def handle_message(self, message: bytes | str):
        if isinstance(message, str):
            await self.handle_text(message)
        else:
            await self.handle_binary(message)

    async def handle_text(self, message: str):
        try:
            data = json.loads(message)
            msg_type = data.get("type")

            if msg_type == "hello":
                logger.info(f"Client {self.client_id} hello")
                await self.send_json({"type": "welcome", "status": "ready"})

            elif msg_type == "interrupt":
                self.interrupted = True
                logger.info(f"Client {self.client_id} interrupted AI")

            elif msg_type == "start_listening":
                self.interrupted = False
                self.is_listening = True
                self.audio_buffer.clear()
                logger.info(f"Client {self.client_id} started listening")
                await self.send_json({"type": "listening_started"})

            elif msg_type == "stop_listening":
                self.is_listening = False
                logger.info(f"Client {self.client_id} stopped listening")
                asyncio.create_task(self.process_audio())

            elif msg_type == "ping":
                await self.send_json({"type": "pong"})

        except json.JSONDecodeError:
            logger.warning(f"Invalid JSON from client {self.client_id}")

    async def handle_binary(self, data: bytes):
        if self.is_listening:
            self.audio_buffer.add_chunk(data)

    async def process_audio(self):
        audio = self.audio_buffer.get_audio()

        if len(audio) == 0:
            logger.warning("No audio data received")
            await self.send_json({"type": "error", "message": "No audio received"})
            return

        duration = len(audio) / CONFIG['audio']['sample_rate']
        rms = float(np.sqrt(np.mean(audio.astype(np.float32) ** 2)))
        logger.info(f"Processing {duration:.2f}s of audio | RMS: {rms:.1f}")

        if duration < 0.5 or rms < 250:
            await self.send_json({"type": "error", "message": "Audio too short or quiet"})
            return

        try:
            await self.send_json({"type": "stt_start"})
            text = await speech_to_text(audio)
            await self.send_json({"type": "stt_result", "text": text})

            cleaned = text.strip(" .!?,;:-")
            if not cleaned or len(cleaned) < 2 or self.interrupted:
                if not cleaned or len(cleaned) < 2:
                    await self.send_json({"type": "error", "message": "Audio too short or quiet"})
                return

            song_query = extract_song_query(text)
            if song_query:
                logger.info(f"Song requested: '{song_query}'")
                await self.send_json({"type": "llm_result", "text": f"Playing: {song_query}"})
                await self.send_json({"type": "tts_start"})

                ytdlp = open_youtube_audio(song_query)
                try:
                    container = await asyncio.to_thread(av.open, ytdlp.stdout)
                    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)

                    pcm_buf = bytearray()
                    chunk_size = 2048
                    for frame in container.decode(audio=0):
                        if self.interrupted:
                            logger.info("Song stopped due to interruption")
                            break
                        for resampled_frame in resampler.resample(frame):
                            samples = np.frombuffer(resampled_frame.to_ndarray().tobytes(), dtype=np.int16)
                            scaled = (np.tanh((samples / 32768.0) * 2.2) * 31000).astype(np.int16).tobytes()
                            pcm_buf.extend(scaled)

                            while len(pcm_buf) >= chunk_size and not self.interrupted:
                                await self.ws.send(bytes(pcm_buf[:chunk_size]))
                                del pcm_buf[:chunk_size]
                                await asyncio.sleep(0.045)

                    container.close()
                except Exception as song_err:
                    logger.error(f"Song playback error: {song_err}")
                    await self.send_json({"type": "llm_result", "text": "Sorry, could not play that song."})
                finally:
                    ytdlp.kill()

                if not self.interrupted:
                    await self.send_json({"type": "tts_end"})
                return

            await self.send_json({"type": "llm_start"})
            response = await query_llm(text)
            if self.interrupted:
                return
            await self.send_json({"type": "llm_result", "text": response})

            await self.send_json({"type": "tts_start"})
            audio_bytes = await text_to_speech(response)

            chunk_size = 2048
            for i in range(0, len(audio_bytes), chunk_size):
                if self.interrupted:
                    logger.info("TTS stream aborted due to interruption")
                    break
                chunk = audio_bytes[i:i+chunk_size]
                await self.ws.send(chunk)
                await asyncio.sleep(0.045)

            if not self.interrupted:
                await self.send_json({"type": "tts_end"})
                logger.info(f"Client {self.client_id} response complete")

        except Exception as e:
            logger.error(f"Error processing audio: {e}")
            await self.send_json({"type": "error", "message": str(e)})

    async def send_json(self, data: dict):
        try:
            await self.ws.send(json.dumps(data))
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

async def handler(websocket: WebSocketServerProtocol):
    client = ClientHandler(websocket)
    await client.run()

async def main():
    host = CONFIG['server']['host']
    port = CONFIG['server']['port']

    logger.info(f"Starting AI Assistant Server on {host}:{port}")
    logger.info("Using Groq (Whisper + GPT-OSS-20B) + Multilingual Edge-TTS + yt-dlp")

    async with websockets.serve(handler, host, port, max_size=10_000_000, ping_interval=None):
        await asyncio.Future()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Server stopped")



