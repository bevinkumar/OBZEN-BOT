# Architecture and hosting

OBZEN Listen shows live captions on an Android phone for speech picked up by a small microphone anywhere in the room. It has two parts that talk only to each other, over Bluetooth Low Energy (BLE):

- **The OBZEN mic**: a Seeed Studio XIAO ESP32-C3 with an INMP441 microphone, running `firmware/obzen_mic/obzen_mic.ino`.
- **The OBZEN Listen app**: a Flutter app in `app/` that recognises speech on the phone with sherpa-onnx.

There is no server, no database, no account and no cloud speech service. Nothing sits between the mic and the phone. The only network traffic is model files: English models are bundled into the APK at build time, and each Indian-language model is downloaded once from GitHub Releases when it is first picked.

In this document, paths are relative to the `obzen-listen` folder of the repository.

## Where everything is

![Context: the mic, the phone, the model hosts and the developer machine](../diagrams/context.svg)

| What | Where it runs or lives | Set in |
|---|---|---|
| Speech recognition, captions, settings | On the phone, inside the app | `app/lib/` |
| Audio capture and encoding | On the mic (ESP32-C3) | `firmware/obzen_mic/obzen_mic.ino` |
| English models (ASR, punctuation, VAD, denoiser) | Inside the APK, copied to app storage on first listen | `download_models.py`, `app/pubspec.yaml` |
| Indian-language models | GitHub Releases, tag `models-indic-v1` of `bevinkumar/OBZEN-BOT` | `modelRelease` in `app/lib/language.dart` |
| Source code | Git repository `bevinkumar/OBZEN-BOT`, folder `obzen-listen/` | git remote `origin` |
| Built APK | Developer machine (`app/build/app/outputs/flutter-apk/`); how it reaches users is unknown | — |

### Servers

None. The app has no backend, no API base URL and no environment-specific configuration. There is one build of each part, with no production, staging and local environments. Ports, proxies, TLS certificates and health checks don't apply. The model release host is GitHub, reached over HTTPS (TLS by GitHub).

### Database

None on any server. Each device keeps a little state of its own:

![Local data on the phone and on the mic](../diagrams/local-data.svg)

| Store | Holds | Written | Removed |
|---|---|---|---|
| `mic.json` in the app support directory | `name`, `deviceId`, `token` of the one linked mic | When linking succeeds (`saveMic` in `app/lib/device.dart`) | **Forget this mic** (`forgetMic`) |
| `language.txt` in the app support directory | One language code: `en`, `hi`, `te`, `ta`, `kn`, `ml` or `auto` | When a language is picked (`saveLanguage` in `app/lib/language.dart`) | Never by the app |
| `models-fc480-v1/` in the app support directory | The 8 English model files, copied out of the APK | First listening session (`_prepareModels` in `app/lib/listen.dart`) | Never by the app |
| `models-<code>-v1/` in the app support directory | 4 model files per Indian language | When that language (or Auto-detect) is picked | Never by the app |
| Mic NVS, namespace `obzen`, key `token` | The linked phone's 32-hex secret | `link` command | `forget` command, or BOOT held 5 s |
| Mic BLE bond store | Bluetooth bonding keys | Android pairing | `forget` command, or BOOT held 5 s |

There are no migrations, transactions, pooling or backups. Writes are whole-file replacements, and model files are written as `.part` and renamed when complete. Nothing is backed up by the app. Whether Android's own backup includes the app support directory isn't configured in the repository, so it is **unknown**. Transcripts are held only in memory on the open screen and are lost when it closes.

### Storage of releases and files

| Item | Location | Backed up |
|---|---|---|
| Indian-language model files (`<code>-asr-encoder.int8.onnx`, `-decoder`, `-joiner`, `-tokens.txt`) | GitHub release `models-indic-v1` | Unknown. The repository has no copy: the files are converted by hand (see Deployment). |
| English models | Downloaded at build time into `app/assets/models/` (ignored by Git) | Re-downloadable from k2-fsa/sherpa-onnx releases |
| Firmware build config `config.h` | Developer machine only (ignored by Git) | No |
| Internal engineering docs `docs/internal/` | Developer machine only (ignored by Git, see `docs/.gitignore`) | No |
| `firmware/obzen_mic.zip` | Committed to Git | Yes, but out of date (see risks) |

## How the parts work together

![Runtime architecture of the mic and the app](../diagrams/architecture.svg)

### OBZEN mic

- **Purpose:** capture room audio and stream it to one linked phone.
- **Stack:** Arduino C++ on the Espressif ESP32 core 4.0.0 (`BLE`, `ESP_I2S`, `Preferences`), FreeRTOS tasks.
- **Talks to:** only the linked phone, over the BLE GATT service `4b267327-d476-9787-de48-5d96421d1fa0`. The full contract is in Part 6, *Mic Bluetooth LE contract*.
- **Auth:** LE Secure Connections bonding with Just Works, then an application secret. `link <PAIR_CODE> <token>` stores a 32-hex token. Every later session must send `hello <token>` before audio flows. A connection that doesn't prove the token within 60 s is dropped.
- **Keeps locally:** the token in NVS and the BLE bonds. `PAIR_CODE`, `MIC_SLOT` and `MIC_SHIFT` are compiled in from `firmware/obzen_mic/config.h`.

The audio path inside the mic is: I²S read of 512 samples at 16 kHz → 80 Hz high-pass and gain (`MIC_SHIFT`) → 1.5 s stream buffer → IMA ADPCM encoding → one 132-byte notification every 16 ms.

![Audio notification layout](../diagrams/audio-packet.svg)

### OBZEN Listen app

- **Purpose:** link a mic, receive its audio, and show live captions in English or one of five Indian languages.
- **Stack:** Flutter (Dart SDK `^3.13.0`, Flutter `>=3.47.0` per `app/pubspec.lock`), `universal_ble`, `permission_handler`, `path_provider`, and `sherpa_onnx` 2.0.4 for on-device speech.
- **Talks to:** the mic over BLE, and GitHub Releases over HTTPS for Indian-language models. The download base URL is the constant `modelRelease` in `app/lib/language.dart`. It can only be changed by shipping a new app build.
- **Auth:** no user accounts. The phone holds the mic's token in `mic.json`.
- **Keeps locally:** see the table under *Database*.

Inside the app, the **main isolate** owns the UI and Bluetooth (`BleLink`, `streamFromMic`). A **worker isolate** (`runSpeechWorker`) decodes packets and runs the speech pipeline: GTCRN denoises a copy of the audio for the Silero voice detector, while the streaming recogniser hears the raw audio. English lines are punctuated and tidied. Messages between the isolates are listed in Part 6, *App isolate messages*.

### Linking and listening

![Linking a mic and starting a listening session](../diagrams/link-sequence.svg)

### Session states

![States of a listening session on the Transcript screen](../diagrams/session-states.svg)

`streamFromMic` (`app/lib/mic_session.dart`) reconnects without limit while the session is active: after a failed attempt it waits 1 s, 2 s, then 3 s between tries. Five seconds without a packet counts as a lost link even if Bluetooth hasn't noticed. Listening stops when the app is paused or detached (`didChangeAppLifecycleState` in `app/lib/listen.dart`): there is no foreground service.

### Choosing the language

![Auto-detect and mid-session language switching](../diagrams/language-auto.svg)

With a fixed language the app loads one recogniser. With Auto-detect it loads all five Indian-language recognisers and keeps them loaded, which is why the first captions can start late. The detection and switch thresholds are in `SpeechPipeline` (`app/lib/speech_pipeline.dart`: `detectSeconds`, `switchBelow`).

## Outside services

| Service | Used for | When | Credentials or env vars |
|---|---|---|---|
| GitHub Releases, `bevinkumar/OBZEN-BOT`, tag `models-indic-v1` | Indian-language model files | At runtime, once per language | None (public HTTPS) |
| GitHub Releases, `k2-fsa/sherpa-onnx` | English ASR, punctuation, Silero VAD, GTCRN | Build time, `download_models.py` | None |
| Hugging Face, SPRINGLab (IIT Madras) | Source Zipformer models (gated, CC BY 4.0) | By hand, when converting a language | A Hugging Face account with access (not stored in the repo) |
| Android Bluetooth stack | Pairing prompt, bonding | Runtime | None |

The app uses no environment variables at runtime. Its only switches are compile-time `--dart-define` values: `DEMO` in `app/lib/main.dart`, and `CLIPS`, `ASR` and `DETECT` in `app/test/pipeline_test.dart` for tests.

## Background work

| Where | What | How often | If two run at once |
|---|---|---|---|
| Mic, `micTask` | Reads the microphone into the stream buffer | Continuously, every 32 ms | — |
| Mic, `loop()` | Runs queued commands, `manageConnections`, `sendAudio`, `report` | Every ~2 ms; advertising and stale-connection check every 1 s; Serial report every 2 s | — |
| App, `streamFromMic` | Reconnect loop and 5 s no-audio watchdog | While listening | Two phones linked to one mic: each successful `hello` makes that phone the listener and disconnects the other, so they take the mic from each other on every reconnect. |
| App, worker isolate | Speech pipeline; level meter | Per packet; meter every 60 ms or on a speech change | One worker per session; `_reset` in `app/lib/listen.dart` kills it when the session ends. |

There are no cron jobs, queues or scheduled tasks anywhere.

## Values that must never change

These are not secrets, but changing any of them breaks devices already in use. The only real secrets are the per-mic `PAIR_CODE` and the generated tokens, which never appear in these documents.

| Name | Where | What breaks if it changes |
|---|---|---|
| Service and characteristic UUIDs | `obzen_mic.ino` (`SERVICE_UUID`, `AUDIO_UUID`, `CONTROL_UUID`) and `app/lib/device.dart` (`_service`, `_audio`, `_control`) | Installed apps no longer find or talk to mics, and the reverse. |
| Audio packet layout (132 bytes, IMA ADPCM) | `encodePacket` in the firmware, `decodePacket` in `app/lib/mic_session.dart` | The app rejects every packet: “The mic sent audio this app does not understand.” |
| Control command words and replies | `handle` in the firmware, `BleLink` in the app | Linking, listening or forgetting fail. |
| `modelRelease` URL and the `<code>-<file>` asset names | `app/lib/language.dart` and the GitHub release | Every installed app fails to download Indian languages. |
| Android application ID `com.obzentechnolabs.obzen_listen` | `app/android/app/build.gradle.kts` | A different app: the saved mic and downloaded models stay with the old one. |
| APK signing key | `app/android/app/build.gradle.kts` (currently the debug key) | Android refuses to update an installed APK signed with another key. |
| `PAIR_CODE` | `firmware/obzen_mic/config.h` | Phones already linked keep working (they use the token). New links need the new code, and the mic must be reflashed. |
| Cache folder names `models-fc480-v1`, `models-<code>-v1` | `app/lib/listen.dart`, `app/lib/language.dart` | Renaming re-extracts or re-downloads models. **Not** renaming after replacing bundled models keeps the old files in use. |

## Known gaps and risks

| Risk | Reference |
|---|---|
| Release APKs are signed with the debug key. Each machine's debug key differs, so an APK built on another machine can't update an installed one, and it can't go to a store. | `app/android/app/build.gradle.kts`, `buildTypes.release` |
| Downloaded model files are trusted without a checksum or signature. Only existence and length are checked. | `downloadLanguage`, `isDownloaded` in `app/lib/language.dart` |
| Indian-language downloads depend on one public GitHub repository and release. If it is renamed, made private or the assets are removed, no installed app can add a language. Whether the release currently exists was not checked (no network use). | `modelRelease` in `app/lib/language.dart` |
| Pairing is Just Works, so the first pairing can be intercepted from close by. Anyone who knows the pairing code can take the mic over. The example code is `1234`. | `NoInputNoOutput` in `obzen_mic.ino`; `firmware/obzen_mic/config.example.h` |
| A guessed code costs 3 s per try, so a 4-digit code falls in hours. | `WRONG_CODE_WAIT_MS` and the `ponytail:` comment in `handle`, `obzen_mic.ino` |
| A control write that arrives while 4 commands are queued is dropped, but the GATT write still succeeds; the app then times out after 8 s. | `xQueueSend(commands, &cmd, 0)` in `control.onWrite`, `obzen_mic.ino` |
| `firmware/obzen_mic.zip` is committed but older than the sketch (its `obzen_mic.ino` is 9,963 bytes, the current one 15,826) and contains a `config.h`. | `firmware/obzen_mic.zip` |
| The token is stored as plain JSON in app-private storage. | `saveMic` in `app/lib/device.dart` |
| Replacing the bundled English models without renaming `models-fc480-v1` leaves upgraded phones on the old files. | `_prepareModels` in `app/lib/listen.dart` |
| No foreground service: switching away from the app stops listening. | `didChangeAppLifecycleState` in `app/lib/listen.dart` |
| No CI, and no automated tests for Bluetooth, downloads or hardware. iOS has never been run. | `app/test/`, `app/ios/RunnerTests/RunnerTests.swift` |
| Engineering docs in `docs/internal/` are ignored by Git, so they exist only on the machines that have them. This combined PDF contains them: share it privately. | `docs/.gitignore` |
