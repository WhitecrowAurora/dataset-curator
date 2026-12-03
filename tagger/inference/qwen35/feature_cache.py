"""Bounded processor-input and shared-prefix caches for the Native Torii engine."""
from __future__ import annotations

import copy
import hashlib
import threading
from collections import OrderedDict


class PreparedInputCache:
    MAX_BYTES = 128 * 1024 * 1024
    MAX_ENTRIES = 8

    def __init__(self, enabled=False):
        self._lock = threading.RLock()
        self._entries = OrderedDict()
        self._bytes = 0
        self._enabled = bool(enabled)
        self.hits = self.misses = 0

    @staticmethod
    def key(image, system, prompt, max_pixels):
        digest = hashlib.sha256()
        digest.update(str((image.mode, image.size, system, prompt, max_pixels)).encode("utf-8"))
        digest.update(image.tobytes())
        return digest.digest()

    @staticmethod
    def _size(inputs):
        return sum(value.numel() * value.element_size()
                   for value in inputs.values() if hasattr(value, "numel"))

    def get(self, key):
        with self._lock:
            if not self._enabled:
                return None
            value = self._entries.get(key)
            if value is None:
                self.misses += 1
                return None
            self._entries.move_to_end(key)
            self.hits += 1
            return value[0]

    def put(self, key, inputs):
        size = self._size(inputs)
        if size <= 0 or size > self.MAX_BYTES:
            return
        with self._lock:
            if not self._enabled:
                return
            previous = self._entries.pop(key, None)
            if previous:
                self._bytes -= previous[1]
            self._entries[key] = (inputs, size)
            self._bytes += size
            while self._bytes > self.MAX_BYTES or len(self._entries) > self.MAX_ENTRIES:
                _, (_, removed_size) = self._entries.popitem(last=False)
                self._bytes -= removed_size

    def configure(self, enabled):
        with self._lock:
            self._enabled = bool(enabled)
            if not self._enabled:
                self._entries.clear()
                self._bytes = 0

    def snapshot(self):
        with self._lock:
            return {"enabled": self._enabled, "entries": len(self._entries),
                    "bytes": self._bytes, "hits": self.hits, "misses": self.misses}


class PrefixKVCache:
    """Hold one shared text-prefix state; each inference receives a private clone."""

    def __init__(self, enabled=False):
        self._lock = threading.RLock()
        self._enabled = bool(enabled)
        self._key = None
        self._state = None
        self.hits = self.misses = self.skips = 0

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    def get(self, key):
        with self._lock:
            if not self._enabled:
                return None
            if key != self._key or self._state is None:
                self.misses += 1
                return None
            self.hits += 1
            return copy.deepcopy(self._state)

    def put(self, key, state):
        with self._lock:
            if self._enabled:
                self._key, self._state = key, copy.deepcopy(state)

    def skipped(self):
        with self._lock:
            self.skips += 1

    def configure(self, enabled):
        with self._lock:
            self._enabled = bool(enabled)
            if not self._enabled:
                self._key = self._state = None

    def snapshot(self):
        with self._lock:
            return {"enabled": self._enabled, "cached": self._state is not None,
                    "hits": self.hits, "misses": self.misses, "skips": self.skips}


def prefill(engine, inputs, positions, histories, sizes):
    """Reuse an exact text-only prefix only when the current batch is aligned."""
    from transformers import DynamicCache

    model = engine.model

    def regular_prefill():
        source = DynamicCache(config=model.config)
        output = model(**inputs, position_ids=positions, past_key_values=source,
                       use_cache=True, logits_to_keep=1)
        return source, output, False

    if not engine.prefix_cache.enabled:
        return regular_prefill()
    if not sizes or len(set(sizes)) != 1 or len(set(map(len, histories))) != 1:
        engine.prefix_cache.skipped()
        return regular_prefill()

    try:
        prefix_lengths = [tokens.index(engine.vision_start_token) for tokens in histories]
    except ValueError:
        engine.prefix_cache.skipped()
        return regular_prefill()
    if len(set(prefix_lengths)) != 1 or prefix_lengths[0] <= 0:
        engine.prefix_cache.skipped()
        return regular_prefill()

    prefix_length = prefix_lengths[0]
    prefix_tokens = tuple(histories[0][:prefix_length])
    if any(tuple(tokens[:prefix_length]) != prefix_tokens for tokens in histories[1:]):
        engine.prefix_cache.skipped()
        return regular_prefill()

    key = (prefix_tokens, str(engine.device), str(engine.dtype))
    source = engine.prefix_cache.get(key)
    hit = source is not None
    if not hit:
        prefix_ids = inputs["input_ids"][:1, :prefix_length]
        prefix_positions = positions[:, :1, :prefix_length]
        prefix_mask = inputs.get("attention_mask")
        if prefix_mask is not None:
            prefix_mask = prefix_mask[:1, :prefix_length]
        source = DynamicCache(config=model.config)
        model(input_ids=prefix_ids, attention_mask=prefix_mask,
              position_ids=prefix_positions, past_key_values=source,
              use_cache=True, logits_to_keep=1)
        engine.prefix_cache.put(key, source)
    if len(histories) > 1:
        # DynamicCache.batch_repeat_interleave currently omits Qwen3.5 linear
        # attention layers. Reordering each row to cache row 0 duplicates both
        # ordinary KV tensors and the linear layers' recurrent/conv states.
        indices = inputs["input_ids"].new_zeros(len(histories))
        source.reorder_cache(indices)

    suffix_inputs = dict(inputs)
    suffix_inputs["input_ids"] = inputs["input_ids"][:, prefix_length:]
    if "mm_token_type_ids" in suffix_inputs:
        suffix_inputs["mm_token_type_ids"] = inputs["mm_token_type_ids"][:, prefix_length:]
    output = model(**suffix_inputs, position_ids=positions[:, :, prefix_length:],
                   past_key_values=source, use_cache=True, logits_to_keep=1)
    return source, output, hit
