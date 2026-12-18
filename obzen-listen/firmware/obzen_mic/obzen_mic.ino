// OBZEN Listen mic: an INMP441 on a Seeed Studio XIAO ESP32-C3, talking to the phone over Bluetooth LE only.
//
// No Wi-Fi and no button. The mic advertises as OBZEN-Mic-XXXX whenever its phone isn't connected. The phone pairs
// (Bluetooth LE Secure Connections, so everything after is encrypted), then writes "link <PAIR_CODE> <secret>" once,
// or "hello <secret>" on every later visit. Only a connection that proved the secret gets audio or may send "forget",
// which unlinks the mic and drops its pairings. Holding BOOT for 5 seconds does the same, for a board you can reach.
//
// Audio: 16 kHz, high-passed, IMA ADPCM at 4 bits a sample (64 kbit/s). Each notification carries 256 samples and the
// decoder state they start from, so a lost one costs 16 ms and never garbles the next.
#include <Arduino.h>
#include <BLE.h>
#include <ESP_I2S.h>
#include <Preferences.h>
#include <freertos/stream_buffer.h>
#include <atomic>

#if __has_include("config.h")
#include "config.h"
#else
#error "Copy config.example.h to config.h and set a pairing code."
#endif

constexpr int PIN_BCLK = 2;  // D0, INMP441 SCK
constexpr int PIN_WS = 3;    // D1, INMP441 WS
constexpr int PIN_DATA = 5;  // D3, INMP441 SD
constexpr int PIN_BOOT = 9;  // The XIAO's BOOT button
constexpr uint32_t SAMPLE_RATE = 16000;
constexpr size_t FRAME_SAMPLES = 512;                    // 32 ms, what the mic task reads at a time
constexpr size_t PACKET_SAMPLES = 256;                   // 16 ms a notification
constexpr size_t PACKET_BYTES = 4 + PACKET_SAMPLES / 2;  // seq, step index, predictor (int16 LE), then nibbles
constexpr uint16_t MIN_MTU = PACKET_BYTES + 3;
constexpr float HIGH_PASS_POLE = 0.969f;  // About 80 Hz at 16 kHz: removes DC and rumble
constexpr uint32_t PROVE_MS = 60000;      // A connection that hasn't proved the secret by then is dropped
constexpr uint32_t WRONG_CODE_WAIT_MS = 3000;
constexpr uint16_t NOBODY = 0xFFFF;
constexpr int MAX_CONNECTIONS = CONFIG_BT_NIMBLE_MAX_CONNECTIONS;
static_assert(MIC_SLOT < 2);
static_assert(MIC_SHIFT >= 8 && MIC_SHIFT <= 24);
static_assert(sizeof(PAIR_CODE) >= 5, "Use a pairing code of at least 4 characters");

// Must match the app.
static const BLEUUID SERVICE_UUID("4b267327-d476-9787-de48-5d96421d1fa0");
static const BLEUUID AUDIO_UUID("4b267327-d476-9787-de48-5d96421d1fa1");    // Notify: ADPCM packets
static const BLEUUID CONTROL_UUID("4b267327-d476-9787-de48-5d96421d1fa2");  // Write commands, notify replies

I2SClass mic;
Preferences store;
BLEServer server;
BLECharacteristic audio, control;
char micName[16];  // OBZEN-Mic-XXXX, from the chip's MAC
String token;      // The linked phone's secret, 32 hex characters
std::atomic<uint16_t> listener{NOBODY};  // The connection that proved the secret
// Every open connection. MTU and subscription can arrive before or after the secret, so they're kept for all, and a
// connection that never proves the secret can be dropped.
struct Visitor {
  uint16_t conn = NOBODY;
  uint32_t since = 0;
  uint16_t mtu = 23;
  bool subscribed = false;  // To audio
} visitors[MAX_CONNECTIONS];

// The mic task fills this; the loop sends from it. 1.5 s rides out radio stalls.
StreamBufferHandle_t audioQueue;
constexpr size_t FRAME_BYTES = FRAME_SAMPLES * sizeof(int16_t);
constexpr size_t QUEUE_BYTES = FRAME_BYTES * 47;
std::atomic<uint32_t> framesRead{0}, framesDropped{0}, packetsSent{0}, sendRetries{0}, clippedCount{0};
uint64_t squaredSum = 0;  // Only for the Serial report, so an occasional torn read doesn't matter

// Writes arrive on the Bluetooth task; the loop acts on them, so a restart or a reply never runs inside a callback.
struct Command {
  uint16_t conn;
  char text[64];
};
QueueHandle_t commands;

// ---- IMA ADPCM (the app's decoder mirrors this) ----
static const int16_t STEPS[89] = {7,     8,     9,     10,    11,    12,    13,    14,    16,    17,    19,    21,    23,    25,    28,
                                  31,    34,    37,    41,    45,    50,    55,    60,    66,    73,    80,    88,    97,    107,   118,
                                  130,   143,   157,   173,   190,   209,   230,   253,   279,   307,   337,   371,   408,   449,   494,
                                  544,   598,   658,   724,   796,   876,   963,   1060,  1166,  1282,  1411,  1552,  1707,  1878,  2066,
                                  2272,  2499,  2749,  3024,  3327,  3660,  4026,  4428,  4871,  5358,  5894,  6484,  7132,  7845,  8630,
                                  9493,  10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767};
static const int8_t INDEX_STEP[8] = {-1, -1, -1, -1, 2, 4, 6, 8};

struct Adpcm {
  int32_t predictor = 0;
  int8_t index = 0;

  uint8_t encode(int16_t sample) {
    const int step = STEPS[index];
    int diff = sample - predictor;
    uint8_t code = 0;
    if (diff < 0) {
      code = 8;
      diff = -diff;
    }
    int delta = step >> 3;
    if (diff >= step) {
      code |= 4;
      diff -= step;
      delta += step;
    }
    if (diff >= step >> 1) {
      code |= 2;
      diff -= step >> 1;
      delta += step >> 1;
    }
    if (diff >= step >> 2) {
      code |= 1;
      delta += step >> 2;
    }
    predictor = constrain(predictor + (code & 8 ? -delta : delta), -32768, 32767);
    index = constrain(index + INDEX_STEP[code & 7], 0, 88);
    return code;
  }
};

static void encodePacket(Adpcm &state, uint8_t seq, const int16_t *pcm, uint8_t *out) {
  out[0] = seq;
  out[1] = state.index;
  out[2] = uint16_t(state.predictor) & 0xFF;
  out[3] = uint16_t(state.predictor) >> 8;
  for (size_t i = 0; i < PACKET_SAMPLES; i += 2) {
    const uint8_t low = state.encode(pcm[i]);  // Separate statements: C++ doesn't say which side of | runs first
    out[4 + i / 2] = low | state.encode(pcm[i + 1]) << 4;
  }
}

// ---- Bluetooth ----
static Visitor *visitor(uint16_t conn) {
  for (Visitor &v : visitors)
    if (v.conn == conn) return &v;
  return nullptr;
}

static void reply(uint16_t conn, const String &text) {
  control.notify(conn, reinterpret_cast<const uint8_t *>(text.c_str()), text.length());
}

static bool isSecret(const char *s) {
  if (!s || strlen(s) != 32) return false;
  for (int i = 0; i < 32; i++)
    if (!isxdigit(s[i])) return false;
  return true;
}

static void becomeListener(uint16_t conn) {
  const uint16_t old = listener.exchange(conn);
  if (old != NOBODY && old != conn) server.disconnect(old);  // One phone at a time; the newest wins
  BLE.getAdvertising().stop();
  server.updateConnParams(conn, {12, 24, 0, 400});  // 15-30 ms, 4 s supervision timeout
  server.setDataLen(conn, 251, 2120);               // A whole notification per radio packet
  const Visitor *v = visitor(conn);
  Serial.printf("Phone connected (MTU %u)\n", v ? v->mtu : 0);
}

static void forgetEverything() {
  Serial.println("Forgetting the linked phone and all pairings");
  store.clear();
  BLE.getSecurity().deleteAllBonds();
  delay(300);
  ESP.restart();
}

static void handle(Command &cmd) {
  static uint32_t wrongCodeAt = 0;
  char *args = strchr(cmd.text, ' ');
  if (args) *args++ = 0;
  if (strcmp(cmd.text, "link") == 0 && args) {
    // ponytail: a 3 s wait after each wrong code makes guessing a 4-digit code take hours; use a longer code if that's too short.
    char *secret = strchr(args, ' ');
    if (secret) *secret++ = 0;
    if (wrongCodeAt && millis() - wrongCodeAt < WRONG_CODE_WAIT_MS) return reply(cmd.conn, "wait");
    if (strcmp(args, PAIR_CODE) != 0 || !isSecret(secret)) {
      wrongCodeAt = millis() | 1;
      Serial.println("Wrong pairing code");
      return reply(cmd.conn, "wrong-code");
    }
    token = secret;
    store.putString("token", token);
    Serial.println("Linked to a phone");
    reply(cmd.conn, String("linked ") + micName);
    becomeListener(cmd.conn);
  } else if (strcmp(cmd.text, "hello") == 0 && args) {
    if (token.length() != 32 || token != args) return reply(cmd.conn, "unlinked");
    reply(cmd.conn, String("ok ") + micName);
    becomeListener(cmd.conn);
  } else if (strcmp(cmd.text, "forget") == 0 && cmd.conn == listener) {
    reply(cmd.conn, "forgotten");
    delay(300);
    forgetEverything();
  }
}

static void startBluetooth() {
  if (!BLE.begin(micName)) {
    Serial.println("Bluetooth failed to start");
    while (true) delay(1000);
  }
  BLE.setMTU(247);
  BLESecurity security = BLE.getSecurity();
  security.setIOCapability(BLEIOCapability::NoInputNoOutput);  // "Just Works": the phone shows a one-tap Pair prompt
  security.setAuthenticationMode(true, false, true);           // Bond, no passkey, Secure Connections

  server = BLE.createServer();
  server.advertiseOnDisconnect(false);  // manageConnections decides
  server.onConnect([](BLEServer &, const BLEConnInfo &conn) {
    for (Visitor &v : visitors) {
      if (v.conn != NOBODY) continue;
      v = {conn.getHandle(), millis(), conn.getMTU(), false};
      break;
    }
  });
  server.onDisconnect([](BLEServer &, const BLEConnInfo &conn, uint8_t) {
    for (Visitor &v : visitors)
      if (v.conn == conn.getHandle()) v.conn = NOBODY;
    if (conn.getHandle() == listener) {
      listener = NOBODY;
      Serial.println("Phone disconnected");
    }
  });
  server.onMtuChanged([](BLEServer &, const BLEConnInfo &conn, uint16_t mtu) {
    if (Visitor *v = visitor(conn.getHandle())) v->mtu = mtu;
  });

  BLEService service = server.createService(SERVICE_UUID);
  // The library drops a characteristic whose permissions don't match its properties, so: notify-only gets None (only
  // the proven listener is ever sent audio), and write-only gets just WriteEncrypted.
  audio = service.createCharacteristic(AUDIO_UUID, BLEProperty::Notify, BLEPermission::None);
  audio.onSubscribe([](BLECharacteristic &, const BLEConnInfo &conn, uint16_t value) {
    if (Visitor *v = visitor(conn.getHandle())) v->subscribed = value & 1;
  });
  control = service.createCharacteristic(CONTROL_UUID, BLEProperty::Write | BLEProperty::Notify, BLEPermission::WriteEncrypted);
  if (!audio || !control) {
    Serial.println("Bluetooth characteristics failed to register");
    while (true) delay(1000);
  }
  control.onWrite([](BLECharacteristic &chr, const BLEConnInfo &conn) {
    Command cmd{conn.getHandle(), {}};
    size_t length = 0;
    const uint8_t *data = chr.getValue(&length);
    memcpy(cmd.text, data, min(length, sizeof cmd.text - 1));
    xQueueSend(commands, &cmd, 0);
  });
  server.start();

  BLEAdvertising advertising = BLE.getAdvertising();
  advertising.addServiceUUID(SERVICE_UUID);
  advertising.setScanResponse(true);  // Room for the name next to the 128-bit UUID
}

// Advertise whenever nobody is listening, and drop connections that never prove the secret, so a stranger can't keep
// the mic busy.
static void manageConnections() {
  static uint32_t lastCheck = 0;
  if (millis() - lastCheck < 1000) return;
  lastCheck = millis();
  BLEAdvertising advertising = BLE.getAdvertising();
  if (listener == NOBODY && !advertising.isAdvertising()) advertising.start();
  for (Visitor &v : visitors) {
    if (v.conn == NOBODY || v.conn == listener || millis() - v.since < PROVE_MS) continue;
    server.disconnect(v.conn);
    v.conn = NOBODY;
  }
}

static void checkButton() {
  static uint32_t downSince = 0;
  if (digitalRead(PIN_BOOT) == HIGH) {
    downSince = 0;
  } else if (!downSince) {
    downSince = millis() | 1;
  } else if (millis() - downSince >= 5000) {
    forgetEverything();
  }
}

// Runs on its own, above the loop's priority, so reading the mic never waits on the radio.
static void micTask(void *) {
  static int32_t stereo[FRAME_SAMPLES * 2];
  int16_t pcm[FRAME_SAMPLES];
  float previousInput = 0, previousOutput = 0;
  while (true) {
    if (mic.readBytes(reinterpret_cast<char *>(stereo), sizeof stereo) != sizeof stereo) continue;
    for (size_t i = 0; i < FRAME_SAMPLES; ++i) {
      // INMP441 sends 24 bits, left-justified in a 32-bit slot.
      const float input = (stereo[i * 2 + MIC_SLOT] & ~255) >> MIC_SHIFT;
      const float filtered = input - previousInput + HIGH_PASS_POLE * previousOutput;
      previousInput = input;
      previousOutput = filtered;
      const int32_t sample = constrain(static_cast<int32_t>(filtered), -32768, 32767);
      clippedCount += filtered < -32768 || filtered > 32767;
      squaredSum += sample * sample;
      pcm[i] = static_cast<int16_t>(sample);
    }
    ++framesRead;
    if (xStreamBufferSpacesAvailable(audioQueue) < FRAME_BYTES || xStreamBufferSend(audioQueue, pcm, FRAME_BYTES, 0) != FRAME_BYTES) ++framesDropped;
  }
}

// Sends what the mic task queued. A packet the radio can't take yet is kept and tried again, not dropped. With nobody
// listening the audio is let go.
static void sendAudio() {
  static Adpcm state;
  static uint8_t packet[PACKET_BYTES], seq = 0;
  static bool pending = false;
  const uint16_t to = listener;
  const Visitor *v = to == NOBODY ? nullptr : visitor(to);
  if (!v || !v->subscribed || v->mtu < MIN_MTU) {
    pending = false;
    xStreamBufferReset(audioQueue);  // So streaming starts from now, not from up to 1.5 s ago
    return;
  }
  while (true) {
    if (!pending) {
      int16_t pcm[PACKET_SAMPLES];
      if (xStreamBufferBytesAvailable(audioQueue) < sizeof pcm) return;
      xStreamBufferReceive(audioQueue, pcm, sizeof pcm, 0);
      encodePacket(state, seq++, pcm, packet);
      pending = true;
    }
    if (!audio.notify(to, packet, PACKET_BYTES)) {
      ++sendRetries;
      return;  // Radio buffers full: try again next loop
    }
    pending = false;
    ++packetsSent;
  }
}

// Every 2 s on Serial Monitor: how loud the mic is, and whether audio is keeping up (read ~62, sent ~125, dropped 0).
static void report() {
  static uint32_t lastReport = 0;
  if (millis() - lastReport < 2000) return;
  lastReport = millis();
  const uint32_t read = framesRead, sent = packetsSent, dropped = framesDropped, retries = sendRetries, clipped = clippedCount;
  const double rms = read ? sqrt(squaredSum / double(read * FRAME_SAMPLES)) : 0;
  framesRead = 0;
  packetsSent = 0;
  framesDropped = 0;
  sendRetries = 0;
  clippedCount = 0;
  squaredSum = 0;
  Serial.printf("Mic RMS %.0f (quiet room ~180, speech 500+), clipped %.2f%%, frames read %u dropped %u, packets sent %u retried %u, %s\n", rms,
                read ? 100.0 * clipped / (read * FRAME_SAMPLES) : 0.0, (unsigned)read, (unsigned)dropped, (unsigned)sent, (unsigned)retries,
                listener != NOBODY ? (visitor(listener) && visitor(listener)->subscribed ? "phone listening" : "phone connected, not subscribed") : token.length() == 32 ? "waiting for its phone" : "not linked yet");
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_BOOT, INPUT_PULLUP);
  pinMode(PIN_DATA, INPUT_PULLDOWN);
  const uint64_t mac = ESP.getEfuseMac();
  snprintf(micName, sizeof micName, "OBZEN-Mic-%02X%02X", uint8_t(mac >> 32), uint8_t(mac >> 40));

  mic.setPins(PIN_BCLK, PIN_WS, -1, PIN_DATA);
  mic.setTimeout(80);
  if (!mic.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO)) {
    Serial.println("I2S initialization failed. Check the microphone wiring");
    while (true) delay(1000);
  }
  audioQueue = xStreamBufferCreate(QUEUE_BYTES, FRAME_BYTES);
  commands = xQueueCreate(4, sizeof(Command));
  xTaskCreate(micTask, "mic", 4096, nullptr, 5, nullptr);

  store.begin("obzen");
  token = store.getString("token", "");
  startBluetooth();
  Serial.printf("%s: %s\n", micName, token.length() == 32 ? "waiting for its phone" : "not linked. Open the app to set it up");
}

void loop() {
  checkButton();
  Command cmd;
  while (xQueueReceive(commands, &cmd, 0)) handle(cmd);
  manageConnections();
  sendAudio();
  report();
  delay(2);  // The mic task paces the audio; this just keeps the loop from spinning
}
