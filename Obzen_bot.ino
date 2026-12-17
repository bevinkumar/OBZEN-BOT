// XIAO ESP32-C3 "Imibo" voice assistant - corrected full firmware
//
// LISTENING
//  - Starts only on sustained sound above the learned room noise.
//  - The END of your turn is decided relative to YOUR OWN voice level (not a fixed noise
//    multiple), so a noisy room can no longer keep a recording open for 12-15 s.
//  - A clip is sent only if it contains enough real voice energy; otherwise it is dropped.
//  - 640 ms pre-roll: word onsets are not clipped.
// INTERRUPT (barge-in), two independent detectors
//  1) LEVEL path: your voice must exceed the speaker's measured echo (calibrated at the
//     start of every reply; it never drifts down).
//  2) LISTENING WINDOWS: when the AI pauses between sentences the speaker is silent, so any
//     voice in that gap is YOU. The server inserts a short pause between sentences.
//  - False interrupts (own echo) are detected afterwards and the echo model corrects itself.
// PLAYBACK
//  - Works with the paced server (real-time streaming); songs come from the server.
//
// Arduino-ESP32 core 2.0.x (legacy driver/i2s.h).
// Libraries: ArduinoJson 6.x, Adafruit GFX, Adafruit SSD1306, WebSockets (links2004), FluxGarage RoboEyes

#include <Arduino.h>
#include <WiFi.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <FluxGarage_RoboEyes.h>
#include <driver/i2s.h>
#include <math.h>

// ==================== CONFIGURATION ====================
const char* WIFI_SSID = "Airtel_OBZEN-TECHNOLABS";
const char* WIFI_PASSWORD = "Obzen@2026";
const char* SERVER_HOST = "imibo.obzentechnolabs.com";   // hosted server (local PC: its LAN IP)
const uint16_t SERVER_PORT = 443;             // local PC: 8765
#define USE_SSL 1                             // 1 = wss:// (domain on 443), 0 = local PC

// ==================== PIN DEFINITIONS ====================
#define OLED_SDA 6
#define OLED_SCL 7
#define OLED_ADDR 0x3C
#define SCREEN_WIDTH 128
#define SCREEN_HEIGHT 64

#define I2S_BCLK 2
#define I2S_LRCLK 3
#define I2S_SPK_DIN 4
#define I2S_MIC_SD 5

// ==================== AUDIO ====================
#define SAMPLE_RATE 16000
#define DMA_BUF_COUNT 6            // 6 x 16 ms = ~96 ms speaker latency
#define DMA_BUF_LEN 256            // frames per read = 16 ms
#define MIC_CHANNEL 0              // 0 = left (INMP441 L/R -> GND), 1 = right (L/R -> 3V3)
#define MIC_SHIFT 14               // 13 = louder, 15 = quieter (watch clip= in [Level])
#define HP_A 0.94f                 // high-pass (~150 Hz)
#define SPK_VOLUME_PCT 75         // lower = less echo = better interrupt

// ==================== SPEECH DETECTION ====================
// A "read" = 16 ms. Everything is relative to the learned room noise.
#define SPEECH_MIN_START 280       // never start below this level
#define SPEECH_MIN_END 170
#define SPEECH_START_X 1.75f       // start level = noise x 2.0
#define START_NEED_OF_12 3         // loud reads (of the last 12) needed to start (~64 ms)
#define CONTINUE_NEED_OF_12 3      // "still talking" reads needed (of the last 12)
#define END_REL 0.30f              // "still talking" level = noise + 30% of the way to YOUR level
#define END_MIN_X 1.35f            // ...but never below noise x 1.35
#define END_SILENCE_MS 900         // pause that ends your turn
#define MIN_SPEECH_MS 250
#define MIN_LOUD_READS 6           // need >=128 ms above the START level, else it was noise
#define MAX_RECORD_MS 12000
#define LISTEN_SETTLE_MS 200
#define NOISE_START 400.0f         // initial noise estimate (adapts within a second)

// ==================== NOISE TRANSCRIPT FILTER ====================
#define FILTER_NOISE_TRANSCRIPTS 1
#define IGNORE_THANK_YOU 1         // Whisper's favourite hallucination

// ==================== VOICE INTERRUPT ====================
#define ENABLE_VOICE_BARGE_IN 1
#define ECHO_RATIO_INIT 0.6f       // used until the first reply has been calibrated
#define BARGE_MARGIN 1.25f          // level path: voice must be this many times above the echo
#define BARGE_MARGIN_MUSIC 1.45f    // songs are continuous: be stricter
#define BARGE_MIN_RMS 600
#define BARGE_NOISE_X 2.5f
#define BARGE_SCORE_TRIGGER 12     // +2 per loud read, -1 per quiet read -> ~9 reads (~150 ms)
#define BARGE_IGNORE_MS 800        // echo calibration window at the start of each reply
#define BARGE_COOLDOWN_MS 1000
#define BARGE_PREROLL_PACKETS 20   // keep ~320 ms before the trigger
// Listening windows (pauses in the AI's speech)
#define BARGE_PAUSE_MODE 1
#define PAUSE_PLAY_RMS 100         // speaker output below this = silent
#define PAUSE_SETTLE_READS 13      // silent for ~208 ms before trusting the mic (DMA delay + echo tail)
#define BARGE_PAUSE_MIN_RMS 350    // voice level that counts inside a window
#define BARGE_PAUSE_NOISE_X 2.2f
#define BARGE_PAUSE_HITS 4         // net loud reads inside the window to trigger
#define PLAYBACK_TAIL_MS 400
#define SPEAKING_TIMEOUT_MS 15000
#define PROCESSING_TIMEOUT_MS 15000
#define DEBUG_LEVELS 1

// ==================== PLAYBACK START ====================
#define PLAYBACK_START_PACKETS 8   // ~128 ms buffered before playing
#define PLAYBACK_START_MS 200

// ==================== QUEUES / SENDING ====================
#define TX_QUEUE_LEN 40            // 640 ms pre-roll
#define RX_QUEUE_LEN 64
#define TX_BATCH 2               // packets per WebSocket frame

// ==================== AUDIO PACKET ====================
struct AudioPacket {
  uint16_t len;
  uint8_t data[DMA_BUF_LEN * 2];
};

// ==================== FLICKER FIX ====================
class BufferedDisplay : public Adafruit_SSD1306 {
 public:
  bool frameReady = false;
  BufferedDisplay(uint8_t w, uint8_t h, TwoWire* twi, int8_t rst)
    : Adafruit_SSD1306(w, h, twi, rst) {}
  void display() { frameReady = true; }
  void flush() { Adafruit_SSD1306::display(); }
};

// ==================== GLOBAL OBJECTS ====================
BufferedDisplay display(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, -1);
RoboEyes<BufferedDisplay> roboEyes(display);
WebSocketsClient webSocket;

QueueHandle_t audioTxQueue = NULL;
QueueHandle_t audioRxQueue = NULL;

enum DeviceState {
  STATE_BOOTING,
  STATE_CONNECTING_WIFI,
  STATE_CONNECTING_SERVER,
  STATE_READY,
  STATE_LISTENING,
  STATE_PROCESSING,
  STATE_SPEAKING,
  STATE_ERROR
};

volatile DeviceState currentState = STATE_BOOTING;
DeviceState lastDisplayedState = (DeviceState)-1;

volatile bool isConnected = false;
volatile bool startListeningRequested = false;
volatile bool bargeInTriggered = false;
volatile bool speechDetected = false;
volatile bool ttsEnded = false;
volatile bool musicMode = false;
volatile bool playbackActive = false;
volatile bool ignoreReply = false;
volatile bool echoBump = false;            // a barge-in turned out to be our own voice
volatile uint8_t bargeReason = 0;          // 0 = level path, 1 = listening window
volatile unsigned long lastSpeechAt = 0;
volatile unsigned long speechStartAt = 0;
volatile unsigned long listenStartedAt = 0;
volatile unsigned long audioStartedAt = 0;
volatile unsigned long lastBargeAt = 0;
volatile unsigned long lastSpeakerWriteAt = 0;
volatile unsigned long firstBinAt = 0;
volatile uint16_t loudReads = 0;
volatile float speechEnv = 0;              // level of YOUR voice during a turn
volatile int32_t playRms = 0;              // smoothed speaker level
volatile int32_t playInstRms = 0;          // level of the last packet written (not smoothed)
volatile int32_t micRmsDbg = 0;
volatile int32_t noiseDbg = 0;
volatile int32_t playPeakDbg = 0;
volatile int32_t startThDbg = 0;
volatile int32_t endThDbg = 0;
volatile int32_t micMaxDbg = 0;
volatile int32_t bargeThDbg = 0;
volatile int32_t bargeScoreDbg = 0;
volatile int32_t pauseHitsDbg = 0;
volatile int32_t clipDbg = 0;
volatile float echoDbg = ECHO_RATIO_INIT;

bool streaming = false;
bool oledAvailable = false;
unsigned long recordingStartedAt = 0;
unsigned long processingStartedAt = 0;
unsigned long speakingStartedAt = 0;

String lastUserText = "";
String lastAiText = "";

void showState(DeviceState state) {
  currentState = state;
}

// ==================== FACE ====================
void drawMochiExtras(DeviceState state) {
  display.fillRoundRect(14, 48, 12, 5, 2, SSD1306_WHITE);
  display.fillRoundRect(102, 48, 12, 5, 2, SSD1306_WHITE);

  if (state == STATE_SPEAKING) {
    int mouthH = ((millis() / 120) % 2 == 0) ? 8 : 3;
    display.fillRoundRect(58, 47, 12, mouthH, 3, SSD1306_WHITE);
  } else if (state == STATE_LISTENING) {
    display.drawCircle(64, 50, 3, SSD1306_WHITE);
  } else if (state == STATE_PROCESSING) {
    display.drawFastHLine(59, 50, 10, SSD1306_WHITE);
  } else {
    display.drawPixel(59, 49, SSD1306_WHITE);
    display.drawPixel(60, 50, SSD1306_WHITE);
    display.drawPixel(61, 51, SSD1306_WHITE);
    display.drawPixel(62, 50, SSD1306_WHITE);
    display.drawPixel(63, 49, SSD1306_WHITE);
    display.drawPixel(64, 49, SSD1306_WHITE);
    display.drawPixel(65, 50, SSD1306_WHITE);
    display.drawPixel(66, 51, SSD1306_WHITE);
    display.drawPixel(67, 50, SSD1306_WHITE);
    display.drawPixel(68, 49, SSD1306_WHITE);
  }
}

void renderState(bool force = false) {
  if (!oledAvailable) return;
  DeviceState state = currentState;

  if (force || state != lastDisplayedState) {
    lastDisplayedState = state;
    roboEyes.setCuriosity(OFF);
    roboEyes.setSweat(OFF);
    roboEyes.setHFlicker(OFF);
    roboEyes.setVFlicker(OFF);

    switch (state) {
      case STATE_BOOTING:
      case STATE_CONNECTING_WIFI:
      case STATE_CONNECTING_SERVER:
        roboEyes.setMood(TIRED);
        roboEyes.setIdleMode(ON, 1, 1);
        break;
      case STATE_READY:
        roboEyes.setMood(DEFAULT);
        roboEyes.setPosition(DEFAULT);
        roboEyes.setIdleMode(ON, 3, 2);
        break;
      case STATE_LISTENING:
        roboEyes.setIdleMode(OFF);
        roboEyes.setMood(DEFAULT);
        roboEyes.setCuriosity(ON);
        roboEyes.setPosition(DEFAULT);
        break;
      case STATE_PROCESSING:
        roboEyes.setIdleMode(OFF);
        roboEyes.setMood(DEFAULT);
        roboEyes.setPosition(NE);
        roboEyes.setSweat(ON);
        break;
      case STATE_SPEAKING:
        roboEyes.setIdleMode(OFF);
        roboEyes.setMood(HAPPY);
        roboEyes.setPosition(DEFAULT);
        roboEyes.anim_laugh();
        break;
      case STATE_ERROR:
        roboEyes.setIdleMode(OFF);
        roboEyes.setMood(ANGRY);
        roboEyes.anim_confused();
        break;
    }
  }

  roboEyes.update();
  static unsigned long lastFlushAt = 0;
  if (display.frameReady || millis() - lastFlushAt > 150) {
    display.frameReady = false;
    drawMochiExtras(state);
    display.flush();
    lastFlushAt = millis();
  }
}

// ==================== I2S SETUP ====================
void setupI2S() {
  i2s_config_t cfg = {};
  cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX | I2S_MODE_TX);
  cfg.sample_rate = SAMPLE_RATE;
  cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;   // BCLK 1.024 MHz = in spec for the INMP441
  cfg.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
  cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
  cfg.dma_buf_count = DMA_BUF_COUNT;
  cfg.dma_buf_len = DMA_BUF_LEN;
  cfg.use_apll = false;
  cfg.tx_desc_auto_clear = true;
  cfg.fixed_mclk = 0;

  i2s_pin_config_t pins = {};
  pins.mck_io_num = I2S_PIN_NO_CHANGE;
  pins.bck_io_num = I2S_BCLK;
  pins.ws_io_num = I2S_LRCLK;
  pins.data_out_num = I2S_SPK_DIN;
  pins.data_in_num = I2S_MIC_SD;

  ESP_ERROR_CHECK(i2s_driver_install(I2S_NUM_0, &cfg, 0, NULL));
  ESP_ERROR_CHECK(i2s_set_pin(I2S_NUM_0, &pins));
  i2s_zero_dma_buffer(I2S_NUM_0);
}

// ==================== MICROPHONE TASK ====================
void micTask(void* param) {
  int32_t* raw = (int32_t*)malloc(DMA_BUF_LEN * 2 * sizeof(int32_t));
  if (raw == NULL) {
    Serial.println("[Error] micTask: out of memory");
    vTaskDelete(NULL);
    return;
  }

  float hpX = 0, hpY = 0;
  float noiseFloor = NOISE_START;
  float micSm = 0;                    // smoothed mic level
  float echoRatio = ECHO_RATIO_INIT;  // mic level / speaker level, calibrated per reply
  float calMax = 0;
  bool calibrated = false;
  uint16_t histStart = 0, histEnd = 0;
  int bargeScore = 0;
  int pauseHits = 0;
  int quietPlayReads = 0;
  int32_t playHist[16] = {0};
  int histIdx = 0;

  while (true) {
    size_t bytesRead = 0;
    esp_err_t err = i2s_read(I2S_NUM_0, raw, DMA_BUF_LEN * 2 * sizeof(int32_t),
                             &bytesRead, portMAX_DELAY);
    if (err != ESP_OK || bytesRead < 8) continue;

    size_t frames = bytesRead / (2 * sizeof(int32_t));
    if (frames > DMA_BUF_LEN) frames = DMA_BUF_LEN;

    DeviceState st = currentState;
    unsigned long now = millis();

    if (echoBump) {                    // last barge-in was our own voice: assume a stronger echo
      echoBump = false;
      echoRatio = fminf(echoRatio * 1.3f, 1.5f);
    }

    // ---- convert + high-pass ----
    AudioPacket packet;
    packet.len = frames * sizeof(int16_t);
    float sumSq = 0;
    int clipCnt = 0;
    for (size_t i = 0; i < frames; i++) {
      float x = (float)(raw[i * 2 + MIC_CHANNEL] >> MIC_SHIFT);
      float y = HP_A * (hpY + x - hpX);
      hpX = x;
      hpY = y;
      int32_t s = (int32_t)y;
      if (s > 32767) { s = 32767; clipCnt++; }
      if (s < -32768) { s = -32768; clipCnt++; }
      int16_t s16 = (int16_t)s;
      memcpy(&packet.data[i * 2], &s16, 2);
      sumSq += (float)s16 * (float)s16;
    }
    float micRms = sqrtf(sumSq / (float)frames);
    micSm = micSm * 0.5f + micRms * 0.5f;
    micRmsDbg = (int32_t)micRms;
    clipDbg += clipCnt;
    if ((int32_t)micRms > micMaxDbg) micMaxDbg = (int32_t)micRms;

    // ---- learn room noise (also before the server connects) ----
    bool learnNoise = (st != STATE_SPEAKING) &&
                      !(st == STATE_LISTENING && speechDetected) &&
                      (now - lastSpeakerWriteAt > 800);
    if (learnNoise) {
      // fast down, medium up for in-range noise, very slow up for loud outliers (speech)
      float k = (micRms < noiseFloor) ? 0.08f
              : ((micRms < noiseFloor * 2.5f) ? 0.02f : 0.002f);
      noiseFloor += (micRms - noiseFloor) * k;
      if (noiseFloor < 20.0f) noiseFloor = 20.0f;
    }
    noiseDbg = (int32_t)noiseFloor;

    if (!isConnected) continue;

    // ---- push to TX queue (drop oldest if full) = rolling pre-roll ----
    if (xQueueSend(audioTxQueue, &packet, 0) != pdTRUE) {
      AudioPacket dummy;
      xQueueReceive(audioTxQueue, &dummy, 0);
      xQueueSend(audioTxQueue, &packet, 0);
    }

    // ---- speaker level history (peak over ~256 ms covers the speaker->mic delay) ----
    playHist[histIdx] = playRms;
    histIdx = (histIdx + 1) & 15;
    int32_t playPeak = 0;
    for (int k = 0; k < 16; k++) if (playHist[k] > playPeak) playPeak = playHist[k];
    playPeakDbg = playPeak;

    if (st == STATE_LISTENING) {
      bargeScore = 0;
      pauseHits = 0;
      quietPlayReads = 0;
      calMax = 0;
      float startTh = fmaxf((float)SPEECH_MIN_START, noiseFloor * SPEECH_START_X);
      startThDbg = (int32_t)startTh;

      if (!speechDetected) {
        histStart = (uint16_t)(((histStart << 1) | (micRms > startTh ? 1 : 0)) & 0x0FFF);
        if (now - listenStartedAt > LISTEN_SETTLE_MS &&
            __builtin_popcount(histStart) >= START_NEED_OF_12) {
          speechStartAt = now;
          lastSpeechAt = now;
          loudReads = (uint16_t)__builtin_popcount(histStart);
          speechEnv = micSm;
          histEnd = 0x0FFF;
          speechDetected = true;
        }
      } else {
        // Level of YOUR voice: fast-ish attack (a single spike barely moves it), slow decay.
        float env = speechEnv;
        if (micSm > env) env += (micSm - env) * 0.15f;
        else env *= 0.998f;
        speechEnv = env;

        // "Still talking" = clearly above the noise, scaled to how loud YOU are.
        float endTh = fmaxf(fmaxf((float)SPEECH_MIN_END, noiseFloor * END_MIN_X),
                            noiseFloor + END_REL * (env - noiseFloor));
        endThDbg = (int32_t)endTh;
        histEnd = (uint16_t)(((histEnd << 1) | (micSm > endTh ? 1 : 0)) & 0x0FFF);

        // Real voice energy: reads clearly above the START level (not just above noise)
        if (micRms > startTh && loudReads < 60000) loudReads++;
        if (__builtin_popcount(histEnd) >= CONTINUE_NEED_OF_12) {
          lastSpeechAt = now;
        }
      }

    } else if (st == STATE_SPEAKING) {
      histStart = 0;
      histEnd = 0;
#if ENABLE_VOICE_BARGE_IN
      bool flowing = playbackActive && (now - lastSpeakerWriteAt) < 300;

      // How long has the speaker output been silent? (what we wrote, not smoothed)
      if (flowing && playInstRms < PAUSE_PLAY_RMS) {
        if (quietPlayReads < 1000) quietPlayReads++;
      } else {
        quietPlayReads = 0;
      }

      // (1) CALIBRATE the echo in the first moments of each reply (you are unlikely to talk yet)
      if (flowing && (now - audioStartedAt) <= BARGE_IGNORE_MS && playPeak > 1000) {
        float r = micSm / (float)playPeak;
        if (r > calMax) calMax = r;
      }
      if ((now - audioStartedAt) > BARGE_IGNORE_MS && calMax > 0) {
        float measured = calMax * 1.25f;              // 25% safety margin
        if (measured < 0.1f) measured = 0.1f;
        if (measured > 1.5f) measured = 1.5f;
        echoRatio = calibrated ? (echoRatio * 0.5f + measured * 0.5f) : measured;
        calibrated = true;
        calMax = 0;
      }

      bool ready = flowing && !bargeInTriggered &&
                   (now - audioStartedAt) > BARGE_IGNORE_MS &&
                   (now - lastBargeAt) > BARGE_COOLDOWN_MS;

      if (ready) {
        // (2a) LEVEL path: are you louder than the speaker's own echo?
        float margin = musicMode ? BARGE_MARGIN_MUSIC : BARGE_MARGIN;
        float th = (float)playPeak * echoRatio * margin;
        float minTh = fmaxf((float)BARGE_MIN_RMS, noiseFloor * BARGE_NOISE_X);
        if (th < minTh) th = minTh;
        bargeThDbg = (int32_t)th;
        if (playPeak > 150) {
          if (micSm > th) bargeScore += 2;
          else if (bargeScore > 0) bargeScore--;
        }
        bargeScoreDbg = bargeScore;
        echoDbg = echoRatio;

        // (2b) LISTENING WINDOW: the AI is paused (speaker silent), so any voice now is YOU
        bool pauseTrig = false;
#if BARGE_PAUSE_MODE
        if (quietPlayReads >= PAUSE_SETTLE_READS) {
          float pth = fmaxf((float)BARGE_PAUSE_MIN_RMS, noiseFloor * BARGE_PAUSE_NOISE_X);
          if (micSm > pth) pauseHits++;
          else if (pauseHits > 0) pauseHits--;
          pauseTrig = (pauseHits >= BARGE_PAUSE_HITS);
        } else {
          pauseHits = 0;
        }
        pauseHitsDbg = pauseHits;
#endif

        if (bargeScore >= BARGE_SCORE_TRIGGER || pauseTrig) {
          bargeReason = pauseTrig ? 1 : 0;
          bargeScore = 0;
          pauseHits = 0;
          lastBargeAt = now;
          speechEnv = micSm;
          bargeInTriggered = true;
        }
      } else {
        bargeScore = 0;
        pauseHits = 0;
      }
#endif
    } else {
      histStart = 0;
      histEnd = 0;
      bargeScore = 0;
      pauseHits = 0;
      quietPlayReads = 0;
      calMax = 0;
    }
  }
}

// ==================== SPEAKER TASK ====================
void speakerTask(void* param) {
  int32_t* stereo = (int32_t*)malloc(DMA_BUF_LEN * 2 * sizeof(int32_t));
  if (stereo == NULL) {
    Serial.println("[Error] speakerTask: out of memory");
    vTaskDelete(NULL);
    return;
  }

  AudioPacket packet;
  bool playbackStarted = false;

  while (true) {
    if (currentState != STATE_SPEAKING) {
      if (playbackStarted) {
        i2s_zero_dma_buffer(I2S_NUM_0);        // silence at once (also on interruption)
        playbackStarted = false;
      }
      playbackActive = false;
      firstBinAt = 0;
      playRms = 0;
      playInstRms = 0;
      vTaskDelay(pdMS_TO_TICKS(10));
      continue;
    }

    if (!playbackStarted) {
      int waiting = (int)uxQueueMessagesWaiting(audioRxQueue);
      bool ready = (waiting >= PLAYBACK_START_PACKETS) ||
                   (waiting > 0 && ttsEnded) ||
                   (waiting > 0 && firstBinAt != 0 && (millis() - firstBinAt) > PLAYBACK_START_MS);
      if (!ready) {
        vTaskDelay(pdMS_TO_TICKS(2));
        continue;
      }
      playbackStarted = true;
      playbackActive = true;
      audioStartedAt = millis();
    }

    if (xQueueReceive(audioRxQueue, &packet, pdMS_TO_TICKS(20)) != pdTRUE) {
      playRms = (playRms * 3) / 4;
      continue;
    }
    if (packet.len < 2) continue;

    size_t frames = packet.len / sizeof(int16_t);
    if (frames > DMA_BUF_LEN) frames = DMA_BUF_LEN;

    float sumSq = 0;
    for (size_t i = 0; i < frames; i++) {
      int16_t s;
      memcpy(&s, &packet.data[i * 2], 2);
      int32_t scaled = ((int32_t)s * SPK_VOLUME_PCT) / 100;
      sumSq += (float)scaled * (float)scaled;
      int32_t s32 = scaled << 16;
      stereo[i * 2] = s32;
      stereo[i * 2 + 1] = s32;
    }
    int32_t r = (int32_t)sqrtf(sumSq / (float)frames);
    playInstRms = r;
    playRms = (playRms * 3 + r) / 4;

    size_t bytesWritten = 0;
    i2s_write(I2S_NUM_0, stereo, frames * 2 * sizeof(int32_t), &bytesWritten, portMAX_DELAY);
    lastSpeakerWriteAt = millis();
  }
}

// ==================== NOISE TRANSCRIPT FILTER ====================
// Drops Whisper hallucinations but KEEPS Indian scripts (Tamil, Hindi, Kannada, Telugu, ...).
bool looksLikeNoiseTranscript(const String& text) {
  size_t n = text.length();
  if (n == 0) return true;

  size_t nonAscii = 0, foreign = 0;
  String c;
  for (size_t i = 0; i < n; i++) {
    uint8_t ch = (uint8_t)text[i];
    if (ch >= 0x80) {
      nonAscii++;
      if ((ch >= 0xE3 && ch <= 0xED) || (ch >= 0xD0 && ch <= 0xDF)) {
        foreign++;                       // CJK/Hangul/Kana, Cyrillic/Hebrew/Arabic lead bytes
      } else if (ch == 0xE0 && i + 1 < n && (uint8_t)text[i + 1] >= 0xB8) {
        foreign++;                       // Thai/Lao (Indian scripts are E0 A4..B7)
      }
      continue;
    }
    if (isalnum(ch)) c += (char)tolower(ch);
  }
  if (foreign >= 2) return true;
  if (c.length() < 3 && nonAscii == 0) return true;

  static const char* const exactList[] = {
    "you", "bye", "okay", "hmm", "the", "and", "thanksforwatching", "thankyouforwatching",
#if IGNORE_THANK_YOU
    "thankyou", "thanks",
#endif
  };
  for (size_t i = 0; i < sizeof(exactList) / sizeof(exactList[0]); i++) {
    if (c == exactList[i]) return true;
  }

  static const char* const containsList[] = {
    "imgoingtogoahead", "subscribe", "suscr",
  };
  for (size_t i = 0; i < sizeof(containsList) / sizeof(containsList[0]); i++) {
    if (c.indexOf(containsList[i]) >= 0) return true;
  }
  return false;
}

// ==================== TX BATCH SENDER ====================
// Sends queued mic packets, TX_BATCH packets per WebSocket frame.
void flushTx(int maxPackets) {
  static uint8_t buf[TX_BATCH * DMA_BUF_LEN * 2];
  AudioPacket pk;
  while (isConnected && maxPackets > 0) {
    size_t off = 0;
    int n = 0;
    while (n < TX_BATCH && maxPackets > 0 && xQueueReceive(audioTxQueue, &pk, 0) == pdTRUE) {
      memcpy(buf + off, pk.data, pk.len);
      off += pk.len;
      n++;
      maxPackets--;
    }
    if (off == 0) break;
    webSocket.sendBIN(buf, off);
  }
}

// ==================== WEBSOCKET EVENTS ====================
void webSocketEvent(WStype_t type, uint8_t* payload, size_t length) {
  switch (type) {
    case WStype_DISCONNECTED: {
      isConnected = false;
      streaming = false;
      speechDetected = false;
      startListeningRequested = false;
      ttsEnded = false;
      musicMode = false;
      ignoreReply = false;
      xQueueReset(audioRxQueue);
      showState(STATE_CONNECTING_SERVER);
      Serial.println("[WS] Disconnected");
      break;
    }

    case WStype_CONNECTED: {
      Serial.println("[WS] Connected");
      StaticJsonDocument<200> doc;
      doc["type"] = "hello";
      doc["device"] = "xiao_esp32c3";
      doc["sample_rate"] = SAMPLE_RATE;
      String msg;
      serializeJson(doc, msg);
      webSocket.sendTXT(msg);

      isConnected = true;
      showState(STATE_READY);
      startListeningRequested = true;
      break;
    }

    case WStype_ERROR: {
      Serial.printf("[WS] Error: %.*s\n", (int)length, payload ? (const char*)payload : "");
      break;
    }

    case WStype_TEXT: {
      StaticJsonDocument<1024> doc;
      DeserializationError err = deserializeJson(doc, payload, length);
      if (err) {
        Serial.printf("[WS] Bad JSON: %s\n", err.c_str());
        break;
      }
      const char* msgType = doc["type"] | "";

      // Ignore replies we cancelled, and stale reply messages while we are listening to a new question
      if ((ignoreReply || currentState == STATE_LISTENING) &&
          (strcmp(msgType, "stt_start") == 0 || strcmp(msgType, "stt_result") == 0 ||
           strcmp(msgType, "llm_result") == 0 || strcmp(msgType, "tts_start") == 0 ||
           strcmp(msgType, "tts_end") == 0)) {
        break;
      }

      if (strcmp(msgType, "start_listening") == 0) {
        // device-driven
      } else if (strcmp(msgType, "stop_listening") == 0) {
        if (streaming) {
          streaming = false;
          processingStartedAt = millis();
          showState(STATE_PROCESSING);
        }
      } else if (strcmp(msgType, "stt_start") == 0) {
        lastUserText = "";
        lastAiText = "";
        musicMode = false;
        processingStartedAt = millis();
        if (currentState != STATE_SPEAKING) showState(STATE_PROCESSING);
      } else if (strcmp(msgType, "stt_result") == 0) {
        lastUserText = String((const char*)(doc["text"] | ""));
        Serial.printf("[STT] You: %s\n", lastUserText.c_str());
        processingStartedAt = millis();

#if FILTER_NOISE_TRANSCRIPTS
        if (looksLikeNoiseTranscript(lastUserText)) {
          Serial.println("[Filter] Noise transcript, ignoring");
          if (millis() - lastBargeAt < 8000) echoBump = true;  // likely our own voice
          ignoreReply = true;
          webSocket.sendTXT("{\"type\":\"interrupt\"}");
          lastUserText = "";
          showState(STATE_READY);
          startListeningRequested = true;
          break;
        }
#endif
      } else if (strcmp(msgType, "llm_result") == 0) {
        lastAiText = String((const char*)(doc["text"] | ""));
        Serial.printf("[AI] %s\n", lastAiText.c_str());
        if (currentState == STATE_PROCESSING) {
          speakingStartedAt = millis();
          ttsEnded = false;
          showState(STATE_SPEAKING);
        }
      } else if (strcmp(msgType, "tts_start") == 0) {
        streaming = false;
        ttsEnded = false;
        musicMode = doc["music"] | false;
        speakingStartedAt = millis();
        if (musicMode) Serial.println("[Music] Song started");
        showState(STATE_SPEAKING);
      } else if (strcmp(msgType, "tts_end") == 0) {
        if (currentState == STATE_SPEAKING) ttsEnded = true;
      } else if (strcmp(msgType, "error") == 0) {
        const char* errorMsg = doc["message"] | "Unknown error";
        Serial.printf("[WS] Server: %s\n", errorMsg);
        // The server found no real speech: if we had just "interrupted", that was our own echo
        if ((strstr(errorMsg, "No speech") || strstr(errorMsg, "too short")) &&
            millis() - lastBargeAt < 8000) {
          echoBump = true;
        }
        if (currentState != STATE_LISTENING) {
          streaming = false;
          ttsEnded = false;
          showState(STATE_READY);
          startListeningRequested = true;
        }
      }
      break;
    }

    case WStype_BIN: {
      if (ignoreReply) break;
      if (currentState == STATE_PROCESSING) {
        speakingStartedAt = millis();
        ttsEnded = false;
        showState(STATE_SPEAKING);          // audio arrived before tts_start
      }
      if (currentState != STATE_SPEAKING) break;

      if (firstBinAt == 0) firstBinAt = millis();

      size_t offset = 0;
      while (offset < length) {
        size_t remaining = length - offset;
        size_t chunkLen = remaining > sizeof(AudioPacket::data) ? sizeof(AudioPacket::data) : remaining;
        AudioPacket packet;
        packet.len = chunkLen;
        memcpy(packet.data, payload + offset, chunkLen);
        if (xQueueSend(audioRxQueue, &packet, pdMS_TO_TICKS(20)) != pdTRUE) {
          AudioPacket dummy;
          xQueueReceive(audioRxQueue, &dummy, 0);
          xQueueSend(audioRxQueue, &packet, 0);
        }
        offset += chunkLen;
      }
      break;
    }

    default:
      break;
  }
}

// ==================== WIFI ====================
bool connectWiFi() {
  WiFi.disconnect(true);
  delay(200);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  WiFi.setTxPower(WIFI_POWER_19_5dBm);
  WiFi.setSleep(false);
  showState(STATE_CONNECTING_WIFI);

  int attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 30) {
    delay(500);
    Serial.print(".");
    renderState();
    attempts++;
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("\n[WiFi] Connected! IP: %s  RSSI: %d dBm\n",
                  WiFi.localIP().toString().c_str(), WiFi.RSSI());
    return true;
  }
  Serial.println("\n[WiFi] Failed");
  showState(STATE_ERROR);
  renderState(true);
  return false;
}

// ==================== SETUP ====================
void setup() {
  Serial.begin(115200);
  delay(1000);
  Serial.println("\n=== Imibo (XIAO ESP32-C3) ===");

  esp_reset_reason_t rr = esp_reset_reason();
  const char* rrName = "other";
  switch (rr) {
    case ESP_RST_POWERON:  rrName = "power-on / USB"; break;
    case ESP_RST_SW:       rrName = "software reset"; break;
    case ESP_RST_PANIC:    rrName = "CRASH (panic)"; break;
    case ESP_RST_INT_WDT:  rrName = "CRASH (interrupt watchdog)"; break;
    case ESP_RST_TASK_WDT: rrName = "CRASH (task watchdog)"; break;
    case ESP_RST_WDT:      rrName = "CRASH (watchdog)"; break;
    case ESP_RST_BROWNOUT: rrName = "BROWNOUT (check power)"; break;
    default: break;
  }
  Serial.printf("[Boot] Reset: %d = %s\n", (int)rr, rrName);
  Serial.printf("[Boot] Free heap: %u\n", (unsigned)ESP.getFreeHeap());

  WiFi.onEvent([](WiFiEvent_t event, WiFiEventInfo_t info) {
    if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
      Serial.printf("[WiFi] Disconnected, reason: %d\n", info.wifi_sta_disconnected.reason);
    }
  });

  Wire.begin(OLED_SDA, OLED_SCL);
  Wire.setClock(400000);
  if (!display.begin(SSD1306_SWITCHCAPVCC, OLED_ADDR)) {
    Serial.println("[OLED] Failed!");
  } else {
    oledAvailable = true;
    roboEyes.begin(SCREEN_WIDTH, SCREEN_HEIGHT, 50);
    roboEyes.setWidth(32, 32);
    roboEyes.setHeight(28, 28);
    roboEyes.setBorderradius(8, 8);
    roboEyes.setSpacebetween(14);
    roboEyes.setAutoblinker(ON, 3, 2);
    showState(STATE_BOOTING);
    renderState(true);
  }

  Serial.println("[I2S] Initializing...");
  setupI2S();

  audioTxQueue = xQueueCreate(TX_QUEUE_LEN, sizeof(AudioPacket));
  audioRxQueue = xQueueCreate(RX_QUEUE_LEN, sizeof(AudioPacket));
  if (!audioTxQueue || !audioRxQueue) {
    Serial.println("[Error] Queue creation failed");
    showState(STATE_ERROR);
    renderState(true);
    while (true) delay(1000);
  }

  xTaskCreate(micTask, "micTask", 6144, NULL, 3, NULL);
  xTaskCreate(speakerTask, "speakerTask", 4096, NULL, 3, NULL);

  while (!connectWiFi()) delay(3000);

  showState(STATE_CONNECTING_SERVER);
  renderState(true);
#if USE_SSL
  webSocket.beginSSL(SERVER_HOST, SERVER_PORT, "/");
#else
  webSocket.begin(SERVER_HOST, SERVER_PORT, "/");
#endif
  webSocket.onEvent(webSocketEvent);
  webSocket.setReconnectInterval(5000);
  webSocket.enableHeartbeat(25000, 10000, 3);
  Serial.println("[System] Ready!");
}

// ==================== MAIN LOOP ====================
void loop() {
  webSocket.loop();
  renderState();

  unsigned long now = millis();

  // ---- Timeouts ----
  if (currentState == STATE_PROCESSING && now - processingStartedAt > PROCESSING_TIMEOUT_MS) {
    Serial.println("[Timeout] Server no response");
    showState(STATE_READY);
    startListeningRequested = true;
  }
  if (currentState == STATE_SPEAKING) {
    unsigned long ref = speakingStartedAt > lastSpeakerWriteAt ? speakingStartedAt : lastSpeakerWriteAt;
    if (now - ref > SPEAKING_TIMEOUT_MS) {
      Serial.println("[Timeout] No audio from server");
      ttsEnded = false;
      xQueueReset(audioRxQueue);
      showState(STATE_READY);
      startListeningRequested = true;
    }
  }

  // ---- Audio done -> let the tail play out, then listen again ----
  if (ttsEnded && currentState == STATE_SPEAKING &&
      uxQueueMessagesWaiting(audioRxQueue) == 0 &&
      now - lastSpeakerWriteAt > PLAYBACK_TAIL_MS) {
    ttsEnded = false;
    musicMode = false;
    showState(STATE_READY);
    startListeningRequested = true;
  }

  // ---- Barge-in: stop talking, listen to the new question ----
  if (bargeInTriggered) {
    bargeInTriggered = false;
    if (isConnected && currentState == STATE_SPEAKING) {
      Serial.printf("[Barge-In] Interrupted (%s)\n", bargeReason ? "listening window" : "level");
      ttsEnded = false;
      musicMode = false;
      ignoreReply = false;
      xQueueReset(audioRxQueue);

      // keep only the last ~320 ms of mic audio (the start of your sentence)
      AudioPacket dropped;
      while (uxQueueMessagesWaiting(audioTxQueue) > BARGE_PREROLL_PACKETS) {
        xQueueReceive(audioTxQueue, &dropped, 0);
      }

      webSocket.sendTXT("{\"type\":\"interrupt\"}");
      streaming = false;
      loudReads = 0;                       // must hear real voice after this, or it was echo
      speechStartAt = millis() - 300;
      lastSpeechAt = millis();
      listenStartedAt = millis();
      speechDetected = true;
      showState(STATE_LISTENING);          // the speaker task silences the speaker at once
    }
  }

  // ---- Start listening ----
  if (isConnected && startListeningRequested &&
      currentState != STATE_SPEAKING && currentState != STATE_PROCESSING &&
      currentState != STATE_LISTENING) {
    startListeningRequested = false;
    streaming = false;
    speechDetected = false;
    loudReads = 0;
    xQueueReset(audioTxQueue);
    listenStartedAt = millis();
    showState(STATE_LISTENING);
    Serial.println("[Mic] Waiting for speech...");
  }

  // ---- Stream mic audio while you talk ----
  if (isConnected && currentState == STATE_LISTENING) {
    if (!streaming && speechDetected) {
      ignoreReply = false;
      webSocket.sendTXT("{\"type\":\"start_listening\"}");
      streaming = true;
      recordingStartedAt = millis();
      Serial.println("[Mic] Speech detected, streaming");
    }

    if (streaming) {
      flushTx(16);

      bool silenceEnd = (millis() - lastSpeechAt) > END_SILENCE_MS;
      bool tooLong = (millis() - recordingStartedAt) > MAX_RECORD_MS;
      if (isConnected && (silenceEnd || tooLong)) {
        flushTx(TX_QUEUE_LEN + 8);
        webSocket.loop();
        delay(25);
        webSocket.loop();
        unsigned long speechMs = lastSpeechAt > speechStartAt ? (lastSpeechAt - speechStartAt) : 0;
        bool tooShort = !tooLong && (speechMs < MIN_SPEECH_MS || loudReads < MIN_LOUD_READS);
        if (tooShort) {
          Serial.printf("[Mic] Not enough voice (loud=%d), ignored as noise\n", (int)loudReads);
          if (millis() - lastBargeAt < 4000) echoBump = true;   // false barge-in = our own echo
          ignoreReply = true;
          webSocket.sendTXT("{\"type\":\"interrupt\"}");
          streaming = false;
          speechDetected = false;
          xQueueReset(audioTxQueue);
          listenStartedAt = millis();
        } else {
          webSocket.sendTXT("{\"type\":\"stop_listening\"}");
          streaming = false;
          speechDetected = false;
          processingStartedAt = millis();
          showState(STATE_PROCESSING);
          Serial.printf("[Mic] End of speech (%lu ms, loud=%d), processing\n",
                        (unsigned long)speechMs, (int)loudReads);
        }
      }
    }
  }

#if DEBUG_LEVELS
  static unsigned long lastDbg = 0;
  if (now - lastDbg > 500 && (currentState == STATE_LISTENING || currentState == STATE_SPEAKING)) {
    lastDbg = now;
    Serial.printf("[Level] st=%d mic=%d max=%d noise=%d start=%d end=%d | play=%d peak=%d echo=%.2f bth=%d score=%d pause=%d | clip=%d speech=%d loud=%d\n",
                  (int)currentState, (int)micRmsDbg, (int)micMaxDbg, (int)noiseDbg, (int)startThDbg,
                  (int)endThDbg, (int)playRms, (int)playPeakDbg, (double)echoDbg, (int)bargeThDbg,
                  (int)bargeScoreDbg, (int)pauseHitsDbg, (int)clipDbg, (int)speechDetected, (int)loudReads);
    micMaxDbg = 0;
    clipDbg = 0;
  }
#endif

  static unsigned long lastAlive = 0;
  if (now - lastAlive > 5000) {
    lastAlive = now;
    Serial.printf("[Alive] heap=%u rssi=%d state=%d streaming=%d ws=%d\n",
                  (unsigned)ESP.getFreeHeap(), (int)WiFi.RSSI(), (int)currentState,
                  (int)streaming, (int)isConnected);
  }

  vTaskDelay(pdMS_TO_TICKS(1));
}
