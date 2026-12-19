# App guide: OBZEN Listen for Android

The Flutter app in `app/` links one OBZEN mic over Bluetooth LE and turns its audio into live captions on the phone. It has no backend: it connects only to the mic, and to GitHub Releases to download Indian-language models.

## Structure

| Path | What it holds |
|---|---|
| `app/lib/main.dart` | Entry point. Loads `mic.json`; opens setup if no mic is saved, otherwise the transcript. Picks `DemoLink` when built with `DEMO=true`. |
| `app/lib/setup.dart` | Setup screens: welcome, find a mic, pairing code, ready. |
| `app/lib/device.dart` | `MicLink` interface, `BleLink` (real Bluetooth), `DemoLink`, and the saved mic (`mic.json`). |
| `app/lib/listen.dart` | Transcript screen: session states, worker isolate, settings, language picker, forget. |
| `app/lib/mic_session.dart` | `streamFromMic` (reconnect loop), `decodePacket` (ADPCM), `runSpeechWorker`. |
| `app/lib/speech_pipeline.dart` | Denoiser, voice detection, streaming recognition, punctuation, language detection. |
| `app/lib/language.dart` | Language list, saved choice, model downloads (`modelRelease`). |
| `app/lib/theme.dart`, `app/lib/ui.dart` | Colours, type, shared widgets and motion. |
| `app/assets/models/` | English models, filled by `download_models.py` (ignored by Git). |
| `app/assets/fonts/` | Figtree and Bricolage Grotesque. |
| `app/android/`, `app/ios/`, `app/windows/` | Platform runners. Android is the only verified target; Windows runs pipeline tests. |
| `app/test/` | `adpcm_test.dart` (codec) and `pipeline_test.dart` (text rules, plus optional speech tests). |

The screen flow and isolate design are described in Part 1, and in more depth in Part 5, *App architecture and pairing*.

## Run it locally

1. Install Flutter (the lock file needs Flutter 3.47 or later) and the Android SDK.
2. From `obzen-listen`, run `python download_models.py` once. The app needs the English models even in demo mode, because listening loads them.
3. From `app`, run `flutter run` with an Android phone connected over USB. Without a mic, for example in the Android emulator, use `flutter run --dart-define=DEMO=true`: it shows two pretend mics, accepts the code `1234` and streams silence.

## Build

See Part 2, *Deployment and release*. In short: `flutter build apk --no-pub --release --target-platform android-arm64 --split-per-abi`, output `app/build/app/outputs/flutter-apk/app-arm64-v8a-release.apk`.

## Test

```powershell
cd app
flutter test                                              # codec + text rules (6 tests run by default)
flutter test --dart-define=CLIPS=C:\path\to\clips         # English speech through the real pipeline (Windows)
```

The fixture-driven Indian-language and Auto-detect tests are described in `README.md` and Part 2.

## Configuration

| Setting | Where | Effect |
|---|---|---|
| `DEMO` | `--dart-define` at build or run | Pretend mic, no Bluetooth |
| `SpeechPipeline.vadThreshold` | `app/lib/speech_pipeline.dart` | Voice-detector sensitivity (0.5). Raise it if a nearby TV is being captioned. |
| `SpeechPipeline.switchBelow`, `detectSeconds` | `app/lib/speech_pipeline.dart` | Auto-detect tuning |
| `modelRelease` | `app/lib/language.dart` | Where Indian-language models are downloaded from |
| Android permissions | `app/android/app/src/main/AndroidManifest.xml` | `BLUETOOTH_SCAN` (never for location), `BLUETOOTH_CONNECT`, `INTERNET` for downloads; legacy Bluetooth and location permissions up to API 30 |
| Application ID, SDK levels, signing | `app/android/app/build.gradle.kts` | `com.obzentechnolabs.obzen_listen`, compile SDK 37, min and target SDK from Flutter, debug signing |

## How it connects

- **To the mic:** Bluetooth LE GATT, through `universal_ble`. First `link <code> <token>`, then `hello <token>` in every session, then audio notifications. See Part 6, *Mic Bluetooth LE contract*.
- **To the internet:** only `downloadLanguage` in `app/lib/language.dart`, which makes HTTPS GET requests to the `models-indic-v1` release. Audio and transcripts never leave the phone.
- **To the platform:** the `obzen/device` method channel keeps the screen on while listening (`MainActivity.kt` on Android, `AppDelegate.swift` on iOS).
