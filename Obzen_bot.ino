void setup() {
  // put your setup code here, to run once:

}

void loop() {#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClient.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <driver/i2s.h>

// ==================== CONFIGURATION ====================
const char* WIFI_SSID = "Airtel_OBZEN-TECHNOLABS";
const char* WIFI_PASSWORD = "Obzen@2026";
const char* SERVER_HOST = "192.168.1.185";
const uint16_t SERVER_PORT = 8765;

// ==================== PIN DEFINITIONS ====================
#define OLED_SDA 6       // XIAO D4 = GPIO6
#define OLED_SCL 7       // XIAO D5 = GPIO7
#define OLED_ADDR 0x3C
#define SCREEN_WIDTH 128
#define SCREEN_HEIGHT 64

#define I2S_BCLK 2       // XIAO D0 = GPIO2
#define I2S_LRCLK 3      // XIAO D1 = GPIO3
#define I2S_SPK_DIN 4    // XIAO D2 = GPIO4 -> MAX98357A DIN
#define I2S_MIC_SD 5     // XIAO D3 = GPIO5 -> INMP441 SD

#define SAMPLE_RATE 16000
#define DMA_BUF_COUNT 8
#define DMA_BUF_LEN 256
#define RECORD_SECONDS 6
#define INTERRUPT_BTN_PIN 21   // XIAO D6 = GPIO21 (wired between D6 and GND)

// Voice loudness threshold to interrupt AI while it is speaking (after 4x boost)
#define BARGE_IN_THRESHOLD 24000

// ==================== AUDIO PACKET ====================
struct AudioPacket {
  uint16_t len;
  uint8_t data[DMA_BUF_LEN * 2];
};

// ==================== GLOBAL OBJECTS ====================
Adafruit_SSD1306 display(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, -1);
WebSocketsClient webSocket;

QueueHandle_t audioTxQueue = NULL;
QueueHandle_t audioRxQueue = NULL;

volatile bool isRecording = false;
volatile bool isConnected = false;
volatile bool startListeningRequested = false;
volatile bool bargeInTriggered = false;
bool oledAvailable = false;
bool textUpdated = false;
unsigned long recordingStartedAt = 0;
unsigned long processingStartedAt = 0;
unsigned long speakingStartedAt = 0;

String lastUserText = "";
String lastAiText = "";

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

// ==================== OLED HELPERS ====================
void updateDisplay(const char* line1, const char* line2 = "", const char* line3 = "") {
  if (!oledAvailable) return;
  display.clearDisplay();
  display.setTextSize(1);
  display.setTextColor(SSD1306_WHITE);
  display.setTextWrap(true);
  display.setCursor(0, 0);
  display.println(line1);
  if (strlen(line2) > 0) display.println(line2);
  if (strlen(line3) > 0) display.println(line3);
  display.display();
}

void showState(DeviceState state) {
  currentState = state;
}

void renderState(bool force = false) {
  DeviceState state = currentState;
  if (!force && !textUpdated && state == lastDisplayedState) return;
  lastDisplayedState = state;
  textUpdated = false;

  switch (state) {
    case STATE_BOOTING:
      updateDisplay("Booting...", "Initializing");
      break;
    case STATE_CONNECTING_WIFI:
      updateDisplay("WiFi", "Connecting...");
      break;
    case STATE_CONNECTING_SERVER:
      updateDisplay("Server", "Connecting...", SERVER_HOST);
      break;
    case STATE_READY:
      if (lastAiText.length() > 0) {
        updateDisplay(("You: " + lastUserText).c_str(), ("AI: " + lastAiText).c_str());
      } else {
        updateDisplay("Ready", "Listening soon");
      }
      break;
    case STATE_LISTENING:
      updateDisplay("Listening...", "Speak now");
      break;
    case STATE_PROCESSING:
      if (lastUserText.length() > 0) {
        updateDisplay("You said:", lastUserText.c_str(), "Thinking...");
      } else {
        updateDisplay("Processing...", "Transcribing...");
      }
      break;
    case STATE_SPEAKING:
      updateDisplay(("You: " + lastUserText).c_str(), ("AI: " + lastAiText).c_str());
      break;
    case STATE_ERROR:
      updateDisplay("Error!", "Check Serial");
      break;
  }
}

// ==================== I2S SETUP ====================
void setupI2S() {
  i2s_config_t cfg = {};
  cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX | I2S_MODE_TX);
  cfg.sample_rate = SAMPLE_RATE;
  cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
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
// ==================== MICROPHONE TASK ====================
void micTask(void* param) {
  int16_t* stereo = (int16_t*)malloc(DMA_BUF_LEN * 2 * sizeof(int16_t));
  if (stereo == NULL) {
    vTaskDelete(NULL);
    return;
  }

  while (true) {
    size_t bytesRead = 0;
    esp_err_t err = i2s_read(
      I2S_NUM_0,
      stereo,
      DMA_BUF_LEN * 2 * sizeof(int16_t),
      &bytesRead,
      portMAX_DELAY
    );

    if (err != ESP_OK || bytesRead < 4 || !isConnected) {
      continue;
    }

    // Only record when actively listening (button handles interruptions now)
    if (!isRecording || currentState == STATE_SPEAKING) {
      continue;
    }

    size_t frames = bytesRead / (2 * sizeof(int16_t));
    if (frames > DMA_BUF_LEN) frames = DMA_BUF_LEN;

    AudioPacket packet;
    packet.len = frames * sizeof(int16_t);

    for (size_t i = 0; i < frames; i++) {
      // Pick active channel (Left or Right)
      int32_t raw = (stereo[i * 2] != 0) ? stereo[i * 2] : stereo[i * 2 + 1];

      // Apply 4x mic gain boost and clamp to 16-bit limits
      raw = raw * 4;
      if (raw > 32767) raw = 32767;
      if (raw < -32768) raw = -32768;

      int16_t sample = (int16_t)raw;
      memcpy(&packet.data[i * sizeof(int16_t)], &sample, sizeof(sample));
    }

    if (xQueueSend(audioTxQueue, &packet, 0) != pdTRUE) {
      AudioPacket dummy;
      xQueueReceive(audioTxQueue, &dummy, 0);
      xQueueSend(audioTxQueue, &packet, 0);
    }
  }
}

// ==================== SPEAKER TASK ====================
// ==================== SPEAKER TASK ====================
void speakerTask(void* param) {
  int16_t* stereo = (int16_t*)malloc(DMA_BUF_LEN * 2 * sizeof(int16_t));
  if (stereo == NULL) {
    vTaskDelete(NULL);
    return;
  }

  AudioPacket packet;
  bool playbackStarted = false;

  while (true) {
    if (currentState != STATE_SPEAKING) {
      if (playbackStarted) {
        i2s_zero_dma_buffer(I2S_NUM_0);
        playbackStarted = false;
      }
      vTaskDelay(pdMS_TO_TICKS(10));
      continue;
    }

    // Wait for 12 packets (~190ms) to cushion Wi-Fi jitter before starting
    if (!playbackStarted) {
      if (uxQueueMessagesWaiting(audioRxQueue) < 12) {
        vTaskDelay(pdMS_TO_TICKS(5));
        continue;
      }
      playbackStarted = true;
    }

    if (xQueueReceive(audioRxQueue, &packet, pdMS_TO_TICKS(60)) == pdTRUE) {
      if (packet.len == 0) continue;

      size_t frames = packet.len / sizeof(int16_t);
      if (frames > DMA_BUF_LEN) frames = DMA_BUF_LEN;

      for (size_t i = 0; i < frames; i++) {
        int16_t sample;
        memcpy(&sample, &packet.data[i * sizeof(int16_t)], sizeof(sample));
        stereo[i * 2] = sample;
        stereo[i * 2 + 1] = sample;
      }

      size_t bytesWritten = 0;
      i2s_write(
        I2S_NUM_0,
        stereo,
        frames * 2 * sizeof(int16_t),
        &bytesWritten,
        portMAX_DELAY
      );
    }
  }
}

// ==================== WEBSOCKET EVENTS ====================
void webSocketEvent(WStype_t type, uint8_t* payload, size_t length) {
  switch (type) {
    case WStype_DISCONNECTED: {
      isConnected = false;
      isRecording = false;
      startListeningRequested = false;
      showState(STATE_CONNECTING_SERVER);
      Serial.println("[WS] Disconnected");
      break;
    }

    case WStype_CONNECTED: {
      isConnected = true;
      showState(STATE_READY);
      Serial.println("[WS] Connected to server");

      StaticJsonDocument<200> doc;
      doc["type"] = "hello";
      doc["device"] = "xiao_esp32c3";
      doc["sample_rate"] = SAMPLE_RATE;

      String msg;
      serializeJson(doc, msg);
      webSocket.sendTXT(msg);

      startListeningRequested = true;
      break;
    }

    case WStype_TEXT: {
      StaticJsonDocument<1024> doc;
      DeserializationError err = deserializeJson(doc, payload, length);
      if (err) break;

      const char* msgType = doc["type"] | "";

      if (strcmp(msgType, "start_listening") == 0) {
        isRecording = true;
        recordingStartedAt = millis();
        showState(STATE_LISTENING);
      } else if (strcmp(msgType, "stop_listening") == 0) {
        isRecording = false;
        processingStartedAt = millis();
        showState(STATE_PROCESSING);
      } else if (strcmp(msgType, "stt_start") == 0) {
        lastUserText = "";
        lastAiText = "";
        processingStartedAt = millis();
        showState(STATE_PROCESSING);
      } else if (strcmp(msgType, "stt_result") == 0) {
        lastUserText = String((const char*)(doc["text"] | ""));
        Serial.printf("[STT] You said: %s\n", lastUserText.c_str());
        textUpdated = true;
        processingStartedAt = millis();
        showState(STATE_PROCESSING);
      } else if (strcmp(msgType, "llm_result") == 0) {
        lastAiText = String((const char*)(doc["text"] | ""));
        Serial.printf("[AI] Reply: %s\n", lastAiText.c_str());
        textUpdated = true;
        if (currentState != STATE_SPEAKING) {
        speakingStartedAt = millis();
}
showState(STATE_SPEAKING);
} else if (strcmp(msgType, "tts_start") == 0) {
isRecording = false;
speakingStartedAt = millis();
showState(STATE_SPEAKING);
} else if (strcmp(msgType, "tts_end") == 0) {
if (currentState == STATE_SPEAKING) {
showState(STATE_READY);
startListeningRequested = true;
}
} else if (strcmp(msgType, "error") == 0) {
const char* errorMsg = doc["message"] | "Unknown error";
Serial.printf("[WS] Server error: %s\n", errorMsg);
isRecording = false;
showState(STATE_READY);
startListeningRequested = true;
}
break;
}
case WStype_BIN: {
if (currentState != STATE_SPEAKING) {
break;
}
size_t offset = 0;
while (offset < length) {
size_t remaining = length - offset;
size_t chunkLen = remaining > sizeof(AudioPacket::data) ? sizeof(AudioPacket::data) : remaining;
AudioPacket packet;
packet.len = chunkLen;
memcpy(packet.data, payload + offset, chunkLen);
if (xQueueSend(audioRxQueue, &packet, pdMS_TO_TICKS(10)) != pdTRUE) {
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
// ==================== WIFI SETUP ====================
bool connectWiFi() {
WiFi.disconnect(true);
delay(200);
WiFi.mode(WIFI_STA);
Serial.println("\n[WiFi] Scanning available networks...");
int n = WiFi.scanNetworks();
for (int i = 0; i < n; i++) {
Serial.printf("  %d: '%s' (RSSI: %d dBm, Ch: %d)\n",
i + 1, WiFi.SSID(i).c_str(), WiFi.RSSI(i), WiFi.channel(i));
}
WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
WiFi.setTxPower(WIFI_POWER_19_5dBm);
showState(STATE_CONNECTING_WIFI);
renderState(true);
int attempts = 0;
while (WiFi.status() != WL_CONNECTED && attempts < 30) {
delay(500);
Serial.print(".");
attempts++;
}
if (WiFi.status() == WL_CONNECTED) {
Serial.printf("\n[WiFi] Connected! IP: %s\n", WiFi.localIP().toString().c_str());
return true;
}
Serial.println("\n[WiFi] Failed to connect");
showState(STATE_ERROR);
renderState(true);
return false;
}
// ==================== SETUP ====================
void setup() {
Serial.begin(115200);
pinMode(INTERRUPT_BTN_PIN, INPUT_PULLUP);
delay(1000);
Serial.println("\n=== XIAO ESP32-C3 AI Assistant ===");
Wire.begin(OLED_SDA, OLED_SCL);
Wire.setClock(100000);
if (!display.begin(SSD1306_SWITCHCAPVCC, OLED_ADDR)) {
Serial.println("[OLED] Failed to initialize!");
} else {
oledAvailable = true;
showState(STATE_BOOTING);
renderState(true);
}
Serial.println("[I2S] Initializing shared microphone and speaker...");
setupI2S();
audioTxQueue = xQueueCreate(32, sizeof(AudioPacket));
audioRxQueue = xQueueCreate(64, sizeof(AudioPacket));
if (audioTxQueue == NULL || audioRxQueue == NULL) {
Serial.println("[Error] Failed to create audio queues");
showState(STATE_ERROR);
renderState(true);
return;
}
xTaskCreate(micTask, "micTask", 4096, NULL, 2, NULL);
xTaskCreate(speakerTask, "speakerTask", 4096, NULL, 2, NULL);
if (!connectWiFi()) {
return;
}
showState(STATE_CONNECTING_SERVER);
renderState(true);
webSocket.begin(SERVER_HOST, SERVER_PORT, "/");
webSocket.onEvent(webSocketEvent);
webSocket.setReconnectInterval(5000);
//webSocket.enableHeartbeat(30000, 15000, 3);
Serial.println("[System] Ready!");
}
// ==================== MAIN LOOP ====================
// ==================== MAIN LOOP ====================
void loop() {
  webSocket.loop();
  renderState();
    // Physical button press: stop AI speaking/song immediately and start listening
  static unsigned long lastBtnPress = 0;
  if (digitalRead(INTERRUPT_BTN_PIN) == LOW && (millis() - lastBtnPress > 250)) {
    lastBtnPress = millis();
    if (currentState == STATE_SPEAKING || currentState == STATE_PROCESSING) {
      bargeInTriggered = true;
    }
  }
  // Safety timeout: if server takes >10s or drops a packet, recover and listen again
  if (currentState == STATE_PROCESSING && (millis() - processingStartedAt > 10000UL)) {
    Serial.println("[Timeout] Server did not respond in 10s, resetting to listen...");
    showState(STATE_READY);
    startListeningRequested = true;
  }

  // Handle user interruption (barge-in) immediately
  if (bargeInTriggered) {
    bargeInTriggered = false;
    Serial.println("[Barge-In] Interrupted AI! Listening immediately...");

    xQueueReset(audioRxQueue);
    xQueueReset(audioTxQueue);

    webSocket.sendTXT("{\"type\":\"interrupt\"}");
    delay(20);
    webSocket.sendTXT("{\"type\":\"start_listening\"}");

    isRecording = true;
    recordingStartedAt = millis();
    showState(STATE_LISTENING);
    Serial.println("[Mic] Listening started (barge-in)");
  }

  if (isConnected && startListeningRequested && !isRecording &&
      currentState != STATE_SPEAKING && currentState != STATE_PROCESSING) {
    startListeningRequested = false;

    xQueueReset(audioTxQueue);
    webSocket.sendTXT("{\"type\":\"start_listening\"}");
    isRecording = true;
    recordingStartedAt = millis();
    showState(STATE_LISTENING);
    Serial.println("[Mic] Listening started");
  }

  if (isRecording && isConnected) {
    static uint8_t batchBuf[2048];
    static size_t batchLen = 0;
    AudioPacket packet;

    while (batchLen + sizeof(AudioPacket::data) <= sizeof(batchBuf) &&
           xQueueReceive(audioTxQueue, &packet, 0) == pdTRUE) {
      memcpy(batchBuf + batchLen, packet.data, packet.len);
      batchLen += packet.len;
    }

    if (batchLen >= 2048) {
      webSocket.sendBIN(batchBuf, batchLen);
      batchLen = 0;
    }

    if (millis() - recordingStartedAt >= (unsigned long)RECORD_SECONDS * 1000UL) {
      isRecording = false;
      if (batchLen > 0) {
        webSocket.sendBIN(batchBuf, batchLen);
        batchLen = 0;
      }
      while (xQueueReceive(audioTxQueue, &packet, 0) == pdTRUE) {
        webSocket.sendBIN(packet.data, packet.len);
        webSocket.loop();
      }
      webSocket.sendTXT("{\"type\":\"stop_listening\"}");
      webSocket.loop();
      processingStartedAt = millis();
      showState(STATE_PROCESSING);
      Serial.println("[Mic] Listening stopped, processing started");
    }
  }

  vTaskDelay(pdMS_TO_TICKS(1));
}

  // put your main code here, to run repeatedly:

}
