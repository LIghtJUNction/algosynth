#include <cuda_runtime.h>
#include <cstdio>

int main() {
    int count = 0;
    cudaError_t status = cudaGetDeviceCount(&count);
    if (status != cudaSuccess || count < 1) {
        std::fprintf(stderr, "CUDA device unavailable: %s\n", cudaGetErrorString(status));
        return 2;
    }
    cudaDeviceProp properties{};
    status = cudaGetDeviceProperties(&properties, 0);
    if (status == cudaSuccess) status = cudaSetDevice(0);
    if (status == cudaSuccess) status = cudaFree(nullptr);
    if (status != cudaSuccess) {
        std::fprintf(stderr, "CUDA initialization failed: %s\n", cudaGetErrorString(status));
        return 2;
    }
    std::printf("{\"available\":true,\"index\":0,\"count\":%d,\"name\":\"", count);
    for (const unsigned char *p = reinterpret_cast<unsigned char *>(properties.name); *p; ++p) {
        if (*p == '"' || *p == '\\') std::putchar('\\');
        if (*p >= 32) std::putchar(*p);
    }
    std::printf("\",\"compute_capability\":\"%d.%d\",\"memory_bytes\":%llu}\n",
                properties.major, properties.minor,
                static_cast<unsigned long long>(properties.totalGlobalMem));
    return 0;
}
