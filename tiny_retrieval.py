"""Small CPU baselines trained on ticket text only. No pretrained weights required."""
import argparse
import hashlib
import json
import math
import re
import time
from collections import Counter
from pathlib import Path

import torch
from torch import nn
from torch.nn import functional as F

from ticket_data import DEFAULT_CSV, TicketDataset, split_tickets


def words(text):
    return re.findall(r"\b\w{2,}\b", text.casefold())


class Tokenizer:
    def __init__(self, vocabulary):
        self.vocabulary = vocabulary

    def batch(self, texts, width):
        ids = torch.zeros((len(texts), width), dtype=torch.long)
        for i, text in enumerate(texts):
            indices = [self.vocabulary[w] for w in words(text) if w in self.vocabulary][:width]
            if indices:
                ids[i, :len(indices)] = torch.tensor(indices)
        return ids


class TicketEncoder(nn.Module):
    """Learn a shared embedding from title/body pairs using in-batch negatives."""
    def __init__(self, size, dim=64):
        super().__init__()
        self.embedding = nn.Embedding(size, dim, padding_idx=0)
        self.register_buffer("idf", torch.zeros(size))

    def forward(self, ids):
        weights = self.idf[ids].unsqueeze(-1)
        return F.normalize((self.embedding(ids) * weights).sum(dim=1), dim=-1)


class PairEncoder(nn.Module):
    """Joint self-attention over both texts. Use token overlap as an additional feature."""
    def __init__(self, encoder):
        super().__init__()
        self.encoder = encoder
        self.project = nn.Linear(64, 32)
        self.segment = nn.Embedding(2, 32)
        self.match = nn.Embedding(2, 32)
        self.attention = nn.TransformerEncoderLayer(32, 2, 64, dropout=0.1, batch_first=True)
        self.output = nn.Linear(32, 1)

    def forward(self, query, passage):
        overlap = (query.unsqueeze(2) == passage.unsqueeze(1)) & (query.unsqueeze(2) != 0)
        matches = torch.cat([overlap.any(2), overlap.any(1)], dim=1)
        ids = torch.cat([query, passage], dim=1)
        segments = torch.cat([torch.zeros_like(query), torch.ones_like(passage)], dim=1)
        tokens = self.project(self.encoder.embedding(ids))
        tokens = tokens + self.segment(segments) + self.match(matches.long())
        mask = ids.eq(0)
        mask[:, 0] &= ~mask.all(dim=1)
        hidden = self.attention(tokens, src_key_padding_mask=mask)
        pooled = hidden.masked_fill(mask.unsqueeze(-1), 0).sum(1) / (~mask).sum(1, keepdim=True)
        return self.output(pooled).squeeze(1)


def fingerprint(train):
    key = hashlib.sha256()
    for ticket in train:
        key.update(f"{ticket['ticket_id']}\0{ticket['text']}\0".encode())
    return key.hexdigest()


def fit(train, seed, output):
    torch.manual_seed(seed)
    torch.set_num_threads(min(4, torch.get_num_threads()))
    started = time.perf_counter()
    titles, bodies, counts = [], [], Counter()
    for ticket in train:
        title, _, body = ticket["text"].removeprefix("Subject: ").partition("\nBody: ")
        counts.update(set(words(title + " " + body)))
        if title.strip() and body.strip():
            titles.append(title)
            bodies.append(body)

    terms = sorted(w for w, n in counts.items() if 2 <= n < len(train) * 0.4)
    vocabulary = {word: i for i, word in enumerate(terms, 1)}
    tokenizer = Tokenizer(vocabulary)
    x = tokenizer.batch(titles, 12)
    y = tokenizer.batch(bodies, 48)
    valid = (x != 0).any(1) & (y != 0).any(1)
    x, y = x[valid], y[valid]
    if len(x) < 128:
        raise ValueError("Too few nonempty title/body pairs")

    encoder = TicketEncoder(len(terms) + 1)
    encoder.idf[1:] = torch.tensor([math.log((1 + len(train)) / (1 + counts[w])) for w in terms])
    optimizer = torch.optim.AdamW(encoder.parameters(), lr=0.025)
    for epoch in range(4):
        for batch in torch.randperm(len(x)).split(128):
            a, b = encoder(x[batch]), encoder(y[batch])
            scores = a @ b.T / 0.08
            labels = torch.arange(len(batch))
            loss = (F.cross_entropy(scores, labels) + F.cross_entropy(scores.T, labels)) / 2
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()

    encoder.requires_grad_(False)
    pair = PairEncoder(encoder)
    optimizer = torch.optim.AdamW([p for p in pair.parameters() if p.requires_grad], lr=0.002)
    # Use one matched and one mismatched body per title. Some negatives are
    # nearest neighbours within the batch, which can include false negatives.
    for batch in torch.randperm(len(x))[:6144].split(64):
        if len(batch) < 2:
            continue
        a, b = x[batch], y[batch, :32]
        scores = encoder(a) @ encoder(b).T
        scores.fill_diagonal_(-torch.inf)
        negatives = b.roll(1, dims=0)
        negatives[::2] = b[scores.argmax(dim=1)[::2]]
        logits = pair(torch.cat([a, a]), torch.cat([b, negatives]))
        labels = torch.cat([torch.ones(len(batch)), torch.zeros(len(batch))])
        loss = F.binary_cross_entropy_with_logits(logits, labels)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()

    output.mkdir(exist_ok=True, parents=True)
    metadata = {"train_sha256": fingerprint(train), "seed": seed, "train_count": len(train), "pairs": len(x),
                "vocabulary": vocabulary, "parameters": sum(p.numel() for p in pair.parameters()),
                "fit_seconds": round(time.perf_counter() - started, 2)}
    torch.save(pair.state_dict(), output / "tiny.pt")
    (output / "tiny.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    print({k: v for k, v in metadata.items() if k != "vocabulary"})


class TinyModel:
    def __init__(self, directory, train=None):
        root = Path(directory)
        metadata = json.loads((root / "tiny.json").read_text(encoding="utf-8"))
        if train is not None and metadata["train_sha256"] != fingerprint(train):
            raise ValueError("Train the tiny model on the same split, seed and history size as the index")
        self.tokenizer = Tokenizer(metadata["vocabulary"])
        self.pair = PairEncoder(TicketEncoder(len(self.tokenizer.vocabulary) + 1))
        self.pair.load_state_dict(torch.load(root / "tiny.pt", weights_only=True, map_location="cpu"))
        self.pair.eval()

    @torch.inference_mode()
    def encode(self, texts):
        ids = self.tokenizer.batch(texts, 64)
        return torch.cat([self.pair.encoder(part) for part in ids.split(256)]).numpy()

    @torch.inference_mode()
    def predict(self, pairs):
        queries, passages = zip(*pairs)
        a = self.tokenizer.batch(queries, 12)
        b = self.tokenizer.batch(passages, 32)
        result = self.pair(a, b).sigmoid()
        return result.masked_fill(~a.any(1) | ~b.any(1), 0).numpy()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input_csv", default=DEFAULT_CSV)
    parser.add_argument("--output", type=Path, default=Path("models/tiny"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--history_size", type=int)
    args = parser.parse_args()
    if args.history_size is not None and args.history_size < 1:
        parser.error("Choose a positive --history_size")
    dataset = TicketDataset(args.input_csv)
    train = split_tickets(dataset.load_ticket(include_history=True), args.seed)["train"]
    fit(train[:args.history_size], args.seed, args.output)
