"""用 CKIP(中研院)NER 模型找中文人名。在本機 CPU 執行。"""
import json
import re
from functools import lru_cache
from pathlib import Path

MODELS = Path(__file__).resolve().parent.parent / "models"
CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
# 連續幾行含中文的段落。純英文和程式碼不送進模型,省時間也少誤判。
BLOCK = re.compile(rf"(?:^[^\n]*[{CJK}][^\n]*\n?)+", re.M)
NAME = re.compile(rf"[{CJK}](?:.*[{CJK}])?", re.S)
WINDOW, OVERLAP = 400, 40


class Ner:
    def __init__(self, name):
        import onnxruntime as ort
        d = MODELS / name
        if not (d / "model.onnx").is_file():
            raise ValueError(f"找不到模型 {d}/model.onnx")
        self.session = ort.InferenceSession(str(d / "model.onnx"), providers=["CPUExecutionProvider"])
        labels = json.loads((d / "config.json").read_text("utf-8"))["id2label"]
        self.tags = {int(i): x[0] for i, x in labels.items() if x.endswith("-PERSON")}
        self.vocab = {w: i for i, w in enumerate((d / "vocab.txt").read_text("utf-8").split("\n"))}
        # 對話歷史每輪都會重送,快取結果。只在記憶體。
        self.find = lru_cache(4096)(self._find)

    def _find(self, text):
        spans = []
        for block in BLOCK.finditer(text):
            a, end = block.span()
            while True:
                b = min(a + WINDOW, end)
                spans += [(a + x, a + y) for x, y in self._window(text[a:b])]
                if b == end:
                    break
                a = b - OVERLAP
        return tuple(spans)

    def _window(self, text):
        import numpy as np
        v, unk = self.vocab, self.vocab["[UNK]"]
        # CKIP 是一個字一個 token,所以位置和原文一對一
        ids = np.array([[v["[CLS]"], *(v.get(c, v.get(c.lower(), unk)) for c in text), v["[SEP]"]]], dtype=np.int64)
        logits = self.session.run(None, {"input_ids": ids, "attention_mask": np.ones_like(ids)})[0]
        spans, open_ = [], False
        for i, label in enumerate(logits[0][1:-1].argmax(-1)):
            tag = self.tags.get(int(label))
            if tag and open_ and tag in "IE":
                spans[-1][1] = i + 1
            elif tag:
                spans.append([i, i + 1])
            open_ = bool(tag)
        for a, b in spans:
            m = NAME.search(text[a:b])
            if m:
                yield a + m.start(), a + m.end()


load = lru_cache(None)(Ner)
