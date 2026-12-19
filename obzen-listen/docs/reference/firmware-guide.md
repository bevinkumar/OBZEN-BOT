# Mic firmware guide

`firmware/obzen_mic/obzen_mic.ino` runs on a Seeed Studio XIAO ESP32-C3 with an INMP441 microphone. It has no Wi-Fi and no button to press in normal use. It advertises over Bluetooth LE until its linked phone connects, then streams 16 kHz audio as IMA ADPCM. Wiring and the antenna note are in `README.md` (Part 5).

## Structure

| Path | What it holds |
|---|---|
| `firmware/obzen_mic/obzen_mic.ino` | The whole sketch: pins, ADPCM encoder, Bluetooth service, command handler, mic task, sender, Serial report |
| `firmware/obzen_mic/config.example.h` | Template for the per-build settings |
| `firmware/obzen_mic/config.h` | Your copy with the real pairing code (ignored by Git, required to compile) |
| `firmware/obzen_mic.zip` | An older snapshot of the sketch. Don't build from it. |

Inside the sketch:

| Part | Function | Runs |
|---|---|---|
| Microphone | `micTask` | Its own FreeRTOS task, priority 5: reads 512 samples, filters, queues |
| Bluetooth setup | `startBluetooth` | Once, from `setup()` |
| Commands | `control.onWrite` → `handle` | Written on the Bluetooth task, handled in `loop()` |
| Connections | `manageConnections` | Every second: advertise when nobody listens, drop unproven connections after 60 s |
| Audio out | `sendAudio`, `encodePacket` | Every loop, to the proven, subscribed listener only |
| Reset | `checkButton`, `forgetEverything` | BOOT held 5 s, or the `forget` command |
| Diagnostics | `report` | Every 2 s on Serial |

## Run and build

Follow Part 2, *Mic firmware*: board package esp32 4.0.0, copy `config.example.h` to `config.h`, board **XIAO_ESP32C3**, upload, then open Serial Monitor at 115200 baud.

## Configuration

| Constant | File | Default | Meaning |
|---|---|---|---|
| `PAIR_CODE` | `config.h` | `1234` in the example | Code the app asks for when linking. Case-sensitive, at least 4 characters. Keep it to ASCII without spaces so `link <code> <token>` fits in 63 bytes. |
| `MIC_SLOT` | `config.h` | `0` | 0 when INMP441 L/R is on GND, 1 when on 3V3 |
| `MIC_SHIFT` | `config.h` | `15` | Gain: 16 = unity, 15 = 2×, 14 = 4×. Raise it if the report shows clipping. |
| Pins | `obzen_mic.ino` | BCLK GPIO2 (D0), WS GPIO3 (D1), DATA GPIO5 (D3), BOOT GPIO9 | Must match the wiring |

## Reading the Serial report

```text
Mic RMS 640 (quiet room ~180, speech 500+), clipped 0.00%, frames read 62 dropped 0, packets sent 125 retried 3, phone listening
```

| Field | Healthy | If not |
|---|---|---|
| `frames read` | about 62 per report | Wiring or I²S problem |
| `packets sent` | about 125 while a phone listens | Check the status word, the MTU and the distance |
| `dropped` | 0 | The radio can't keep up: move the phone closer, attach the antenna |
| `retried` | small | Normal: the packet is sent again, not lost |
| `clipped` | 0.00% | Raise `MIC_SHIFT` by one |
| status | `phone listening` | `phone connected, not subscribed`, `waiting for its phone` or `not linked yet` |

## How it connects

Only to the linked phone, over the GATT service `4b267327-d476-9787-de48-5d96421d1fa0`. The control characteristic (`…1fa2`) takes encrypted `link`, `hello` and `forget` writes; the audio characteristic (`…1fa1`) sends 132-byte notifications. Full contract: Part 6, *Mic Bluetooth LE contract*.
