export const NATIVE_PRECISIONS = ['q4', 'q5', 'q6', 'q8', 'fp8', 'mxfp8', 'int8'] as const
export const TORII_MODEL = 'torii-gate-0.5'
export const GGUF_TARGETS: Record<string, string> = {
  f16: 'f16', q4: 'q4_k_m', q5: 'q5_k_m', q6: 'q6_k', q8: 'q8_0',
}
export const ENGINE_LABELS: Record<string, string> = {
  llamacpp: 'llama.cpp', vllm: 'vLLM', native: 'lulynx', existing: '已有服务',
}
export function enginePrecisions(engine: string): readonly string[] {
  return engine === 'native' ? NATIVE_PRECISIONS : engine === 'vllm'
    ? ['bf16', 'fp8', 'w4a16'] : ['f16', 'q4', 'q6', 'q8']
}

type ComputeDevice = { value: string; name?: string; compute_cap?: [number, number] | null }

export function supportsMxfp8Device(device: string, devices: readonly ComputeDevice[]): boolean {
  const selected = device === 'auto' ? devices[0] : devices.find((item) => item.value === device)
  const capability = selected?.compute_cap
  return Boolean(capability && capability[0] === 12 && capability[1] === 0
    && selected?.name && /\bRTX\s*50\d0\b/i.test(selected.name))
}
