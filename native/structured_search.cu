#include <cuda_runtime.h>
#include "structured_search.h"

static void cuda_check(cudaError_t status, const char *action) {
    if (status != cudaSuccess) {
        fprintf(stderr, "algosynth-structured-cuda: %s: %s\n", action, cudaGetErrorString(status));
        exit(3);
    }
}

template <typename Type>
static Type *device_copy(const Type *source, size_t count) {
    Type *target = nullptr;
    cuda_check(cudaMalloc((void **)&target, (count ? count : 1) * sizeof(Type)), "allocate device buffer");
    if (count) cuda_check(cudaMemcpy(target, source, count * sizeof(Type), cudaMemcpyHostToDevice), "copy device buffer");
    return target;
}

__global__ static void set_clock(uint64_t *started) {
    *started = ss_now();
}

__global__ static void candidates(const SSOperand *initial, unsigned registers, unsigned result,
                                  const SSInstruction *grammar, size_t grammar_count, unsigned length,
                                  const SSSample *samples, size_t sample_count,
                                  const uint64_t *values, const uint64_t *parameters,
                                  uint64_t first, unsigned count, uint64_t budget_ns,
                                  const uint64_t *started, signed char *results) {
    unsigned thread = blockIdx.x * blockDim.x + threadIdx.x;
    if (thread >= count) return;
    uint64_t ordinal = first + thread;
    unsigned indices[SS_MAX_LENGTH];
    for (unsigned position = length; position > 0; --position) {
        indices[position - 1] = (unsigned)(ordinal % grammar_count);
        ordinal /= grammar_count;
    }
    results[thread] = (signed char)ss_evaluate(initial, registers, result, grammar, indices, length,
                                              samples, sample_count, values, parameters, *started, budget_ns);
}

int main(void) {
    uint64_t setup_started = ss_now();
    SSProblem problem = ss_read_problem();
    if (!problem.max_matches || !problem.max_candidates || !problem.timeout_ns) {
        const char *reason = !problem.max_matches ? "match_limit" : !problem.max_candidates ? "candidate_limit" : "timeout";
        uint64_t started = ss_now();
        ss_print_done(reason, 0, 0, 0, 0, started, started - setup_started, "cuda");
        ss_free_problem(&problem);
        return ferror(stdout) ? 2 : 0;
    }
    int count = 0;
    cuda_check(cudaGetDeviceCount(&count), "discover CUDA device");
    if (!count) { fprintf(stderr, "algosynth-structured-cuda: no CUDA device\n"); ss_free_problem(&problem); return 3; }
    cuda_check(cudaSetDevice(0), "select CUDA device");
    SSOperand *initial = device_copy(problem.initial, problem.registers);
    SSInstruction *grammar = device_copy(problem.grammar, problem.grammar_count);
    SSSample *samples = device_copy(problem.samples, problem.sample_count);
    uint64_t *values = device_copy(problem.values, problem.word_count);
    uint64_t *parameters = device_copy(problem.parameter_values, problem.sample_count * problem.parameters);
    uint64_t *device_started = device_copy((const uint64_t *)nullptr, 0);
    enum { BATCH = 65536, THREADS = 128 };
    signed char *device_results = nullptr;
    cuda_check(cudaMalloc((void **)&device_results, BATCH * sizeof(signed char)), "allocate results");
    signed char *results = (signed char *)ss_allocate(BATCH, sizeof(signed char));
    uint64_t started = ss_now(), tested = 0, consumed = 0, completed = 0, matches = 0;
    const char *reason = "exhausted";
    unsigned indices[SS_MAX_LENGTH];
    for (unsigned length = 0; length <= problem.max_length; ++length) {
        uint64_t space = 1;
        for (unsigned step = 0; step < length; ++step) {
            if (space > UINT64_MAX / problem.grammar_count) { space = UINT64_MAX; break; }
            space *= problem.grammar_count;
        }
        for (uint64_t first = 0; first < space;) {
            if (tested >= problem.max_candidates) { reason = "candidate_limit"; goto done; }
            uint64_t elapsed = ss_now() - started;
            if (elapsed >= problem.timeout_ns) { reason = "timeout"; goto done; }
            uint64_t available = space - first;
            if (available > problem.max_candidates - tested) available = problem.max_candidates - tested;
            unsigned batch = available < BATCH ? (unsigned)available : BATCH;
            uint64_t before = tested;
            set_clock<<<1, 1>>>(device_started);
            cuda_check(cudaGetLastError(), "launch device clock");
            candidates<<<(batch + THREADS - 1) / THREADS, THREADS>>>(initial, problem.registers, problem.result,
                grammar, problem.grammar_count, length, samples, problem.sample_count, values, parameters,
                first, batch, problem.timeout_ns - elapsed, device_started, device_results);
            cuda_check(cudaGetLastError(), "launch structured candidates");
            cuda_check(cudaMemcpy(results, device_results, batch * sizeof(signed char), cudaMemcpyDeviceToHost), "read structured results");
            tested += batch;
            for (unsigned index = 0; index < batch; ++index) {
                if (results[index] >= 0) ++completed;
            }
            for (unsigned index = 0; index < batch; ++index) {
                if (results[index] < 0) { reason = "timeout"; goto done; }
                ++consumed;
                if (results[index]) {
                    ++matches;
                    ss_decode(first + index, problem.grammar_count, length, indices);
                    ss_print_match(indices, length, before + index + 1);
                    if (matches >= problem.max_matches) { reason = "match_limit"; goto done; }
                }
            }
            first += batch;
        }
    }
done:
    ss_print_done(reason, tested, consumed, completed, matches, started, started - setup_started, "cuda");
    cudaFree(initial);
    cudaFree(grammar);
    cudaFree(samples);
    cudaFree(values);
    cudaFree(parameters);
    cudaFree(device_started);
    cudaFree(device_results);
    free(results);
    ss_free_problem(&problem);
    return ferror(stdout) ? 2 : 0;
}
