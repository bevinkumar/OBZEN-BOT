# Turns a SPRINGLab TorchScript model back into an icefall checkpoint (epoch-99.pt), so icefall's own
# export-onnx-streaming.py can export it for sherpa-onnx.
#   python spring_to_ckpt.py <jit .pt> <out dir>
import os, sys

import torch

jit, out = sys.argv[1], sys.argv[2]
sd = torch.jit.load(jit, map_location="cpu").state_dict()
model = {}
for k, v in sd.items():
    if k.startswith("encoder.encoder_embed."):  # The streaming wrapper's copy of encoder_embed: must match the real one
        assert torch.equal(v, sd[k[len("encoder."):]]), k
        continue
    if k.startswith("encoder.encoder."):
        k = k[len("encoder."):]
    model[k] = v
os.makedirs(out, exist_ok=True)
torch.save({"model": model}, os.path.join(out, "epoch-99.pt"))
print(len(model), "tensors ->", out)
