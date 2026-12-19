#!/usr/bin/env python3
"""Builds the OBZEN Listen interface reference (docs/api/*.md) from the source code.

Reads files as text only (Arduino C++, Dart, Kotlin and Swift through regular expressions, Python through `ast`).
It never imports or runs application code. Paths are relative to the obzen-listen folder.

    python scripts/gen_api_reference.py           # writes docs/api/*.md
    python scripts/gen_api_reference.py --check   # exits 1 if a handler, contract or file:line citation is missing

OBZEN Listen has no server and no HTTP API of its own. Its interfaces are the mic's Bluetooth LE contract, the
messages between the app's two isolates, its platform channel, and the model files it downloads.
"""
import argparse
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # obzen-listen
OUT = ROOT / "docs" / "api"

MIC = "firmware/obzen_mic/obzen_mic.ino"
DEVICE = "app/lib/device.dart"
SESSION = "app/lib/mic_session.dart"
PIPELINE = "app/lib/speech_pipeline.dart"
LISTEN = "app/lib/listen.dart"
LANGUAGE = "app/lib/language.dart"
ANDROID = "app/android/app/src/main/kotlin/com/obzentechnolabs/obzen_listen/MainActivity.kt"
IOS = "app/ios/Runner/AppDelegate.swift"
MODELS_PY = "download_models.py"

PROBLEMS: list[str] = []
CITES: list[tuple[str, int, str]] = []  # (file, line, text that must be on that line), verified at the end


def problem(msg: str):
    PROBLEMS.append(msg)


def text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def line_of(src: str, pos: int) -> int:
    return src.count("\n", 0, pos) + 1


def cite(rel: str, line: int, must_contain: str) -> str:
    CITES.append((rel, line, must_contain))
    return f"`{rel}:{line}`"


def find_line(rel: str, needle: str) -> int:
    for n, ln in enumerate(text(rel).splitlines(), 1):
        if needle in ln:
            return n
    problem(f"{rel}: '{needle}' not found")
    return 0


def at(rel: str, needle: str) -> str:
    """Citation of the first line containing `needle`."""
    return cite(rel, find_line(rel, needle), needle)


def doc_comment(rel: str, line: int) -> str:
    """First sentence of the /// or // comment block right above `line`; [Name] becomes `Name`."""
    lines = text(rel).splitlines()
    i, block = line - 2, []
    while i >= 0 and lines[i].strip().startswith("//"):
        block.insert(0, lines[i].strip().lstrip("/").strip())
        i -= 1
    first = re.split(r"(?<=\.)\s", " ".join(block))[0]
    return re.sub(r"\[(\w+)\]", r"`\1`", first)


def table(rows: list[list[str]]) -> str:
    head = ["API", "Type", "Path", "Payload", "Response"]
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    out += ["| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in r) + " |" for r in rows]
    return "\n".join(out)


# ============================================================ Bluetooth LE contract
def gen_ble():
    fw, app = text(MIC), text(DEVICE)
    uuids = {m.group(1): m.group(2) for m in re.finditer(r'static const BLEUUID (\w+)\("([0-9a-f-]+)"\)', fw)}
    app_uuids = {m.group(1): m.group(2) for m in re.finditer(r"const (_service|_audio|_control) = '([0-9a-f-]+)'", app)}
    for fwname, appname in (("SERVICE_UUID", "_service"), ("AUDIO_UUID", "_audio"), ("CONTROL_UUID", "_control")):
        if uuids.get(fwname) is None or uuids.get(fwname) != app_uuids.get(appname):
            problem(f"UUID mismatch: firmware {fwname} vs app {appname}")
    props = {m.group(1): m.group(2) for m in re.finditer(r"service\.createCharacteristic\((\w+), ([^,]+), [^)]+\)", fw)}
    prop = lambda key: " + ".join(x.strip().split("::")[1].lower() for x in props[key].split("|"))
    nums = {}
    for m in re.finditer(r"constexpr \w+ (\w+) = ([\w\s+*/()-]+);", fw):
        try:
            nums[m.group(1)] = eval(m.group(2).replace("/", "//"), {}, dict(nums))
        except Exception:
            pass

    hstart, hend = fw.index("static void handle(Command &cmd)"), fw.index("static void startBluetooth")
    branches = [(m.group(1), line_of(fw, hstart + m.start()), hstart + m.start())
                for m in re.finditer(r'strcmp\(cmd\.text, "(\w+)"\) == 0', fw[hstart:hend])]
    commands = {}
    for i, (name, line, pos) in enumerate(branches):
        end = branches[i + 1][2] if i + 1 < len(branches) else hend
        replies = []
        for m in re.finditer(r'reply\(cmd\.conn, (?:String\()?"([^"]+)"', fw[pos:end]):
            tail = fw[pos + m.end():pos + m.end() + 12]
            replies.append(m.group(1).strip() + (" <name>" if tail.startswith(") + micName") else ""))
        commands[name] = (line, replies)
    app_cmds = {m.group(1).split()[0]: line_of(app, m.start()) for m in re.finditer(r"_command\(id, '([^']+)'\)", app)}
    for c in app_cmds:
        if c not in commands:
            problem(f"app sends BLE command '{c}' that firmware handle() has no branch for")
    expected = set(re.findall(r"reply == '([^']+)'", app)) | {s.strip() for s in re.findall(r"reply\.startsWith\('([^']+)'\)", app)}
    sent = {r.split()[0] for _, rs in commands.values() for r in rs}
    for r in expected:
        if r.split()[0] not in sent:
            problem(f"app waits for reply '{r}' that firmware never sends")

    describe = {
        "link": (f"`link <PAIR_CODE> <token>`, UTF-8, at most 63 bytes. `token` = 32 hex characters (16 random bytes) "
                 f"from `newToken` {at(DEVICE, 'String newToken')}. Encrypted write.",
                 "Success stores the token in NVS (`Preferences` namespace `obzen`, key `token`) and makes this connection "
                 "the listener. After a wrong code, every `link` gets `wait` for 3 s."),
        "hello": ("`hello <token>`, the token saved in `mic.json`. Encrypted write.",
                  "Success makes this connection the listener: an older listener is disconnected and advertising stops."),
        "forget": ("`forget`, no arguments. Accepted only from the proven listener; ignored with no reply otherwise.",
                   "Clears NVS and all bonds, then reboots, so the reply may be lost."),
    }
    rows = [
        [f"**startBluetooth** {at(MIC, 'static void startBluetooth')}<br>Advertising; the scan response carries the name",
         "BLE advertise", f"service `{uuids['SERVICE_UUID']}`",
         f"Name `OBZEN-Mic-XXXX` from 2 eFuse MAC bytes {at(MIC, 'OBZEN-Mic-%02X')}. Advertises only while no proven listener "
         f"is connected {at(MIC, 'static void manageConnections')}.",
         f"The app scans with this service filter for 20 s {at(DEVICE, 'withServices')}."],
        [f"**control.onWrite** {at(MIC, 'control.onWrite')} → `handle` {at(MIC, 'static void handle(')}",
         "GATT connect", "—",
         f"Bonding, LE Secure Connections, Just Works (`NoInputNoOutput`) {at(MIC, 'NoInputNoOutput')}. Both sides ask for MTU 247; "
         f"audio needs at least {nums['MIN_MTU']} bytes (`MIN_MTU`).",
         f"A connection that hasn't proved the secret within {nums['PROVE_MS'] // 1000} s is disconnected (`PROVE_MS`)."],
    ]
    for name, (line, replies) in commands.items():
        pay, eff = describe.get(name, ("", ""))
        if name not in describe:
            problem(f"firmware command '{name}' has no description in the generator")
        caller = cite(DEVICE, app_cmds[name], name) if name in app_cmds else "not sent by the app"
        rows.append([f"**handle** `{name}` {cite(MIC, line, name)}<br>App: {caller}", "BLE write",
                     f"control `…{uuids['CONTROL_UUID'][-4:]}` ({prop('CONTROL_UUID')})", pay,
                     "Notify on control: " + ", ".join(f"`{r}`" for r in replies) + "<br>" + eff])
    rows.append([f"**sendAudio** {at(MIC, 'static void sendAudio')} → `encodePacket` {at(MIC, 'static void encodePacket')}",
                 "BLE notify", f"audio `…{uuids['AUDIO_UUID'][-4:]}` ({prop('AUDIO_UUID')})",
                 f"The app subscribes after `hello` succeeds {at(DEVICE, 'subscribeNotifications(id, _service, _audio)')}.",
                 f"{nums['PACKET_BYTES']}-byte packet every 16 ms: `seq` u8, step index u8 (0–88), predictor i16 little-endian, "
                 f"{nums['PACKET_SAMPLES']} × 4-bit IMA ADPCM codes, low nibble first. Decoded by `decodePacket` {at(SESSION, 'Float32List? decodePacket')}."])
    intro = (f"GATT service `{uuids['SERVICE_UUID']}` in the mic firmware, used by the app's `BleLink`. Control replies are "
             "UTF-8 notifications on the control characteristic, with no JSON or newline. The firmware queues up to 4 "
             "commands and handles them one at a time in `loop()`; the app waits 8 s for each reply.")
    return intro, rows


# ============================================================ worker isolate messages
def gen_worker():
    ses, pipe, lis = text(SESSION), text(PIPELINE), text(LISTEN)
    types = {}
    for rel, src in ((SESSION, ses), (PIPELINE, pipe)):
        for m in re.finditer(r"typedef (\w+) = \(\{([^}]*)\}\);", src):
            types[m.group(1)] = (m.group(2), rel, line_of(src, m.start()))
    for name in ("WorkerSettings", "MicState", "MicLevel", "Caption", "Detected"):
        if name not in types:
            problem(f"record type {name} not found")
    fields = lambda name: "`{" + types[name][0] + "}`"
    tcite = lambda name: cite(types[name][1], types[name][2], f"typedef {name}")
    handled = {m.group(1): line_of(lis, m.start()) for m in re.finditer(r"case final (\w+) \w+:", lis)}
    det_case = find_line(LISTEN, "case (language: final String code)")
    for name in ("MicLevel", "Caption", "MicState"):
        if name not in handled:
            problem(f"listen.dart _onEvent has no case for {name}")
    spawn = find_line(LISTEN, "Isolate.spawn(runSpeechWorker")
    stages = ", ".join(f"`{x.strip()}`" for x in re.search(r"enum MicStage \{([^}]+)\}", ses).group(1).split(","))
    rows = [
        [f"**runSpeechWorker** {at(SESSION, 'Future<void> runSpeechWorker')}<br>{doc_comment(SESSION, find_line(SESSION, 'Future<void> runSpeechWorker'))}",
         "Isolate spawn", "main → worker",
         f"{fields('WorkerSettings')} {tcite('WorkerSettings')}. `models`: extracted English folder; `asr`: a downloaded language "
         "folder or null; `detect`: code → folder for Auto-detect.",
         f"The worker's own `SendPort` first {at(SESSION, 'events.send(inbox.sendPort)')}; then the events below. Spawned at {cite(LISTEN, spawn, 'Isolate.spawn')}."],
        [f"**audio packet** {at(SESSION, 'worker.send(packet)')}", "Message", "main → worker",
         "`Uint8List`, one 132-byte BLE notification as received.",
         f"Decoded and fed to the pipeline. A malformed packet ends the worker with `failed` “The mic sent audio this app does not understand. Update its firmware.” {at(SESSION, 'decodePacket(message as Uint8List)')}"],
        [f"**connectionLost** {at(SESSION, 'const connectionLost')}", "Message", "main → worker",
         "`false`, sent when an audio link that had delivered packets ends.",
         f"Finishes the open line; sends `MicLevel` 0 {at(SESSION, 'if (message == connectionLost)')}."],
        [f"**stop** {at(LISTEN, 'void _stop()')}", "Message", "main → worker", "`null`",
         f"Worker finishes the line, disposes native objects and sends `MicState` `stopped` {at(SESSION, 'MicStage.stopped : MicStage.failed')}."],
        [f"**Caption** {tcite('Caption')}", "Event", "worker → main", fields("Caption"),
         f"Partial (`isFinal: false`) replaces the live line; final appends it {cite(LISTEN, handled.get('Caption', 0), 'Caption')}. "
         f"Emitted at {at(PIPELINE, 'isFinal: false')}, {at(PIPELINE, 'onCaption((text: tidy(punctuated')}."],
        [f"**MicLevel** {tcite('MicLevel')}", "Event", "worker → main", fields("MicLevel") + ", level 0–1 ≈ −60…0 dBFS",
         f"Drives the meter and **hearing you** {cite(LISTEN, handled.get('MicLevel', 0), 'MicLevel')}. Sent on a speech change or every 60 ms {at(SESSION, 'meter.elapsedMilliseconds >= 60')}."],
        [f"**Detected** {tcite('Detected')}", "Event", "worker → main", fields("Detected") + ", a language code",
         f"Shows the detected language beside the mic name {cite(LISTEN, det_case, 'language: final String code')}. Emitted at {at(PIPELINE, 'onDetected?.call')}."],
        [f"**MicState** {tcite('MicState')}", "Event", "worker or main → UI",
         f"{fields('MicState')}; `stage` ∈ {stages}",
         f"`connecting`/`listening`/`reconnecting` come from `streamFromMic` on the main isolate; `stopped`/`failed` end the session {cite(LISTEN, handled.get('MicState', 0), 'MicState')}."],
        [f"**isolate exit / error** {cite(LISTEN, spawn, 'onExit')}", "Event", "VM → main", "`null` on exit, `List` [error, stack] on an uncaught error",
         f"Resets to idle with “Listening ended unexpectedly.” or “Listening stopped. …” {at(LISTEN, 'Listening ended unexpectedly')}."],
    ]
    intro = ("Bluetooth runs on the main isolate; decoding and speech recognition run in one background isolate per listening "
             "session. They talk through `SendPort` messages. These are Dart records, so `_onEvent` in `listen.dart` "
             "tells them apart by shape.")
    return intro, rows


# ============================================================ platform channel and downloads
def eval_fstr(node, env):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.JoinedStr):
        return "".join(eval_fstr(v.value if isinstance(v, ast.FormattedValue) else v, env) for v in node.values)
    raise ValueError(ast.dump(node))


def gen_app():
    lst, lang = text(LISTEN), text(LANGUAGE)
    channel = re.search(r"MethodChannel\('([^']+)'\)", lst).group(1)
    calls = {}
    for m in re.finditer(r"_ask\('(\w+)', (\w+)\)", lst):
        calls.setdefault(m.group(1), []).append(line_of(lst, m.start()))
    android = {m.group(1): line_of(text(ANDROID), m.start()) for m in re.finditer(r'"(\w+)" ->', text(ANDROID))}
    ios = {m.group(1): line_of(text(IOS), m.start()) for m in re.finditer(r'case "(\w+)":', text(IOS))}
    if channel not in text(ANDROID) or channel not in text(IOS):
        problem(f"MethodChannel '{channel}' is not registered on both Android and iOS")
    rows = []
    for name in sorted(set(calls) | set(android) | set(ios)):
        if name in calls and name not in android:
            problem(f"Dart calls '{name}' but Android has no handler")
        caller = ", ".join(cite(LISTEN, ln, name) for ln in calls.get(name, [])) or "never called from Dart"
        impl = "; ".join(x for x in [f"Android {cite(ANDROID, android[name], name)}" if name in android else "",
                                      f"iOS {cite(IOS, ios[name], name)}" if name in ios else ""] if x)
        if name == "keepScreenOn":
            arg, res = "`bool`: `true` keeps the screen awake", ("`true`. Android sets or clears `FLAG_KEEP_SCREEN_ON`; iOS sets "
                                                                 "`isIdleTimerDisabled`. A `MissingPluginException` counts as success.")
        else:
            arg, res = "none", "`true` on iOS (does nothing). Android answers `notImplemented`."
        rows.append([f"**{name}** {impl}<br>Caller: {caller}", "Method call", f"channel `{channel}`", arg, res])

    release = re.search(r"const modelRelease = '([^']+)'", lang).group(1)
    files = re.search(r"const asrFiles = \[([^\]]+)\]", lang).group(1).replace("'", "").split(", ")
    codes = [c for c in re.findall(r"\(code: '(\w\w)', name: '\w+', native: '[^']+'\)", lang) if c != "en"]
    rows.append([f"**downloadLanguage** {at(LANGUAGE, 'Future<void> downloadLanguage')}<br>{doc_comment(LANGUAGE, find_line(LANGUAGE, 'Future<void> downloadLanguage'))}",
                 "GET", f"`{release}/<code>-<file>`",
                 f"`code` ∈ {', '.join(codes)}; `file` ∈ {', '.join('`' + f + '`' for f in files)}. No auth, headers or query. "
                 f"Connect timeout 20 s, 30 s without data aborts {at(LANGUAGE, 'client.getUrl')}.",
                 "**200**: raw bytes into `<file>.part`, renamed when complete. Any other status: `HttpException('HTTP <status> for <file>')`. "
                 "Body shorter than `Content-Length`: `Download cut short`. The screen shows “Couldn't download …”."])

    tree = ast.parse(text(MODELS_PY))
    env = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and isinstance(n.value, (ast.Constant, ast.JoinedStr)):
            env[n.targets[0].id] = eval_fstr(n.value, env)
    main_line = find_line(MODELS_PY, "def main")
    for n in tree.body:
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in ("ARCHIVES", "FILES"):
            archive = n.targets[0].id == "ARCHIVES"
            for k, v in zip(n.value.keys, n.value.values):
                key = eval_fstr(k, env)
                url = key if archive else eval_fstr(v, env)
                short = url
                for name in ("RELEASES", "ASR", "PUNCT"):  # long constant values become their names (listed in the intro)
                    short = short.replace(env[name], name)
                out = ", ".join(f"`{x.value}`" for x in v.values) if archive else f"`{key}`"
                must = url.rsplit("/", 2)[-2] if archive else key
                rows.append([f"**main** {cite(MODELS_PY, main_line, 'def main')}, entry {cite(MODELS_PY, k.lineno, must)}<br>Build-time model fetch",
                             "GET", f"`{short}`", "None. 60 s timeout. Skipped when the outputs already exist.",
                             f"**200**: {'tar.bz2, members extracted to ' if archive else ''}{out} in `app/assets/models`. "
                             f"Other status: `urllib` raises and the script stops."])
    intro = ("The app has no server of its own. These are its calls into native code and its only network traffic, "
             "which is model files. Audio and transcripts never leave the phone. The last rows are the build-time "
             "downloads made by `download_models.py` on the developer's machine, where "
             + "; ".join(f"`{k}` = `{env[k]}`" for k in ("RELEASES", "ASR", "PUNCT")) + ".")
    return intro, rows


# ============================================================ output
NOTE = ("> Generated by `scripts/gen_api_reference.py` from the source code. Don't edit this page by hand: change the code, "
        "then run `python scripts/gen_api_reference.py --check`.")


def write(name, title, intro, rows):
    body = f"# {title}\n\n{NOTE}\n\n{intro}\n\n{table(rows)}\n"
    (OUT / name).write_text(body, encoding="utf-8")
    return len(rows)


def verify_cites():
    cache = {}
    for rel, line, must in CITES:
        lines = cache.setdefault(rel, text(rel).splitlines())
        if not (1 <= line <= len(lines)) or must not in lines[line - 1]:
            problem(f"citation {rel}:{line} does not contain '{must}'")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if anything can't be resolved")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    counts = {
        "Bluetooth LE": write("01-bluetooth.md", "Mic Bluetooth LE contract", *gen_ble()),
        "isolate messages": write("02-isolates.md", "App isolate messages", *gen_worker()),
        "platform and downloads": write("03-platform-downloads.md", "Platform channel and downloads", *gen_app()),
    }
    verify_cites()
    print("Wrote docs/api: " + ", ".join(f"{v} {k}" for k, v in counts.items()) + f" ({sum(counts.values())} entries, {len(CITES)} citations)")
    if PROBLEMS:
        print("\n".join("PROBLEM: " + p for p in PROBLEMS), file=sys.stderr)
        if args.check:
            sys.exit(1)
    elif args.check:
        print("check: every handler, contract and citation resolved")


if __name__ == "__main__":
    main()
