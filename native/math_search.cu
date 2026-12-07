#include <cuda_runtime.h>
#include <cmath>
#include <cstdio>
#include <iostream>
#include <vector>

static bool check(cudaError_t code, const char *operation) {
    if (code == cudaSuccess) return true;
    std::fprintf(stderr, "%s: %s\n", operation, cudaGetErrorString(code));
    return false;
}

__global__ void screen(const double *values, unsigned char *matches, int count,
                       double multiplier, double target) {
    int index = blockIdx.x * blockDim.x + threadIdx.x;
    if (index >= count) return;
    double actual = __dmul_rn(multiplier, values[index]);
    double scale = fmax(1.0, fmax(fabs(actual), fabs(target)));
    matches[index] = isfinite(actual) && fabs(actual - target) <= 1e-10 * scale;
}

int main() {
    int count = 0;
    double multiplier = 0, target = 0;
    if (!(std::cin >> count >> multiplier >> target) || count < 1 || count > 4096 ||
        !std::isfinite(multiplier) || !std::isfinite(target) || multiplier == 0) {
        std::fprintf(stderr, "invalid coefficient screening request\n");
        return 2;
    }
    std::vector<double> values(count);
    for (int i = 0; i < count; ++i) {
        int numerator, denominator;
        if (!(std::cin >> numerator >> denominator) || denominator <= 0 || denominator > 4096 ||
            numerator < -4096 || numerator > 4096) {
            std::fprintf(stderr, "invalid rational candidate\n");
            return 2;
        }
        values[i] = static_cast<double>(numerator) / denominator;
    }
    double *device_values = nullptr;
    unsigned char *device_matches = nullptr;
    if (!check(cudaMalloc(reinterpret_cast<void **>(&device_values), count * sizeof(double)), "cudaMalloc values")) return 2;
    if (!check(cudaMalloc(reinterpret_cast<void **>(&device_matches), count), "cudaMalloc matches")) {
        cudaFree(device_values);
        return 2;
    }
    bool ok = check(cudaMemcpy(device_values, values.data(), count * sizeof(double), cudaMemcpyHostToDevice), "copy candidates");
    if (ok) {
        screen<<<(count + 255) / 256, 256>>>(device_values, device_matches, count, multiplier, target);
        ok = check(cudaGetLastError(), "launch coefficient screen") &&
             check(cudaDeviceSynchronize(), "finish coefficient screen");
    }
    std::vector<unsigned char> matches(count);
    if (ok) ok = check(cudaMemcpy(matches.data(), device_matches, count, cudaMemcpyDeviceToHost), "copy screening result");
    bool freed_values = check(cudaFree(device_values), "free candidates");
    bool freed_matches = check(cudaFree(device_matches), "free screening result");
    if (!ok || !freed_values || !freed_matches) return 2;
    std::printf("{\"screened\":%d,\"matches\":[", count);
    bool first = true;
    for (int i = 0; i < count; ++i) {
        if (!matches[i]) continue;
        std::printf("%s%d", first ? "" : ",", i);
        first = false;
    }
    std::printf("]}\n");
    return 0;
}
