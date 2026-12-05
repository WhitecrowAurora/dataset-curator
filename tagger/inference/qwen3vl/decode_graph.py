"""Reuse a captured token decoder across requests sharing the same KV slots."""
from __future__ import annotations

import torch


class _GraphCache:
    def __init__(self, storage, positions, enabled, length, span):
        self.storage = storage
        self.positions, self.enabled = positions, enabled
        self.decode_length, self.span = length, span
        self.length = 0

    def prepare(self, valid):
        return self.storage.valid[:, None, None, :self.span]

    def write(self, layer, key, value):
        from .kernels.cache import write_slot

        k, v = self.storage.key[layer], self.storage.value[layer]
        write_slot(key, value, k, v, self.positions, self.enabled)
        return k[:, :, :self.span], v[:, :, :self.span]


class DecodeGraph:
    def __init__(self, engine, storage, logits):
        if self._compatible(engine):
            from . import decode_compat as backend

            self.cache_type = backend.GraphCache
        else:
            from .kernels import decode_inputs as backend

            self.cache_type = _GraphCache

        self.engine, self.storage = engine, storage
        batch = len(storage.lengths)
        self.inputs = backend.DecodeInputs(engine.device, batch)
        self.copy_logits = backend.copy_logits
        self.ids, self.positions, self.valid = self.inputs.ids, self.inputs.positions, self.inputs.valid
        self.kv_positions, self.length = self.inputs.kv_positions, self.inputs.length
        self.stream = torch.cuda.Stream(device=engine.device)
        self.pool = torch.cuda.graph_pool_handle()
        self.graphs = {}
        self.destination = logits
        self.prebuilt_only = False
        self.prebuild_stats = None
        self.attention_workspace = None
        if self.cache_type is _GraphCache:
            from .kernels.decode_attention import allocate_workspace

            config = engine.decoder.config
            # One session-owned output/split scratch is reused sequentially by
            # all decoder layers and all prebuilt span graphs on this stream.
            self.attention_workspace = allocate_workspace(
                batch, config.num_key_value_heads, config.head_dim,
                engine.device, engine.dtype, num_splits=8)

    @staticmethod
    def _compatible(engine):
        return (not engine.decoder.norm.optimized
                or torch.cuda.get_device_capability(engine.device) < (8, 0))

    @classmethod
    def supported(cls, engine, length=1):
        if not engine.decode_graph or engine.device.type != "cuda" or length > 4096:
            return False
        if cls._compatible(engine):
            return engine.dtype == torch.float16
        return (engine.decoder.config.head_dim <= 256
                and all(layer.self_attn.decode_attention == "native" for layer in engine.decoder.layers))

    @staticmethod
    def spans_for_requests(requests, capacity):
        """Return decode buckets for (padded prompt width, max_tokens) pairs.

        Prefill's first sampled token needs no decode call. Later tokens use
        cache lengths width+1 through width+max_tokens-1, inclusive. Width must
        be the padded batch width, not an individual attention-mask sum.
        """
        spans = set()
        for width, max_tokens in requests:
            if width < 1 or max_tokens < 1:
                raise ValueError("Prompt width and max_tokens must be positive")
            last = width + max_tokens - 1
            if last > capacity:
                raise ValueError("Prompt and requested caption exceed the configured KV context capacity")
            length = width + 1
            while length <= last:
                span = min(1 << (length - 1).bit_length(), capacity)
                spans.add(span)
                length = span + 1
        return tuple(sorted(spans))

    @classmethod
    @torch.inference_mode()
    def prebuild_session(cls, session, spans, *, strict=True):
        """Prepare selected decode buckets before admitting real requests.

        The caller must serialize this with all session work and await its
        completion before submitting requests. Only an empty session is safe.
        Existing KV storage and the graph pool are reused; no second KV is
        allocated. Strict mode rejects an unprepared bucket during inference.
        """
        from .cache import SlotCache

        spans = tuple(sorted(set(spans)))
        capacity = session.engine.context_capacity
        if not spans or any(span < 1 or span > capacity or
                            (span != capacity and span & (span - 1)) for span in spans):
            raise ValueError("Decode spans must be nonempty bounded power-of-two buckets")
        if any(not cls.supported(session.engine, span) for span in spans):
            raise ValueError("Engine does not support the requested decode graph spans")
        if session.active or session.prefill_job is not None:
            raise ValueError("Decode graphs must be prebuilt before admitting requests")
        if session.cache is not None and any(session.cache.lengths):
            raise ValueError("Decode graph prebuild requires empty KV slots")
        engine = session.engine
        batch = len(session.slots)
        if session.cache is None:
            session.cache = SlotCache(engine.decoder.config, batch, capacity,
                                      device=engine.device, dtype=engine.dtype,
                                      optimized=engine.decoder.norm.optimized)
        if session.logits is None:
            session.logits = torch.zeros(batch, engine.decoder.config.vocab_size,
                                         device=engine.device, dtype=engine.dtype)
        if session.decode_graph is None:
            session.decode_graph = cls(engine, session.cache, session.logits)
        decoder = session.decode_graph
        decoder.prebuild(spans, strict=strict)
        return decoder

    @torch.inference_mode()
    def prebuild(self, spans, *, strict=True):
        """Capture with inactive slots so KV, validity and logits stay intact."""
        if any(self.storage.lengths):
            raise ValueError("Decode graph prebuild requires empty KV slots")
        capacity = self.storage.valid.shape[1]
        spans = tuple(sorted(set(spans)))
        if not spans or any(span < 1 or span > capacity or
                            (span != capacity and span & (span - 1)) for span in spans):
            raise ValueError("Decode spans must be nonempty bounded power-of-two buckets")
        if any(not self.supported(self.engine, span) for span in spans):
            raise ValueError("Engine does not support the requested decode graph spans")
        batch = len(self.storage.lengths)
        zeros, inactive = [0] * batch, [False] * batch
        new_spans = []
        try:
            for span in spans:
                if span not in self.graphs:
                    # Dynamic attention still sees this bucket's full length,
                    # but inactive writes retain every existing KV/logit value.
                    self.inputs.upload(zeros, zeros, [span] * batch, inactive)
                    self._capture(span)
                    new_spans.append(span)
        finally:
            # The next real call uploads its own metadata. Leave deterministic
            # empty inputs now without changing any CaptionSession state.
            self.inputs.upload(zeros, zeros, self.storage.lengths, inactive)
            self.inputs.prepare(self.storage)
        self.prebuilt_only = strict
        self.prebuild_stats = {"requested_spans": spans, "captured_spans": tuple(sorted(self.graphs)),
                               "new_capture_count": len(new_spans), "capture_count": len(self.graphs),
                               "strict": strict}
        return tuple(sorted(self.graphs))

    def _forward(self, cache):
        self.inputs.prepare(self.storage)
        hidden = self.engine.decoder(self.engine.decoder.embed(self.ids, self.engine.dtype),
                                     self.positions, self.valid, cache)
        logits = self.engine.output(hidden[:, -1])
        self.copy_logits(logits, self.destination, self.valid[:, 0])
        return self.destination

    def _capture(self, span):
        cache = self.cache_type(self.storage, self.kv_positions, self.valid[:, 0], self.length, span)
        cache.decode_workspace = self.attention_workspace
        current = torch.cuda.current_stream(self.engine.device)
        self.stream.wait_stream(current)
        with torch.cuda.stream(self.stream):
            # Compile and initialize library handles before capture. These runs
            # overwrite the same token position without advancing slot lengths.
            for _ in range(2):
                self._forward(cache)
            graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(graph, stream=self.stream, pool=self.pool):
                logits = self._forward(cache)
        current.wait_stream(self.stream)
        self.graphs[span] = graph, logits
        return graph, logits

    @torch.inference_mode()
    def __call__(self, ids, positions, active):
        storage = self.storage
        if any(length >= storage.valid.shape[1] for length, enabled in zip(storage.lengths, active) if enabled):
            raise ValueError("Caption exceeds the configured KV context capacity")
        end = max(length + int(enabled) for length, enabled in zip(storage.lengths, active))
        span = min(1 << (end - 1).bit_length(), storage.valid.shape[1])
        captured = self.graphs.get(span)
        if captured is None and self.prebuilt_only:
            raise RuntimeError(f"Decode span {span} was not prebuilt before inference")
        self.inputs.upload(ids, positions, storage.lengths, active)
        storage.end = end
        storage.lengths = [length + int(enabled) for length, enabled in zip(storage.lengths, active)]
        # Reuse bounded context buckets, including a non-power-of-two capacity.
        # Native attention uses device length; SDPA uses the validity mask.
        graph, logits = captured or self._capture(span)
        graph.replay()
        return logits
