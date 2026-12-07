#define _POSIX_C_SOURCE 200809L
#include <cuda_runtime.h>
#include "linear_search.h"

__global__ static void linear_kernel(uint64_t base, unsigned count, int rows,
                                     int columns, int bound, const int64_t *matrix,
                                     const int64_t *target, unsigned char *matches) {
  const unsigned offset = blockIdx.x * blockDim.x + threadIdx.x;
  if (offset < count)
    matches[offset] = (unsigned char)linear_matches(base + offset, rows, columns,
                                                   bound, matrix, target);
}

static int cuda_ok(cudaError_t error, const char *operation) {
  if (error == cudaSuccess) return 1;
  fprintf(stderr, "%s: %s\n", operation, cudaGetErrorString(error));
  return 0;
}

int main(void) {
  linear_problem problem;
  if (!linear_read(&problem)) {
    fputs("invalid or overflowing exact linear search problem\n", stderr);
    return 2;
  }
  const uint64_t limit = problem.maximum < problem.count ? problem.maximum : problem.count;
  const char *reason = problem.saturated || limit < problem.count ? "budget" : "exhausted";
  if (!problem.matches || !problem.timeout_ms || !limit) {
    if (!problem.matches) reason = "matches";
    else if (!problem.timeout_ms) reason = "timeout";
    linear_done("cuda", reason, 0, 0, 0.0, 0.0, 0.0);
    return 0;
  }
  const double setup_started = linear_now_ms();
  int64_t *matrix = NULL, *target = NULL;
  unsigned char *device_matches = NULL;
  unsigned char *host_matches = (unsigned char *)malloc(LINEAR_BATCH);
  cudaEvent_t event_start = NULL, event_end = NULL;
  uint64_t tested = 0, consumed = 0, found = 0;
  double setup_ms = 0.0, started = 0.0, kernel_ms = 0.0;
  int status = 2;
#define CUDA_REQUIRE(call) do { if (!cuda_ok((call), #call)) goto cleanup; } while (0)
  if (!host_matches) { fputs("host allocation failed\n", stderr); goto cleanup; }
  CUDA_REQUIRE(cudaMalloc((void **)&matrix, sizeof(problem.matrix)));
  CUDA_REQUIRE(cudaMalloc((void **)&target, sizeof(problem.target)));
  CUDA_REQUIRE(cudaMalloc((void **)&device_matches, LINEAR_BATCH));
  CUDA_REQUIRE(cudaMemcpy(matrix, problem.matrix, sizeof(problem.matrix), cudaMemcpyHostToDevice));
  CUDA_REQUIRE(cudaMemcpy(target, problem.target, sizeof(problem.target), cudaMemcpyHostToDevice));
  CUDA_REQUIRE(cudaEventCreate(&event_start));
  CUDA_REQUIRE(cudaEventCreate(&event_end));
  setup_ms = linear_now_ms() - setup_started;
  started = linear_now_ms();
  while (tested < limit) {
    if (linear_now_ms() - started >= (double)problem.timeout_ms) {
      reason = "timeout";
      break;
    }
    const unsigned count = (unsigned)((limit - tested) < LINEAR_BATCH ? limit - tested : LINEAR_BATCH);
    const uint64_t base = tested;
    CUDA_REQUIRE(cudaEventRecord(event_start));
    linear_kernel<<<(count + 255U) / 256U, 256>>>(base, count, problem.rows,
       problem.columns, problem.bound, matrix, target, device_matches);
    CUDA_REQUIRE(cudaGetLastError());
    CUDA_REQUIRE(cudaEventRecord(event_end));
    CUDA_REQUIRE(cudaMemcpy(host_matches, device_matches, count, cudaMemcpyDeviceToHost));
    float batch_ms;
    CUDA_REQUIRE(cudaEventElapsedTime(&batch_ms, event_start, event_end));
    kernel_ms += batch_ms;
    tested += count;
    for (unsigned offset = 0; offset < count; ++offset) {
      consumed = base + offset + 1U;
      if (host_matches[offset]) {
        linear_emit_match(&problem, base + offset);
        if (++found >= problem.matches) {
          reason = "matches";
          goto finished;
        }
      }
    }
  }
finished:
  linear_done("cuda", reason, tested, consumed, setup_ms, linear_now_ms() - started, kernel_ms);
  status = 0;
cleanup:
  if (event_start) cudaEventDestroy(event_start);
  if (event_end) cudaEventDestroy(event_end);
  if (device_matches) cudaFree(device_matches);
  if (target) cudaFree(target);
  if (matrix) cudaFree(matrix);
  free(host_matches);
  return status;
}
