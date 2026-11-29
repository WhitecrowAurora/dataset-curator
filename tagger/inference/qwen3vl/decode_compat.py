"""Fixed-shape graph inputs and KV updates without a Triton dependency."""
from __future__ import annotations

import torch


class DecodeInputs:
    def __init__(self, device, batch):
        self.host = torch.empty(4, batch, dtype=torch.long, pin_memory=True)
        self.metadata = torch.empty(4, batch, device=device, dtype=torch.long)
        self.ids = self.metadata[0, :, None]
        self.positions = self.metadata[1].view(1, batch, 1).expand(3, -1, -1)
        self.kv_positions = torch.empty(batch, device=device, dtype=torch.long)
        self.valid = torch.empty(batch, 1, device=device, dtype=torch.bool)
        self.length = None

    def upload(self, ids, positions, lengths, active):
        self.host.copy_(torch.tensor([ids, positions, lengths, active], dtype=torch.long))
        self.metadata.copy_(self.host)

    def prepare(self, storage):
        self.valid.copy_(self.metadata[3, :, None])
        self.kv_positions.copy_(torch.where(self.valid[:, 0], self.metadata[2], 0))
        index = self.kv_positions[:, None]
        storage.valid.scatter_(1, index, storage.valid.gather(1, index) | self.valid)


class GraphCache:
    def __init__(self, storage, positions, enabled, length, span):
        self.storage, self.positions, self.enabled = storage, positions, enabled
        self.span, self.length = span, 0

    def prepare(self, valid):
        return self.storage.valid[:, None, None, :self.span]

    def write(self, layer, key, value):
        k, v = self.storage.key[layer], self.storage.value[layer]
        index = self.positions[:, None, None, None].expand_as(key)
        enabled = self.enabled[:, None, None, None]
        # Inactive slots retain their KV data, including position zero. All
        # indices have a fixed shape so capture never needs a host-side count.
        k.scatter_(2, index, torch.where(enabled, key, k.gather(2, index)))
        v.scatter_(2, index, torch.where(enabled, value, v.gather(2, index)))
        return k[:, :, :self.span], v[:, :, :self.span]


def copy_logits(source, destination, active):
    destination.copy_(torch.where(active[:, None], source, destination))
