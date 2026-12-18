"""Download the speech models into app/assets/models (about 150 MB, once)."""

from pathlib import Path
from urllib.request import urlopen
import shutil
import tarfile

MODELS = Path(__file__).resolve().parent / "app" / "assets" / "models"
RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
ASR = "sherpa-onnx-nemo-streaming-fast-conformer-transducer-en-480ms-int8"
PUNCT = "sherpa-onnx-online-punct-en-2024-08-06"

# Archive URL -> {name inside the archive: name in assets}
ARCHIVES = {
    f"{RELEASES}/asr-models/{ASR}.tar.bz2": {
        f"{ASR}/encoder.int8.onnx": "asr-encoder.int8.onnx",
        f"{ASR}/decoder.int8.onnx": "asr-decoder.int8.onnx",
        f"{ASR}/joiner.int8.onnx": "asr-joiner.int8.onnx",
        f"{ASR}/tokens.txt": "asr-tokens.txt",
    },
    f"{RELEASES}/punctuation-models/{PUNCT}.tar.bz2": {
        f"{PUNCT}/model.int8.onnx": "punct.int8.onnx",
        f"{PUNCT}/bpe.vocab": "punct-bpe.vocab",
    },
}
FILES = {
    "silero_vad.onnx": f"{RELEASES}/asr-models/silero_vad.onnx",
    "gtcrn_simple.onnx": f"{RELEASES}/speech-enhancement-models/gtcrn_simple.onnx",
}


def have(name):
    target = MODELS / name
    return target.is_file() and target.stat().st_size > 0


def save(stream, name):
    temporary = MODELS / f"{name}.part"
    with open(temporary, "wb") as out:
        shutil.copyfileobj(stream, out)
    temporary.replace(MODELS / name)


def main():
    MODELS.mkdir(parents=True, exist_ok=True)
    for url, wanted in ARCHIVES.items():
        if all(have(name) for name in wanted.values()):
            continue
        print(f"Downloading {url.rsplit('/', 1)[1]}", flush=True)
        with urlopen(url, timeout=60) as response, tarfile.open(fileobj=response, mode="r|bz2") as archive:
            for member in archive:
                if member.name.lstrip("./") in wanted:
                    save(archive.extractfile(member), wanted[member.name.lstrip("./")])
        missing = [name for name in wanted.values() if not have(name)]
        if missing:
            raise SystemExit(f"Archive did not contain {missing}")
    for name, url in FILES.items():
        if not have(name):
            print(f"Downloading {name}", flush=True)
            with urlopen(url, timeout=60) as response:
                save(response, name)
    print("Models ready in", MODELS)


if __name__ == "__main__":
    main()
