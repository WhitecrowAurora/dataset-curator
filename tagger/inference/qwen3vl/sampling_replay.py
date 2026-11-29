"""Replay the reference sampler with independent request RNG on any CUDA GPU."""
from __future__ import annotations

import torch


class _Draw:
    def __init__(self, logits, option, generator, capacity, stream):
        from .sampling import sample

        self.option = option
        self.generator = generator if option.temperature else None
        self.history = torch.zeros(capacity, device=logits.device, dtype=torch.long)
        state = generator.get_state() if self.generator is not None else None
        current = torch.cuda.current_stream(logits.device)
        stream.wait_stream(current)
        try:
            with torch.cuda.stream(stream):
                for _ in range(2):
                    sample(logits, self.history, option, generator)
                self.graph = torch.cuda.CUDAGraph()
                if self.generator is not None:
                    self.graph.register_generator_state(generator)
                with torch.cuda.graph(self.graph, stream=stream):
                    self.selected = sample(logits, self.history, option, generator)
        finally:
            current.wait_stream(stream)
            if state is not None:
                # Capture and warmup must not advance this request's sequence.
                generator.set_state(state)

    def matches(self, option, generator, count):
        return (self.option == option and self.generator is (generator if option.temperature else None)
                and bool(count) == bool(self.history.numel()) and count <= self.history.numel())

    def __call__(self, tail):
        if tail:
            # Repeated ids receive the same penalty; padding with the first id
            # keeps the original values without a dynamic-size history tensor.
            ids = tail + [tail[0]] * (self.history.numel() - len(tail))
            self.history.copy_(torch.tensor(ids, dtype=torch.long))
        self.graph.replay()
        return self.selected


class SamplingReplay:
    def __init__(self, logits):
        self.input = torch.empty_like(logits)
        self.stream = torch.cuda.Stream(device=logits.device)
        self.draws = [None] * logits.shape[0]

    def matches(self, logits):
        return (self.input.shape == logits.shape and self.input.dtype == logits.dtype
                and self.input.device == logits.device)

    def __call__(self, logits, histories, options, generators, active):
        self.input.copy_(logits)
        selected = []
        for slot, (history, option, generator, enabled) in enumerate(zip(histories, options, generators, active)):
            if not enabled:
                selected.append(logits.new_zeros((), dtype=torch.long))
                continue
            tail = history[-option.repeat_last_n:] if option.repeat_penalty != 1 and option.repeat_last_n else []
            draw = self.draws[slot]
            if draw is None or not draw.matches(option, generator, len(tail)):
                capacity = min(option.repeat_last_n, max(64, 1 << (len(tail) - 1).bit_length())) if tail else 0
                draw = _Draw(self.input[slot], option, generator, capacity, self.stream)
                self.draws[slot] = draw
            selected.append(draw(tail))
        return torch.stack(selected)
