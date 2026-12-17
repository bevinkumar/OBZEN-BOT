# OBZEN Bot — Multilingual ESP32-C3 Voice AI Assistant

A real-time, full-duplex multilingual voice assistant built on the **Seeed Studio XIAO ESP32-C3** powered by a **Python WebSocket server**, **Groq Cloud (Whisper + GPT-OSS-20B)**, **Microsoft Edge-TTS**, and **live YouTube audio streaming (`yt-dlp`)**.

---

## Features
- **Multilingual Speech & Voice Routing:** Automatically transcribes and speaks back in **English, Tamil, Hindi, Kannada, Telugu, and Malayalam** by detecting the Unicode script of the response and switching to native neural voices (`en-IN-NeerjaNeural`, `ta-IN-PallaviNeural`, `hi-IN-SwaraNeural`, `kn-IN-SapnaNeural`, `te-IN-ShrutiNeural`, `ml-IN-SobhanaNeural`).
- **Ultra-Fast Cloud AI Pipeline:** Uses Groq's `whisper-large-v3-turbo` for automatic language speech-to-text and `openai/gpt-oss-20b` for sub-second conversational responses.
- **Customizable Bot Identity (`config.yaml`):** Easily configure the assistant's name (**OBZEN Bot**), personality, response length, and temperature without modifying Python code.
- **Live Song Playback (`yt-dlp` + `PyAV`):** Say *"Play [song name]"* or *"Sing [song name]"* to search YouTube and stream live 16 kHz mono audio directly to the ESP32 speaker without saving files locally.
- **Hardware Push-Button Interruption:** Press the physical tactile button on `D6` anytime to immediately flush the audio buffer, stop OBZEN Bot mid-sentence or mid-song, and start a new voice query.
- **Audio Clarity & Loudness Processing:**
  - **4x Digital Mic Gain Boost:** Amplifies raw INMP441 I2S microphone input on the ESP32 before transmission.
  - **RMS Silence & Hallucination Filtering:** Ignores quiet background room noise and punctuation-only Whisper outputs.
  - **Soft-Compressed Loudness Boost (`np.tanh`):** Increases perceived speaker loudness cleanly while preventing bass clipping and cone vibration.
  - **12-Packet Pre-Buffering & 2048-Byte Batching:** Eliminates Wi-Fi packet jitter and audio stuttering on single-core ESP32-C3 playback.
- **Auto-Recovery & Multi-Client Support:** Includes a 10-second processing timeout safeguard on the ESP32 and independent per-client WebSocket handlers on the Python server.
- **Real-Time OLED Status Display:** Shows Wi-Fi connection progress, server IP, transcribed user speech, and AI responses on a 128×64 SSD1306 OLED screen.

---

## System Architecture

```text
[ XIAO ESP32-C3 ] <--- Wi-Fi (WebSocket :8765) ---> [ Python Server ] <--- HTTPS API ---> [ Cloud Services ]
 • INMP441 Mic (4x Gain)                             • server_simple.py                    • Groq Whisper (STT)
 • MAX98357A Speaker (Pre-buffered)                  • Audio Resampling (PyAV)             • Groq GPT-OSS-20B (LLM)
 • SSD1306 OLED Display (I2C)                        • Soft Volume Compression (tanh)      • Microsoft Edge-TTS
 • Tactile Interrupt Button (D6)                     • Unicode Language Voice Router       • YouTube Audio (yt-dlp)
```

---

## Hardware Wiring (Seeed Studio XIAO ESP32-C3)

### 1. Shared I2S Bus (INMP441 Microphone + MAX98357A Amplifier)

| XIAO ESP32-C3 Pin | GPIO | INMP441 Mic | MAX98357A Amp | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **D0** | `GPIO 2` | `SCK` | `BCLK` | Shared I2S Bit Clock |
| **D1** | `GPIO 3` | `WS` | `LRC` | Shared I2S Word Select |
| **D2** | `GPIO 4` | — | `DIN` | Speaker Audio Data Out |
| **D3** | `GPIO 5` | `SD` | — | Microphone Audio Data In |
| **3V3** | `3.3V` | `VDD` | — | 3.3V Power for Mic |
| **5V (`VBUS`)** | `5V` | — | `VIN` | 5V Power for Amplifier |
| **GND** | `GND` | `GND` & `L/R` | `GND` | Common Ground (`L/R` to GND = Left Channel) |
| — | — | — | `GAIN` | Leave floating (`9 dB`) or `100 kOhm` to `5V` (`3 dB`) |

### 2. OLED Display (I2C) & Push-Button Interrupt

| Component Pin | XIAO ESP32-C3 Pin | GPIO | Notes |
| :--- | :--- | :--- | :--- |
| **OLED SDA** | `D4` | `GPIO 6` | I2C Data (`0x3C`) |
| **OLED SCL** | `D5` | `GPIO 7` | I2C Clock |
| **OLED VCC / GND** | `3V3` / `GND` | — | 3.3V Power & Ground |
| **Push Button Leg 1** | `D6` | `GPIO 21` | Internal `INPUT_PULLUP` enabled |
| **Push Button Leg 2** | `GND` | — | Active-LOW interrupt trigger |

---

## Setup & Installation

### 1. Python Server Setup (local)
1. Create a virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   .venv\Scripts\activate        # Windows  (Linux/macOS: source .venv/bin/activate)
   pip install -r requirements.txt
   ```
2. Set your **Groq API Key**:
   - **Windows PowerShell:** `$env:GROQ_API_KEY="your_groq_api_key_here"`
   - **Linux / macOS:** `export GROQ_API_KEY="your_groq_api_key_here"`
3. Configure the assistant's prompt in `config.yaml`, then start the server:
   ```bash
   python server_simple.py
   ```

### 1b. Deploy on VPS (Coolify)
1. **DNS:** `A` record `imibo.obzentechnolabs.com` → VPS IP. In Cloudflare set it to **DNS only** (grey cloud): proxying live audio through Cloudflare adds seconds of latency on some ISPs.
2. **Coolify → New Resource → Public Repository** → this repo, branch `main` → **Build Pack: Dockerfile**.
3. **Ports Exposes:** `8765` · **Ports Mappings:** empty (the firewall only needs 80/443).
4. **Domains:** `https`, `imibo.obzentechnolabs.com`, port `8765`, path empty. Coolify issues the Let's Encrypt cert.
5. **Environment Variables:** `GROQ_API_KEY` (required), `DEEPGRAM_API_KEY` (optional STT fallback), `DB_PATH=/app/data/imibo_memory.db`.
   **Persistent Storage → Volume Mount** at `/app/data` so chat memory survives redeploys. **Deploy.**
6. **ESP32:**
   ```cpp
   const char* SERVER_HOST = "imibo.obzentechnolabs.com";
   const uint16_t SERVER_PORT = 443;
   #define USE_SSL 1   // already the default in Obzen_bot.ino
   ```
- **Live page:** open `https://imibo.obzentechnolabs.com/` in a browser to watch the conversation (what you said, the reply, and the device status) as it happens. Set env `VIEWER_KEY` to make it private, then open `https://imibo.obzentechnolabs.com/?key=<VIEWER_KEY>`.
- If songs fail with *"Sign in to confirm you're not a bot"*: add `cookies.txt` as a **Persistent Storage → File Mount** at `/app/cookies.txt` and set env `YTDLP_COOKIES=/app/cookies.txt`.

### 2. ESP32-C3 Firmware Setup
1. Open the `.ino` sketch in **Arduino IDE** with the **ESP32 board package** installed.
2. Install the required libraries via Library Manager:
   - `WebSockets` (by Markus Sattler)
   - `ArduinoJson`
   - `Adafruit GFX Library`
   - `Adafruit SSD1306`
3. Update your Wi-Fi credentials and computer's local IPv4 address at the top of the sketch:
   ```cpp
   const char* WIFI_SSID = "YOUR_WIFI_SSID";
   const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
   const char* SERVER_HOST = "192.168.1.XXX"; // Your host PC's IPv4 address
   ```
4. Select **XIAO_ESP32C3** and click **Upload**.

---

## Usage
1. Start `server_simple.py` on your host computer, then power on the XIAO ESP32-C3.
2. Once connected, the OLED displays **`Listening... Speak now`**.
3. Speak naturally in English, Tamil, Hindi, Kannada, Telugu, or Malayalam (e.g., *"What is your name?"*).
4. To stream music, say **"Play [song name]"** (e.g., *"Play Believer song"*).
5. Press the push button on **`D6`** at any time to immediately stop audio playback and start a new question.
