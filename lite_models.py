"""Small multilingual ONNX presets. Download just the tokenizer and quantized graph."""
import argparse
from pathlib import Path

import numpy as np

PRESETS = {
    "bekko32": "hotchpotch/bekko-static-embedding-v1",
    "granite": "onnx-community/granite-embedding-97m-multilingual-r2-ONNX",
    "horizon": "Horizon-Labs/multilingual-reranker-small",
}


STATIC_GRAPH = "onnx/model_int8_dim32.onnx"
QUANTIZED_GRAPH = "onnx/model_quantized.onnx"


def download(name):
    from huggingface_hub import hf_hub_download
    graph = STATIC_GRAPH if name == "bekko32" else QUANTIZED_GRAPH
    for filename in ["tokenizer.json", graph]:
        hf_hub_download(PRESETS[name], filename, local_dir=f"models/{name}")


class OnnxModel:
    """Bekko static vectors, Granite CLS embeddings or Horizon pair logits. CPU only, dynamic padding."""
    def __init__(self, path):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        path = Path(path)
        self.static = (path / STATIC_GRAPH).exists()
        graph = STATIC_GRAPH if self.static else QUANTIZED_GRAPH
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        pad = self.tokenizer.token_to_id("<pad>")
        if pad is None:
            pad = self.tokenizer.token_to_id("[PAD]")
        self.tokenizer.enable_padding(pad_id=pad if pad is not None else 0)
        self.tokenizer.enable_truncation(max_length=256)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        self.session = ort.InferenceSession(str(path / graph), options,
                                            providers=["CPUExecutionProvider"])

    def forward(self, items):
        encoded = self.tokenizer.encode_batch(items, add_special_tokens=not self.static)
        ids = np.array([item.ids for item in encoded], dtype=np.int64)
        inputs = {"input_ids": ids,
                  "attention_mask": np.array([item.attention_mask for item in encoded], dtype=np.int64),
                  "token_type_ids": np.array([item.type_ids for item in encoded], dtype=np.int64),
                  "position_ids": np.tile(np.arange(ids.shape[1], dtype=np.int64), (len(ids), 1))}
        return self.session.run(None, {spec.name: inputs[spec.name] for spec in self.session.get_inputs()})[0]

    def encode(self, texts):
        output = self.forward(texts)
        if output.ndim == 3:
            output = output[:, 0, :]
        if output.ndim != 2 or output.shape[1] < 2:
            raise ValueError("Expected embeddings. Check the embedding model path.")
        return output

    def predict(self, pairs):
        output = self.forward(pairs).reshape(-1)
        if len(output) != len(pairs):
            raise ValueError("Expected one logit per pair")
        return 1 / (1 + np.exp(-np.clip(output, -60, 60)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", choices=list(PRESETS))
    for model in parser.parse_args().models:
        download(model)
