// FP32 operations stay separate to preserve the Torch reference's rounding.
extern "C" __global__ void decay_product(const float* state, const float* decay,
                                         const float* key, float* product,
                                         int heads, int keys, int values) {
    long long i = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    long long size = (long long)heads * keys * values;
    if (i < size) {
        int head = i / (keys * values);
        int k = (i / values) % keys;
        product[i] = (state[i] * decay[head]) * key[head * keys + k];
    }
}

extern "C" __global__ void update_product(const float* state, const float* decay,
                                          const float* key, const float* query,
                                          const float* value, const float* beta, const float* memory,
                                          float* updated, float* product,
                                          int heads, int keys, int values) {
    long long i = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    long long size = (long long)heads * keys * values;
    if (i < size) {
        int head = i / (keys * values);
        int k = (i / values) % keys;
        int v = i % values;
        int output = head * values + v;
        float delta = (value[output] - memory[output]) * beta[head];
        float next = state[i] * decay[head] + key[head * keys + k] * delta;
        updated[i] = next;
        product[i] = next * query[head * keys + k];
    }
}
