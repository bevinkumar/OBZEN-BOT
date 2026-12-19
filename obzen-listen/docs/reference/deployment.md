# Deployment and release

Nothing in OBZEN Listen deploys automatically. There is no CI workflow, container, server or store listing in the repository, and no branch triggers a build. Every artifact is built on a developer machine and handed over by hand. This document gives the exact steps for each one.

Paths are relative to the `obzen-listen` folder.

![The four release flows](../diagrams/delivery.svg)

## Environments

There is one environment: the build you make. The app has no base URL or per-environment settings. The values that differ between builds are:

| Setting | Kind | Required | Default | Where |
|---|---|---|---|---|
| `DEMO` | Build-time `--dart-define` | No | `false` | `app/lib/main.dart`. `true` swaps Bluetooth for a pretend mic that streams silence; the demo pairing code is `1234`. |
| `CLIPS` | Test-time `--dart-define` | No | empty (test skipped) | `app/test/pipeline_test.dart`: folder of 16 kHz mono WAVs plus `trans.txt` or `trans.tsv` |
| `ASR` | Test-time `--dart-define` | No | empty | `app/test/pipeline_test.dart`: folder holding one downloaded Indian-language model |
| `DETECT` | Test-time `--dart-define` | No | empty | `app/test/pipeline_test.dart`: folder of `app-<code>` models and `<code>` clip folders |
| `PAIR_CODE` | Firmware compile-time constant | **Yes** | `1234` in the example | `firmware/obzen_mic/config.h` (copied from `config.example.h`; at least 4 characters) |
| `MIC_SLOT` | Firmware compile-time constant | Yes (example sets it) | `0` | `config.h`: 0 when the INMP441 L/R pin is on GND, 1 when it is on 3V3 |
| `MIC_SHIFT` | Firmware compile-time constant | Yes (example sets it) | `15` | `config.h`: 8 to 24; one step halves or doubles the gain |

There are no runtime environment variables in the app or the firmware.

## Android app

### Build

From `obzen-listen`:

```powershell
python download_models.py            # once: about 145 MB of English models into app/assets/models
cd app
flutter analyze --no-pub
flutter test --no-pub --reporter expanded
flutter build apk --no-pub --release --target-platform android-arm64 --split-per-abi
```

The phone APK is `app/build/app/outputs/flutter-apk/app-arm64-v8a-release.apk`. To try the screens without a mic, add `--dart-define=DEMO=true` to the build command.

### Release steps

1. Bump `version` in `app/pubspec.yaml` (currently `1.0.0+1`). The part after `+` becomes the Android `versionCode`; with `--split-per-abi`, Flutter adds 1000 × the ABI number, as the comment in `app/android/app/build.gradle.kts` says.
2. If the bundled English models changed, rename the extraction folder `models-fc480-v1` in `app/lib/listen.dart`. Otherwise upgraded phones keep the old files.
3. Build as above. The release build is signed with the **debug key** (`signingConfig = signingConfigs.getByName("debug")`). Before handing APKs to anyone who will receive updates, set up one release keystore and keep it: a different key can't update an installed app.
4. Install the APK on the phone. How APKs reach users (direct file, MDM, store) is **unknown**: the repository has no store or distribution configuration.
5. Run the acceptance checks in Part 5, *Firmware, verification and release* → *Run Android and microphone acceptance checks*.

### iOS and Windows

The iOS runner (`app/ios/`, deployment target 15.0) declares Bluetooth use and the `obzen/device` channel, but it has never been built or tested, and there are no iOS release steps. The Windows runner (`app/windows/`) is used only to run the speech-pipeline tests with sherpa-onnx's Windows libraries.

## Mic firmware

1. In Arduino IDE, install the board package **esp32 by Espressif Systems 4.0.0**. `BLE`, `ESP_I2S` and `Preferences` come with it.
2. Copy `firmware/obzen_mic/config.example.h` to `firmware/obzen_mic/config.h` (ignored by Git) and set `PAIR_CODE`. The sketch refuses to compile without `config.h`.
3. Select **XIAO_ESP32C3** (`esp32:esp32:XIAO_ESP32C3`). The default partition scheme fits: the internal docs record a 698,139-byte build.
4. Compile and upload from the IDE, or compile with `arduino-cli compile --fqbn esp32:esp32:XIAO_ESP32C3 firmware/obzen_mic` and upload with the IDE.
5. Open Serial Monitor at 115200 baud and check the 2-second report (Part 3, *Mic firmware guide*).
6. Attach the external antenna before testing range.

`firmware/obzen_mic.zip` is an older copy of the sketch. Build from `firmware/obzen_mic/`, not from the zip.

## Language models

### English (bundled)

`python download_models.py` downloads four groups of files from the k2-fsa/sherpa-onnx GitHub releases into `app/assets/models/`. It skips files that already exist and aren't empty. The full list of URLs is in Part 6, *Platform channel and downloads*. Run it once per machine, and again only if a file is missing.

### Indian languages (downloaded by the app)

Converting a new or updated language is a one-time, manual job. The steps are recorded in `README.md`:

1. Get SPRINGLab's `jit_script_chunk_32_left_128.pt` for the language from Hugging Face (gated access).
2. `python spring_to_ckpt.py <lang>\jit_script_chunk_32_left_128.pt <lang>\exp` rebuilds `epoch-99.pt`. It needs PyTorch (the README names torch 2.5.1, k2 and icefall).
3. From `icefall\egs\librispeech\ASR`: `python zipformer/export-onnx-streaming.py --tokens <lang>\tokens.txt --use-averaged-model 0 --epoch 99 --avg 1 --exp-dir <lang>\exp --causal 1 --chunk-size 32 --left-context-frames 128`.
4. Upload the int8 encoder, decoder, joiner and the tokens file to the GitHub release `models-indic-v1` as `<code>-asr-encoder.int8.onnx`, `<code>-asr-decoder.int8.onnx`, `<code>-asr-joiner.int8.onnx` and `<code>-asr-tokens.txt`. There is no upload script; this is done by hand on GitHub.
5. Test it through the app's pipeline: `flutter test --dart-define=ASR=<model folder> --dart-define=CLIPS=<FLEURS folder>`. For Auto-detect: `flutter test --dart-define=DETECT=<folder>`.

Phones that already downloaded a language keep their copy. Replacing release assets doesn't update them. To ship changed files, use new names (for example a new release tag and folder suffix) in a new app build.

## Database migrations and one-time scripts

There is no database and no migration. The one-time scripts are:

| Script | When to run |
|---|---|
| `download_models.py` | Before the first app build on a machine |
| `spring_to_ckpt.py` plus the icefall export | When adding or updating an Indian language |
| Rename `models-fc480-v1` / `models-<code>-v1` | Whenever the corresponding model files change |

## Rollback and redeploy

| Part | Rollback | Notes |
|---|---|---|
| App | Install the previous APK. | Android refuses a lower `versionCode` over a higher one. Uninstalling first deletes `mic.json` and the downloaded models, so the mic must be set up again. The APK must also be signed with the same key. |
| Firmware | Check out the previous sketch and upload it. | The token in NVS and the bonds normally survive an upload, unless the upload erases all flash. If they're lost, the phone sees `unlinked` and must forget and set up the mic again. |
| Indian models | Re-upload the previous files under the same names. | Only phones that haven't downloaded that language yet get the restored files. |

## Troubleshooting

| Symptom | Where to look |
|---|---|
| “The speech models are missing from this build. Run download_models.py and rebuild.” | `app/assets/models/` has fewer than 8 files: run `download_models.py`, then rebuild. |
| Setup shows **We can't find your mic** | Mic power and antenna; Serial report says `not linked yet` or `waiting for its phone`. A mic with a listener stops advertising. |
| **That code didn't work** | `PAIR_CODE` in the `config.h` the mic was built with (case-sensitive). |
| **Too many tries. Wait a few seconds** | The firmware's 3-second wait after a wrong code. |
| Status stays **Reconnecting** | Serial: `packets sent` near 125 per report means the mic is fine and the link or distance is the problem. `dropped` above 0 means the radio can't keep up. |
| “… was reset or linked to another phone” | The mic answered `unlinked`: its token changed. Forget the mic in the app and set it up again. |
| “The mic sent audio this app does not understand. Update its firmware.” | Packet format mismatch between firmware and app. Flash the firmware from the same commit as the app. |
| **Listening** but no captions | Serial `Mic RMS` (quiet room ~180, speech 500+), the **hearing you** indicator, the selected language, `MIC_SHIFT`. |
| “Couldn't download …” | Internet, free space, and whether the release `models-indic-v1` serves `<code>-asr-*.onnx`. |
| A language fails right after download | A non-empty but wrong model file passes the check. Remove that `models-<code>-v1` folder on the phone and pick the language again. |
| Listening stops when switching apps | Expected: there is no foreground service. |
| Logs | `adb logcat -s flutter` (link failures, language decisions); the mic's Serial Monitor at 115200 baud. |
