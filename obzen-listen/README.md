# OBZEN Listen

See the [documentation libraries](docs/README.md) for product guides, engineering references and PDF exports.

Live captions on a phone from a microphone anywhere in the room. The mic is a Seeed Studio XIAO ESP32-C3 with an INMP441. It talks to the linked phone over Bluetooth LE only: no Wi-Fi, no router, no internet. The phone does all the speech recognition, offline, for free.

```text
INMP441 ─I²S─► XIAO ESP32-C3 ─Bluetooth LE (encrypted, 16 kHz IMA ADPCM, 64 kbit/s)─► phone
                                     raw ─► GTCRN denoiser ─► Silero VAD   (is someone speaking?)
                                      └──► FastConformer streaming ASR ─► punctuation ─► captions
```

## Wiring

| INMP441 | XIAO ESP32-C3 |
| --- | --- |
| VDD | 3V3 |
| GND | GND |
| SCK | D0 (GPIO2) |
| WS | D1 (GPIO3) |
| SD | D3 (GPIO5) |
| L/R | GND (left slot) |

**Plug in the antenna.** The XIAO ESP32-C3 has no antenna on the board: snap the flat antenna from its box onto the small round connector beside the buttons. Bluetooth uses the same radio and antenna. Without it the mic can barely send, so audio stalls and the app keeps reconnecting. (On Wi-Fi the signal went from −61 dBm to −20 dBm once it was attached.)

## Firmware

1. In Arduino IDE, install the board package **esp32 by Espressif Systems** 4.0.0. BLE, ESP_I2S and Preferences come with it; no other libraries are needed.
2. In `firmware/obzen_mic`, copy `config.example.h` to `config.h`. Set `PAIR_CODE`, the code the app asks for when it first links. The default is `1234`.
3. Select **Tools → Board → XIAO_ESP32C3**. The sketch is 0.7 MB, so the default partition scheme fits; **Huge APP** works too.
4. Upload. Serial Monitor at 115200 shows the mic's state and, every 2 seconds, its level and whether audio keeps up:

   ```text
   Mic RMS 640 (quiet room ~180, speech 500+), clipped 0.00%, frames read 62 dropped 0, packets sent 125 retried 3, phone connected
   ```

   `retried` is normal: a packet the radio couldn't take yet is sent again, not lost. `dropped` above 0 means the link can't keep up, usually because the phone is too far away. If `clipped` is often above 0, raise `MIC_SHIFT` by one. If speech barely changes the RMS, lower it by one. Each step halves or doubles the gain.

The board has no reachable button and needs none. It advertises as `OBZEN-Mic-XXXX` whenever its phone isn't connected:

- **Setup:** the app lists the mics it hears, you pick one, Android asks once to pair (Bluetooth LE Secure Connections, so everything after is encrypted), and the app sends the pairing code plus a secret it keeps. Only a phone holding that secret gets audio.
- **Listening:** the app connects, proves the secret, and the mic stops advertising until it disconnects. A connection that doesn't prove the secret within a minute is dropped, so a stranger can't keep the mic busy.
- **Another phone:** linking with the pairing code replaces the old phone. After a wrong code the mic ignores further tries for 3 seconds.
- **Forget this mic in the app:** the mic unlinks, drops its pairings, and waits to be set up again.

On a bare board you can also hold BOOT for 5 seconds to forget everything.

## App

Flutter, Android first. From this folder:

```powershell
python download_models.py          # About 145 MB of models into app/assets/models, once
cd app
flutter build apk --release --target-platform android-arm64 --split-per-abi
```

Install `app/build/app/outputs/flutter-apk/app-arm64-v8a-release.apk`. The first time, tap **Set up my mic**, choose your mic from the list of mics nearby, enter the pairing code and tap **Pair** when Android asks. After that the app opens straight to the transcript and starts listening. It keeps listening, reconnecting by itself after drops, until you tap stop or leave the app. The screen stays on while it listens.

To try the screens without hardware, build with `--dart-define=DEMO=true`. The pretend mic links with code `1234` and streams silence.

`flutter test` checks the text tidying and the ADPCM decoder. To push real speech through the whole pipeline on Windows, pass a folder of 16 kHz mono WAVs and a `trans.txt`, as in `test/pipeline_test.dart`:

```powershell
flutter test --dart-define=CLIPS=C:\path\to\clips
```

## Indian languages

**Mic settings** → **Language** offers English (built in), Hindi, Telugu, Tamil, Kannada, Malayalam and **Auto-detect**. Picking an Indian language downloads its model once, about 72 MB, and after that it works offline. These are [SPRINGLab](https://huggingface.co/SPRINGLab)'s streaming Zipformer models (IIT Madras, CC BY 4.0, gated on Hugging Face). They were converted for sherpa-onnx and are served from the `models-indic-v1` release of this repo (`modelRelease` in `app/lib/language.dart`), as `<code>-asr-encoder.int8.onnx`, `-decoder`, `-joiner` and `-tokens.txt`.

The English punctuation model doesn't apply, so lines end at pauses without punctuation. English words often come out in Latin script ("gap year", "call").

Measured by streaming FLEURS test clips in 32 ms pieces, as the app does:

| | Hindi | Telugu | Tamil | Kannada | Malayalam |
| --- | --- | --- | --- | --- | --- |
| Character error rate | 22.8% | 20.8% | 15.3% | 22.0% | 17.4% |
| Word error rate | 30.0% | 40.2% | 40.5% | 66.0% | 49.9% |

**Auto-detect** (top of the Language list) downloads all five, about 360 MB. When listening starts, it holds the audio while all five recognisers transcribe the first 8 seconds of speech. The recogniser most sure of its words, by mean token log-probability, wins. These models write English words in Latin letters, so a winner whose text is more than 30% Latin means English. The held audio is then transcribed in that language, so nothing said meanwhile is lost. The detected language shows beside the mic's name, and tapping it corrects the language for that session.

The language can change mid-session too. All five recognisers stay loaded. After each line of 2 s or more, the app checks how sure the current model was. Below a per-language threshold (`SpeechPipeline.switchBelow`), every model transcribes the line again. It switches only if the winner is sure by its own threshold, and that line is then rewritten in the new language. On FLEURS, those thresholds flag 90–98% of whole lines in another language and 0–4% of lines in the model's own language. On 3-second lines, up to a quarter of a model's own lines get flagged, but that only costs a re-check. In 7 test sessions (te→en, en→hi, hi→ta, ml→kn, ta→te, plus two that stayed in one language), every change was followed and the steady sessions never switched. A switch happens only at a pause, so a language change in the middle of a sentence isn't followed until the next line. On FLEURS it picked the right language 85% of the time over 120 clips, and 34 of 36 on clips it hadn't been tuned on. For those first seconds the phone runs five recognisers at once, so captions can start late. Whisper's language ID was also tried and couldn't tell these languages apart.

Word error looks worse than it reads, because one wrong suffix fails a whole word and these languages build long words. Words show up about half a second after they're spoken. Converting a model again:

```powershell
# torch 2.5.1, k2 and icefall; the .pt is SPRINGLab's jit_script_chunk_32_left_128.pt
python spring_to_ckpt.py <lang>\jit_script_chunk_32_left_128.pt <lang>\exp   # rebuilds epoch-99.pt
cd icefall\egs\librispeech\ASR
python zipformer/export-onnx-streaming.py --tokens <lang>\tokens.txt --use-averaged-model 0 --epoch 99 --avg 1 --exp-dir <lang>\exp --causal 1 --chunk-size 32 --left-context-frames 128
```

To test one through the app's pipeline: `flutter test --dart-define=ASR=<folder with asr-encoder.int8.onnx etc> --dart-define=CLIPS=<FLEURS folder with trans.tsv>`. For auto-detect: `flutter test --dart-define=DETECT=<folder with app-<code> model folders and <code> clip folders>`.

## Why these models

Measured on conversational sentences, with and without added room noise, using sherpa-onnx 2.0.4, which the app also uses:

| Model | Size | WER, clean | WER, noisy | CPU (RTF) |
| --- | --- | --- | --- | --- |
| Zipformer EN 2023-06-26 (the previous app) | 70 MB | 15.3% | 18.6% | 0.07 |
| **NeMo FastConformer streaming, 480 ms (this app)** | 137 MB | **4.7%** | **4.7%** | 0.09 |
| Same, 80 ms chunks | 137 MB | 4.8% | 11.6% | 0.23 |

- The Zipformer was trained only on LibriSpeech audiobooks. FastConformer was trained on about 24k hours of mixed speech, so it handles everyday phrases ("pizza", "tomorrow", "Bangalore") that the Zipformer misheard.
- NVIDIA's newer Nemotron 0.6B streaming model is stronger again, but its encoder alone is 623 MB, too big to ship and run on mid-range phones.
- **The denoiser feeds only the voice detector.** Feeding GTCRN's output to the recogniser raised the word error rate from 4.7% to 8.5%. Detecting voice on the denoised copy keeps fans and hums from producing text, while the recogniser hears the untouched audio.
- Cloud APIs are more accurate still, but none is free in an ongoing way. Deepgram and AssemblyAI give one-time credits. They would also need internet on the phone and an API key inside the app.

Model sources: [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), [FastConformer streaming](https://huggingface.co/nvidia/stt_en_fastconformer_hybrid_large_streaming_multi), [Silero VAD](https://github.com/snakers4/silero-vad), [GTCRN](https://github.com/Xiaobin-Rong/gtcrn), [online punctuation](https://k2-fsa.github.io/sherpa/onnx/punctuation/index.html).

## Limits

- One phone at a time, within Bluetooth range: about 10 m indoors, less through walls.
- Pairing is "Just Works", which can't stop someone intercepting the very first pairing from close by. After that the link is encrypted. Anyone who knows the pairing code can take the mic over, so pick your own code if that matters.
- Audio is 4-bit ADPCM to fit Bluetooth LE. On test sentences the word error rate stayed at 5.1% in noise, the same as raw audio. On clean audio it went from 2.6% to 5.1%, which is one more misheard word in 40.
- If the linked phone is lost, set the mic up from a new phone with the pairing code.
- iOS hasn't been tested yet.
- One language at a time: a fixed choice in **Mic settings** → **Language**, or Auto-detect, which follows a change only at a pause. A single mic hears everyone in range, so a nearby TV can be transcribed too. Raise `SpeechPipeline.vadThreshold` if that matters.
