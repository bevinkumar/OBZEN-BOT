#!/usr/bin/env python3
"""Draws the architecture diagrams as SVG files in docs/diagrams/ (no network, no extra packages).

    python scripts/diagrams.py

Layouts are explicit coordinates: edit a diagram's function and run the script again. Colours by role:
indigo = mic hardware/firmware, blue = phone app, green = speech processing or build step,
amber = storage, grey = outside service, cream = note.
"""
import html
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # obzen-listen
OUT = ROOT / "docs" / "diagrams"
FONT = "'Segoe UI', 'Helvetica Neue', Arial, sans-serif"
KIND = {  # fill, stroke
    "hw": ("#EEF2FF", "#4F46E5"),
    "client": ("#E0F2FE", "#0369A1"),
    "svc": ("#DCFCE7", "#15803D"),
    "store": ("#FEF3C7", "#B45309"),
    "net": ("#FCE7F3", "#BE185D"),
    "ext": ("#F3F4F6", "#4B5563"),
    "dec": ("#FFF7ED", "#C2410C"),
    "bad": ("#FEE2E2", "#B91C1C"),
    "note": ("#FFFBEB", "#A16207"),
    "state": ("#F0F9FF", "#0F172A"),
}
INK, MUTED, EDGE = "#0F172A", "#334155", "#475569"


def esc(s: str) -> str:
    return html.escape(s, quote=False)


class Diagram:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.back, self.mid, self.front = [], [], []
        self.nodes: dict[str, tuple] = {}

    # ---------- text
    def lines(self, cx, cy, label, size=13, sub=11.5, bold_first=True, anchor="middle", color=INK, out=None):
        rows = label.split("\n")
        heights = [size + 3] + [sub + 3.2] * (len(rows) - 1)
        y = cy - sum(heights) / 2
        for i, row in enumerate(rows):
            y += heights[i]
            fs = size if i == 0 else sub
            weight = 600 if (i == 0 and bold_first) else 400
            fill = color if i == 0 else MUTED
            (out if out is not None else self.mid).append(
                f'<text x="{cx:.1f}" y="{y - 3.5:.1f}" font-size="{fs}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{esc(row)}</text>')

    # ---------- shapes
    def group(self, x, y, w, h, label, color="#64748B", fill="#F8FAFC"):
        self.back.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{fill}" stroke="{color}" stroke-width="1.2" stroke-dasharray="6 4"/>')
        self.back.append(f'<text x="{x + 12}" y="{y + 18}" font-size="12" font-weight="700" fill="{color}" letter-spacing=".3">{esc(label)}</text>')

    def box(self, id, x, y, w, h, label, kind="svc", shape="rect", dashed=False, size=13):
        fill, stroke = KIND[kind]
        dash = ' stroke-dasharray="5 3"' if dashed else ""
        if shape == "cyl":
            e = 9
            self.mid.append(
                f'<path d="M{x},{y + e} a{w / 2},{e} 0 0,0 {w},0 a{w / 2},{e} 0 0,0 {-w},0 v{h - 2 * e} a{w / 2},{e} 0 0,0 {w},0 v{-(h - 2 * e)}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"{dash}/>')
            self.lines(x + w / 2, y + h / 2 + e / 2, label, size=size)
        else:
            rx = h / 2 if shape == "pill" else 8
            self.mid.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"{dash}/>')
            self.lines(x + w / 2, y + h / 2, label, size=size)
        self.nodes[id] = (x, y, w, h)

    def table(self, id, x, y, w, title, rows, kind="store", key_w=None):
        fill, stroke = KIND[kind]
        h = 28 + 22 * len(rows)
        self.mid.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="#FFFFFF" stroke="{stroke}" stroke-width="1.5"/>')
        self.mid.append(f'<path d="M{x},{y + 28} v-20 a8,8 0 0 1 8,-8 h{w - 16} a8,8 0 0 1 8,8 v20 z" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        self.mid.append(f'<text x="{x + 10}" y="{y + 19}" font-size="13" font-weight="700" fill="{INK}">{esc(title)}</text>')
        for i, (name, typ) in enumerate(rows):
            ry = y + 28 + 22 * i
            if i:
                self.mid.append(f'<line x1="{x}" y1="{ry}" x2="{x + w}" y2="{ry}" stroke="#E5E7EB"/>')
            self.mid.append(f'<text x="{x + 10}" y="{ry + 15.5}" font-size="12" font-weight="600" fill="{INK}">{esc(name)}</text>')
            self.mid.append(f'<text x="{x + (key_w or w * 0.42)}" y="{ry + 15.5}" font-size="11.5" fill="{MUTED}">{esc(typ)}</text>')
        self.nodes[id] = (x, y, w, h)
        return h

    # ---------- edges
    def center(self, spec):
        if isinstance(spec, tuple):
            return spec
        if ":" in spec:
            return self.anchor(spec, None)
        x, y, w, h = self.nodes[spec]
        return x + w / 2, y + h / 2

    def anchor(self, spec, toward):
        if isinstance(spec, tuple):
            return spec
        id, _, side = spec.partition(":")
        x, y, w, h = self.nodes[id]
        if side:
            s, _, f = side.partition("@")
            f = float(f) if f else 0.5
            return {"l": (x, y + h * f), "r": (x + w, y + h * f), "t": (x + w * f, y), "b": (x + w * f, y + h)}[s]
        cx, cy = x + w / 2, y + h / 2
        dx, dy = toward[0] - cx, toward[1] - cy
        if dx == 0 and dy == 0:
            return cx, cy
        t = min((w / 2) / abs(dx) if dx else 1e9, (h / 2) / abs(dy) if dy else 1e9)
        return cx + dx * t, cy + dy * t

    def arrow(self, a, b, label=None, via=(), dashed=False, at=None, both=False, color=EDGE, head=True):
        via = list(via)
        p1 = self.anchor(a, via[0] if via else self.center(b))
        p2 = self.anchor(b, via[-1] if via else self.center(a))
        pts = [p1, *via, p2]
        d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        dash = ' stroke-dasharray="6 4"' if dashed else ""
        ends = (' marker-end="url(#arrow)"' if head else "") + (' marker-start="url(#arrow-start)"' if both else "")
        self.front.insert(0, f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.5"{dash}{ends}/>')
        if label:
            if at is None:
                segs = list(zip(pts, pts[1:]))
                (x1, y1), (x2, y2) = max(segs, key=lambda s: abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1]))
                at = ((x1 + x2) / 2, (y1 + y2) / 2)
            self.label(at, label)

    def label(self, at, label, size=11.5):
        rows = label.split("\n")
        w = max(len(r) for r in rows) * size * 0.55 + 10
        h = len(rows) * (size + 3) + 4
        x, y = at
        self.front.append(f'<rect x="{x - w / 2:.1f}" y="{y - h / 2:.1f}" width="{w:.1f}" height="{h:.1f}" rx="4" fill="#FFFFFF" fill-opacity=".94"/>')
        for i, r in enumerate(rows):
            self.front.append(f'<text x="{x:.1f}" y="{y - h / 2 + 2 + (i + 1) * (size + 3) - 3.5:.1f}" font-size="{size}" fill="#1F2937" text-anchor="middle">{esc(r)}</text>')

    def svg(self) -> str:
        defs = (f'<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
                f'<path d="M0,0 L10,5 L0,10 z" fill="{EDGE}"/></marker>'
                f'<marker id="arrow-start" viewBox="0 0 10 10" refX="1" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
                f'<path d="M10,0 L0,5 L10,10 z" fill="{EDGE}"/></marker></defs>')
        body = "\n".join(self.back + self.mid + self.front)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" width="{self.w}" height="{self.h}" '
                f'font-family="{FONT}">{defs}<rect width="100%" height="100%" fill="#FFFFFF"/>\n{body}\n</svg>\n')


def sequence(w, parts, steps) -> str:
    """parts: [(id, label, kind)]; steps: ('msg', a, b, text[, 'reply']) | ('self', a, text) | ('note', a, b, text) | ('sep', text)."""
    d = Diagram(w, 0)
    n, m = len(parts), 12
    colw = (w - 2 * m) / n
    xs = {p[0]: m + colw * (i + 0.5) for i, p in enumerate(parts)}
    y = 78
    for st in steps:
        kind = st[0]
        if kind == "msg":
            _, a, b, text, *opt = st
            rows = text.split("\n")
            y += 15 * len(rows)
            for i, r in enumerate(rows):
                d.front.append(f'<text x="{(xs[a] + xs[b]) / 2:.1f}" y="{y - 6 - 15 * (len(rows) - 1 - i):.1f}" font-size="11.5" fill="#1F2937" text-anchor="middle">{esc(r)}</text>')
            dash = ' stroke-dasharray="6 4"' if "reply" in opt else ""
            sx = xs[a] + (4 if xs[b] > xs[a] else -4)
            d.front.append(f'<path d="M{sx:.1f},{y} L{xs[b] - (4 if xs[b] > xs[a] else -4):.1f},{y}" stroke="{EDGE}" stroke-width="1.5"{dash} marker-end="url(#arrow)"/>')
            y += 14
        elif kind == "self":
            _, a, text = st
            x = xs[a]
            y += 8
            d.front.append(f'<path d="M{x + 4},{y} h26 v18 h-24" fill="none" stroke="{EDGE}" stroke-width="1.5" marker-end="url(#arrow)"/>')
            for i, r in enumerate(text.split("\n")):
                d.front.append(f'<text x="{x + 36}" y="{y + 13 + 14 * i}" font-size="11.5" fill="#1F2937">{esc(r)}</text>')
            y += 18 + max(0, 14 * (len(text.split(chr(10))) - 1)) + 14
        elif kind == "note":
            _, a, b, text = st
            x1, x2 = min(xs[a], xs[b]) - colw * 0.42, max(xs[a], xs[b]) + colw * 0.42
            rows = text.split("\n")
            h = 10 + 15 * len(rows)
            y += 6
            fill, stroke = KIND["note"]
            d.front.append(f'<rect x="{x1:.1f}" y="{y}" width="{x2 - x1:.1f}" height="{h}" rx="5" fill="{fill}" stroke="{stroke}"/>')
            for i, r in enumerate(rows):
                d.front.append(f'<text x="{(x1 + x2) / 2:.1f}" y="{y + 17 + 15 * i}" font-size="11.5" fill="#1F2937" text-anchor="middle">{esc(r)}</text>')
            y += h + 12
        elif kind == "sep":
            y += 14
            d.front.append(f'<line x1="{m}" y1="{y}" x2="{w - m}" y2="{y}" stroke="#94A3B8" stroke-dasharray="3 3"/>')
            d.label((w / 2, y), st[1])
            y += 16
    end = y + 10
    for (pid, label, kind) in parts:
        x = xs[pid]
        d.back.append(f'<line x1="{x}" y1="56" x2="{x}" y2="{end}" stroke="#CBD5E1" stroke-width="1.5" stroke-dasharray="4 4"/>')
        d.box(pid, x - (colw - 12) / 2, 10, colw - 12, 46, label, kind=kind, size=12.5)
    d.h = end + 10
    return d.svg()


# ======================================================================= diagrams
def context():
    d = Diagram(800, 520)
    d.box("person", 310, 10, 220, 46, "Person\nreads, copies or clears captions", "client", size=12.5)
    d.box("mic", 20, 92, 180, 84, "OBZEN mic\nXIAO ESP32-C3 + INMP441\nobzen_mic.ino · USB power\nBLE, encrypted, 64 kbit/s", "hw", size=12.5)
    d.box("phone", 280, 84, 280, 100, "Android phone · OBZEN Listen app\nFlutter UI + Bluetooth (main isolate)\nspeech recognition (worker isolate)\napp-private files: mic.json, models", "client", size=12.5)
    d.box("gh", 630, 92, 150, 84, "GitHub Releases\nmodels-indic-v1\n≈72 MB per language,\nfetched once", "ext", size=12)
    d.arrow("phone:t", "person:b", "captions")
    d.arrow("mic", "phone")
    d.arrow("gh", "phone")
    d.group(10, 236, 780, 274, "BUILD AND RELEASE · developer machine, by hand (no CI)", color="#15803D", fill="#F7FEF9")
    d.box("dev", 300, 290, 240, 96, "Developer PC\npython download_models.py\nflutter build apk --release\nArduino IDE / arduino-cli", "svc", size=12.5)
    d.box("repo", 24, 430, 220, 62, "Git repository\nbevinkumar/OBZEN-BOT\nfolder obzen-listen/", "ext", size=12.5)
    d.box("k2", 300, 430, 240, 62, "k2-fsa/sherpa-onnx releases\nEnglish ASR, punctuation,\nVAD and denoiser models", "ext", size=12.5)
    d.box("hf", 596, 430, 184, 62, "Hugging Face SPRINGLab\nIndic Zipformers (gated)\nCC BY 4.0", "ext", size=12.5)
    d.arrow("repo:t", "dev:l@0.8", "source", via=[(134, 367)], at=(160, 367))
    d.arrow("k2", "dev", "bundled models")
    d.arrow("hf:t", "dev:r@0.8", "convert", via=[(688, 367)], at=(640, 367))
    d.arrow("dev:l@0.3", "mic:b", "flash over USB", via=[(110, 319)], at=(200, 319))
    d.arrow("dev:t@0.4", "phone:b@0.4", "APK, sideloaded", at=(396, 212))
    d.arrow("dev:r@0.3", "gh:b", "upload converted models", via=[(705, 319)], at=(705, 260))
    return d.svg()


def listen_architecture():
    d = Diagram(800, 520)
    d.group(10, 20, 240, 400, "OBZEN MIC (XIAO ESP32-C3)", color="#4F46E5", fill="#F5F7FF")
    d.box("inmp", 24, 52, 212, 44, "INMP441 → I²S\n16 kHz, 32-bit stereo slots", "hw", size=12.5)
    d.box("task", 24, 112, 212, 50, "micTask (priority 5)\n80 Hz high-pass · gain MIC_SHIFT", "hw", size=12.5)
    d.box("q", 24, 178, 212, 40, "stream buffer · 1.5 s", "store", size=12.5)
    d.box("send", 24, 234, 212, 62, "sendAudio → IMA ADPCM\nBLE notify (encrypted link)\n132 B every 16 ms", "hw", size=12.5)
    d.box("ctl", 24, 312, 212, 50, "control (encrypted writes)\nlink · hello · forget", "hw", size=12.5)
    d.box("nvs", 24, 374, 212, 36, "NVS “obzen”: token · bonds", "store", size=12)
    d.arrow("inmp", "task")
    d.arrow("task", "q")
    d.arrow("q", "send")
    d.arrow("ctl", "nvs")
    d.group(270, 20, 520, 490, "PHONE · OBZEN LISTEN APP", color="#0369A1", fill="#F5FBFF")
    d.group(282, 46, 236, 454, "Main isolate", color="#0369A1", fill="#FFFFFF")
    d.box("ble", 294, 72, 212, 56, "BleLink (universal_ble)\nscan · link · hello · listen · forget", "client", size=12.5)
    d.box("sfm", 294, 148, 212, 76, "streamFromMic\nretry after 1 s, 2 s, then 3 s\n5 s without audio = lost\n→ worker through SendPort", "client", size=12.5)
    d.box("ui", 294, 244, 212, 62, "ListenScreen\nstatus · captions · copy\nlanguage picker · forget", "client", size=12.5)
    d.box("files", 294, 326, 212, 100, "App support directory\nmic.json · language.txt\nmodels-fc480-v1/ (English)\nmodels-<code>-v1/ (Indic)", "store", shape="cyl", size=12.5)
    d.box("gh", 294, 440, 212, 50, "GitHub Releases (HTTPS)\nIndic models, once each", "ext", size=12)
    d.arrow("gh", "files")
    d.group(536, 46, 242, 454, "Worker isolate (runSpeechWorker)", color="#15803D", fill="#FFFFFF")
    d.box("dec", 548, 72, 218, 40, "decodePacket → float PCM", "svc", size=12.5)
    d.box("gtcrn", 572, 130, 92, 50, "GTCRN\ndenoised copy", "svc", size=12)
    d.box("vad", 674, 130, 92, 50, "Silero VAD\nthreshold 0.5", "svc", size=12)
    d.box("asr", 548, 206, 218, 62, "Streaming ASR (sherpa-onnx)\nhears the raw audio · EN\nFastConformer or Zipformer", "svc", size=12.5)
    d.box("pun", 548, 290, 218, 40, "English punctuation + tidy", "svc", size=12.5)
    d.box("ev", 548, 352, 218, 50, "events → main isolate\nCaption · MicLevel · Detected", "svc", size=12.5)
    d.box("auto", 548, 420, 218, 66, "Auto-detect: 5 recognisers on\nfirst 8 s, best mean log-prob;\n>30 % Latin letters → English", "note", size=12)
    d.arrow("send:r", "ble:l@0.4", via=[(262, 265), (262, 94)])
    d.arrow("ble:l@0.8", "ctl:r", via=[(274, 117), (274, 337)], both=True)
    d.arrow("ble", "sfm")
    d.arrow("sfm:r@0.3", "dec:l", via=[(527, 171), (527, 92)])
    d.arrow("dec:b@0.4", "gtcrn:t")
    d.arrow("gtcrn", "vad")
    d.arrow("vad:b", "asr:t@0.83", "line ends", at=(722, 193))
    d.arrow("dec:b@0.04", "asr:t@0.04")
    d.arrow("asr", "pun")
    d.arrow("pun", "ev")
    d.arrow("ev:l", "ui:r@0.6", via=[(530, 377), (530, 281)])
    d.arrow("files:r@0.75", "asr:l@0.8", dashed=True, via=[(540, 401), (540, 256)])
    return d.svg()


def listen_link():
    return sequence(800, [
        ("user", "Person", "client"),
        ("app", "App · BleLink", "client"),
        ("os", "Android\nBluetooth", "ext"),
        ("mic", "Mic firmware\nobzen_mic.ino", "hw"),
        ("nvs", "Mic NVS\n“obzen”", "store"),
    ], [
        ("sep", "First setup"),
        ("msg", "user", "app", "Set up my mic"),
        ("msg", "app", "mic", "scan for the service UUID (20 s)"),
        ("msg", "mic", "app", "advertisement OBZEN-Mic-XXXX", "reply"),
        ("msg", "app", "mic", "connect (12 s timeout)"),
        ("msg", "app", "os", "pair()"),
        ("msg", "os", "user", "“Pair with OBZEN-Mic-XXXX?”", "reply"),
        ("msg", "user", "os", "Pair"),
        ("msg", "os", "mic", "bond: LE Secure Connections, Just Works"),
        ("msg", "app", "mic", "discover · MTU 247 · subscribe to control"),
        ("msg", "app", "mic", "write “link <pairing code> <32-hex token>”"),
        ("msg", "mic", "nvs", "store token"),
        ("msg", "mic", "app", "notify “linked OBZEN-Mic-XXXX”", "reply"),
        ("self", "app", "save mic.json, disconnect"),
        ("note", "app", "mic", "wrong code → “wrong-code”, then “wait” for 3 s"),
        ("sep", "Every listening session"),
        ("msg", "app", "mic", "connect · discover · subscribe to control"),
        ("msg", "app", "mic", "write “hello <token>”"),
        ("msg", "mic", "app", "notify “ok <name>”, stops advertising", "reply"),
        ("msg", "app", "mic", "subscribe to audio"),
        ("msg", "mic", "app", "132-byte ADPCM packet every 16 ms", "reply"),
        ("note", "app", "mic", "token unknown → “unlinked”: the app asks to forget and set up again"),
    ])


def listen_states():
    d = Diagram(800, 340)
    S = lambda id, x, y, w, label: d.box(id, x, y, w, 42, label, "state", shape="pill", size=12.5)
    S("idle", 20, 130, 110, "idle")
    S("prep", 190, 130, 130, "preparing")
    S("conn", 380, 130, 130, "connecting")
    S("lis", 580, 40, 160, "listening")
    S("rec", 580, 220, 160, "reconnecting")
    S("stop", 380, 270, 130, "stopping")
    d.arrow("idle", "prep", "tap mic /\nopen app", at=(160, 112))
    d.arrow("prep", "conn", "models ready,\nworker up", at=(350, 112))
    d.arrow("conn:t@0.7", "lis:l", "first packet", at=(510, 61), via=[(471, 61)])
    d.arrow("conn:b@0.7", "rec:l", "attempt failed", at=(512, 241), via=[(471, 241)])
    d.arrow("lis:b@0.3", "rec:t@0.3", "drop · 5 s silence\nBluetooth off", at=(566, 150))
    d.arrow("rec:t@0.75", "lis:b@0.75", "first packet", at=(738, 160))
    d.arrow("lis:r", "stop:r", "tap stop", via=[(776, 61), (776, 291)], at=(640, 291))
    d.arrow("stop:l", "idle:b", "worker finished", via=[(75, 291)], at=(230, 291))
    d.box("n", 20, 20, 300, 52, "Errors, unlinked mic, app paused or detached:\nany state → idle (finished lines are kept)", "note", size=12)
    return d.svg()


def local_data():
    d = Diagram(800, 330)
    d.group(10, 10, 450, 310, "PHONE · app support directory (private to the app)", color="#0369A1", fill="#F5FBFF")
    d.table("mj", 26, 44, 418, "mic.json  (deleted by Forget)", [("name", "OBZEN-Mic-XXXX"), ("deviceId", "platform Bluetooth id (address on Android)"),
                                                                ("token", "32 hex characters · the secret")], key_w=100)
    d.table("lt", 26, 146, 418, "language.txt", [("code", "en · hi · te · ta · kn · ml · auto  (missing → en)")], key_w=100)
    d.table("md", 26, 206, 418, "model folders  (kept by Forget)", [("models-fc480-v1/", "8 English files copied from the APK"),
                                                                     ("models-<code>-v1/", "4 files per Indic language, downloaded")], key_w=150)
    d.group(480, 10, 310, 310, "MIC · ESP32 flash", color="#4F46E5", fill="#F5F7FF")
    d.table("nv", 496, 44, 278, "NVS namespace “obzen”", [("token", "32 hex · empty = not linked")], key_w=80)
    d.box("bond", 496, 110, 278, 40, "Bluetooth bonding keys (NimBLE)", "hw", size=12.5)
    d.box("code", 496, 166, 278, 56, "PAIR_CODE, MIC_SLOT, MIC_SHIFT\ncompiled in from config.h", "hw", size=12.5)
    d.box("reset", 496, 238, 278, 68, "Erased by “forget” or holding\nBOOT for 5 s; PAIR_CODE stays\n(it is in the firmware)", "note", size=12)
    d.arrow("mj:r@0.83", "nv:l@0.6", "must match", dashed=True, both=True, at=(470, 90), via=[(470, 117), (470, 77)])
    return d.svg()


def packet():
    d = Diagram(800, 230)
    cells = [("byte 0", "seq", "u8, wraps at 256\n(ignored by the app)", 110), ("byte 1", "step index", "u8, 0–88", 110),
             ("bytes 2–3", "predictor", "int16 little-endian", 150), ("bytes 4–131", "256 ADPCM codes", "4 bits each, low nibble first", 390)]
    x = 20
    fill, stroke = KIND["hw"]
    for top, name, sub, w in cells:
        d.mid.append(f'<rect x="{x}" y="40" width="{w}" height="64" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        d.mid.append(f'<text x="{x + w / 2}" y="30" font-size="11.5" fill="{MUTED}" text-anchor="middle">{esc(top)}</text>')
        d.lines(x + w / 2, 72, f"{name}\n{sub}", size=13)
        x += w
    d.box("z", 410, 140, 370, 74, "Byte 4 + k holds samples 2k (low nibble)\nand 2k + 1 (high nibble).\nEach packet carries the decoder state it starts from:\na lost packet costs 16 ms and never garbles the next.", "note", size=12)
    d.box("t", 20, 140, 370, 74, "132 bytes = 16 ms of 16 kHz mono audio\n62.5 notifications a second · 64 kbit/s of codes\nneeds ATT MTU ≥ 135 (firmware asks 247)", "note", size=12)
    return d.svg()


def language_auto():
    d = Diagram(800, 760)
    X, W = 170, 320
    steps = [
        ("a", 20, 50, "Listening starts with Auto-detect\nall 5 Indic recognisers loaded", "client"),
        ("b", 92, 50, "From the first speech, hold the audio\nand run all 5 recognisers on it", "svc"),
        ("c", 164, 56, "8 s of speech heard, 60 s held,\nor the session finishing?", "dec"),
        ("e", 244, 50, "Winner = highest mean token\nlog-probability (ys_probs)", "svc"),
        ("f", 316, 50, "Winner's text more than\n30 % Latin letters?", "dec"),
        ("g", 390, 50, "Replay the held audio in that language\nsend Detected → name beside the mic", "svc"),
        ("h", 466, 56, "A line of 2 s or more finishes. Its score\nbelow switchBelow[current]?", "dec"),
        ("i", 548, 50, "All 5 recognisers transcribe\nthe held line again", "svc"),
        ("j", 622, 56, "Winner differs from the current language\nand passes its own threshold?", "dec"),
        ("k", 702, 46, "Switch: rewrite the line, send Detected", "svc"),
    ]
    for id, y, h, label, kind in steps:
        d.box(id, X, y, W, h, label, kind, size=12.5)
    seq = [s[0] for s in steps]
    for a, b in zip(seq, seq[1:]):
        d.arrow(f"{a}:b", f"{b}:t", "yes" if a in "chj" else ("no" if a == "f" else None))
    d.box("eng", 560, 316, 200, 50, "English\n(recogniser loaded now)", "svc", size=12.5)
    d.arrow("f:r", "eng:l", "yes")
    d.arrow("eng:b", "g:r", via=[(660, 415)])
    d.arrow("c:l", "b:l", "no: keep holding", via=[(130, 192), (130, 117)], at=(110, 155))
    d.box("stay", 560, 474, 200, 40, "Keep the current language", "svc", size=12.5)
    d.arrow("h:r", "stay:l", "no")
    d.arrow("j:r", "stay:b", "no", via=[(660, 650)])
    d.box("n", 560, 696, 220, 58, "Thresholds (switchBelow): en −0.327,\nhi −0.651, te −0.569, ta −0.489,\nkn −0.534, ml −0.573", "note", size=11.5)
    d.box("n2", 20, 230, 130, 110, "Mostly-Latin\nwinner:\nEnglish uses its\nown score test\nwhen rechecking", "note", size=11.5)
    return d.svg()


def delivery():
    d = Diagram(800, 470)
    lanes = [
        ("LISTEN APP", 10, "#0369A1", [("python\ndownload_models.py", "client"), ("flutter analyze\nflutter test", "client"),
                                       ("flutter build apk --release\n--split-per-abi", "client"), ("app-arm64-v8a-release.apk\ndebug-signed · sideload", "client")]),
        ("MIC FIRMWARE", 120, "#4F46E5", [("copy config.example.h\nto config.h, set PAIR_CODE", "hw"), ("esp32 core 4.0.0\nboard XIAO_ESP32C3", "hw"),
                                          ("compile + upload\n(IDE or arduino-cli)", "hw"), ("Serial 115200\nreport every 2 s", "hw")]),
        ("INDIC MODELS", 230, "#B45309", [("SPRINGLab .pt\n(Hugging Face, gated)", "ext"), ("spring_to_ckpt.py\n→ epoch-99.pt", "store"),
                                          ("icefall export-onnx-streaming\nchunk 32 · left context 128", "store"), ("upload <code>-asr-* files\nrelease models-indic-v1", "store")]),
        ("DOCUMENTATION", 340, "#15803D", [("edit docs/*.md\nand the code", "svc"), ("gen_api_reference.py\n--check", "svc"),
                                           ("diagrams.py\nbuild_pdf.py", "svc"), ("docs-output/\nOBZEN Listen … .pdf", "svc")]),
    ]
    for name, y, color, steps in lanes:
        d.group(10, y, 780, 100, name, color=color)
        for i, (label, kind) in enumerate(steps):
            d.box(f"{name}{i}", 30 + i * 190, y + 32, 172, 56, label, kind, size=12)
            if i:
                d.arrow(f"{name}{i - 1}", f"{name}{i}")
    return d.svg()


DIAGRAMS = {
    "context": context,
    "architecture": listen_architecture,
    "link-sequence": listen_link,
    "session-states": listen_states,
    "local-data": local_data,
    "audio-packet": packet,
    "language-auto": language_auto,
    "delivery": delivery,
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.svg"):
        if old.stem not in DIAGRAMS:
            old.unlink()
    for name, fn in DIAGRAMS.items():
        (OUT / f"{name}.svg").write_text(fn(), encoding="utf-8")
    print(f"Wrote {len(DIAGRAMS)} diagrams to docs/diagrams")


if __name__ == "__main__":
    main()
