"""Replay the Torch prefill recurrence without per-layer Python launches."""
from __future__ import annotations

import torch


class ChunkGraph:
    """One reusable shape shared by the language model's linear-attention layers."""

    def __init__(self, reference):
        self.reference = reference
        self.signature = None
        self.graph = None

    def __call__(self, query, key, value, g, beta, chunk_size=64, initial_state=None,
                 output_final_state=False, use_qk_l2norm_in_kernel=False, **kwargs):
        options = {"chunk_size": chunk_size, "output_final_state": output_final_state,
                   "use_qk_l2norm_in_kernel": use_qk_l2norm_in_kernel}
        if not query.is_cuda or any(v is not None for v in kwargs.values()):
            return self.reference(query, key, value, g, beta, initial_state=initial_state,
                                  **options, **kwargs)
        inputs = (query, key, value, g, beta, initial_state)
        signature = (tuple(None if x is None else (x.shape, x.dtype, x.device) for x in inputs),
                     tuple(options.values()))
        if signature != self.signature:
            # Retain only the current prefill shape, not one graph per image or
            # per layer. Returned tensors own their storage before reuse.
            self.graph = self.inputs = self.result = None
            self.signature = None
            self.inputs = tuple(None if x is None else x.clone() for x in inputs)
            stream = torch.cuda.Stream(device=query.device)
            current = torch.cuda.current_stream(query.device)
            stream.wait_stream(current)
            with torch.cuda.stream(stream):
                self.reference(*self.inputs[:5], initial_state=self.inputs[5], **options)
                graph = torch.cuda.CUDAGraph()
                with torch.cuda.graph(graph, stream=stream):
                    self.result = self.reference(*self.inputs[:5], initial_state=self.inputs[5], **options)
            current.wait_stream(stream)
            self.graph, self.signature = graph, signature
        else:
            for destination, source in zip(self.inputs, inputs):
                if source is not None:
                    destination.copy_(source)
        self.graph.replay()
        # DynamicCache retains each layer's final state. Later layers must not
        # overwrite it through the shared graph's fixed output addresses.
        return tuple(None if x is None else x.clone() for x in self.result)
