"""把 CKIP NER 轉成 int8 ONNX。models/ 還在就不用跑。

在另外的 venv 執行:pip install torch 'transformers<5' onnx onnxruntime
用法:python build_ner.py <下載資料夾> <輸出資料夾>
下載資料夾要有 config.json、vocab.txt、pytorch_model.bin,來源:
  base  huggingface.co/ckiplab/bert-base-chinese-ner  50c5afc0a0131e8ab93f54d9ebf9575af04c22d5
        sha256 f63373ccef4de549747b36a267f81eea553ecfa3476e2726ad689e430ddff491
  tiny  huggingface.co/ckiplab/bert-tiny-chinese-ner  a18df36c7f73ae3329877506be48a86c09599e8d
        sha256 b42dfb2bf2752be7885dcbd0fbf8b2954bd07948645925df1ba569514c6f4a7e
"""
import shutil
import sys
import tempfile
from pathlib import Path

import torch
from onnxruntime.quantization import QuantType, quantize_dynamic
from transformers import BertConfig, BertForTokenClassification


class Logits(torch.nn.Module):
    def __init__(self, net):
        super().__init__()
        self.net = net

    def forward(self, ids, mask):
        return self.net(input_ids=ids, attention_mask=mask).logits


src, dst = map(Path, sys.argv[1:3])
dst.mkdir(parents=True, exist_ok=True)
cfg = BertConfig.from_pretrained(src)
cfg._attn_implementation = "eager"
net = BertForTokenClassification(cfg)
missing = net.load_state_dict(torch.load(src / "pytorch_model.bin", map_location="cpu", weights_only=True),
                              strict=False).missing_keys
assert not missing, missing
x = torch.ones(2, 16, dtype=torch.long)
names = ["input_ids", "attention_mask"]
with tempfile.TemporaryDirectory() as tmp:
    torch.onnx.export(Logits(net.eval()), (x, x), f"{tmp}/m.onnx", input_names=names, output_names=["logits"],
                      dynamic_axes={n: {0: "b", 1: "s"} for n in [*names, "logits"]}, opset_version=17, dynamo=False)
    quantize_dynamic(f"{tmp}/m.onnx", dst / "model.onnx", weight_type=QuantType.QInt8)
for f in ("config.json", "vocab.txt"):
    shutil.copy(src / f, dst / f)
