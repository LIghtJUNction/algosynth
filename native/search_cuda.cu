// CUDA candidate enumeration. One device thread evaluates one complete program.
// Samples and grammar stay on the device; packed check/failure counts return.
#include <cuda_runtime.h>
#include <algorithm>
#include <chrono>
#include <cctype>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

using Word = uint64_t;
struct Operation { unsigned code; Word argument; };
struct Sample { Word x, y, expected; };
constexpr unsigned max_length_limit = 16;
constexpr unsigned maximum_batch_size = 1u << 22;
constexpr unsigned sample_count_bits = 13;
constexpr unsigned sample_count_mask = (1u << sample_count_bits) - 1;
struct SearchPlan {
    unsigned version = 1, batch_size = 65536, threads = 256;
    bool full_samples = false, reverse_samples = false;
};

[[noreturn]] static void fail(const char *message) {
    std::fprintf(stderr, "algosynth-cuda-search: %s\n", message);
    std::exit(2);
}
static void checked(cudaError_t result) {
    if (result != cudaSuccess) fail(cudaGetErrorString(result));
}
static Word argument_integer(const char *text) {
    if (!*text) fail("empty search plan integer");
    Word value = 0;
    for (const char *cursor = text; *cursor; ++cursor) {
        if (*cursor < '0' || *cursor > '9') fail("search plan integers must be unsigned decimal");
        const unsigned digit = static_cast<unsigned>(*cursor - '0');
        if (value > (UINT64_MAX - digit) / 10) fail("search plan integer exceeds uint64");
        value = value * 10 + digit;
    }
    return value;
}
static SearchPlan read_plan(int argc, char **argv) {
    SearchPlan plan;
    unsigned seen = 0;
    for (int index = 1; index < argc; index += 2) {
        if (index + 1 >= argc) fail("search plan option is missing its value");
        const char *key = argv[index], *value = argv[index + 1];
        unsigned bit = 0;
        if (!std::strcmp(key, "--plan-version")) {
            bit = 1;
            if (argument_integer(value) != 1) fail("search plan version must be 1");
        } else if (!std::strcmp(key, "--batch-size")) {
            bit = 2;
            const Word size = argument_integer(value);
            if (!size || size > maximum_batch_size || (size & (size - 1)))
                fail("batch size must be a power of two from 1 through 2^22");
            plan.batch_size = static_cast<unsigned>(size);
        } else if (!std::strcmp(key, "--threads")) {
            bit = 4;
            const Word threads = argument_integer(value);
            if (threads != 64 && threads != 128 && threads != 256 && threads != 512)
                fail("threads must be 64, 128, 256, or 512");
            plan.threads = static_cast<unsigned>(threads);
        } else if (!std::strcmp(key, "--check-mode")) {
            bit = 8;
            if (!std::strcmp(value, "early_exit")) plan.full_samples = false;
            else if (!std::strcmp(value, "full_samples")) plan.full_samples = true;
            else fail("check mode must be early_exit or full_samples");
        } else if (!std::strcmp(key, "--sample-order")) {
            bit = 16;
            if (!std::strcmp(value, "original")) plan.reverse_samples = false;
            else if (!std::strcmp(value, "reverse")) plan.reverse_samples = true;
            else fail("sample order must be original or reverse");
        } else fail("unknown search plan option");
        if (seen & bit) fail("duplicate search plan option");
        seen |= bit;
    }
    return plan;
}
static Word read_integer() {
    int ch;
    do { ch = std::getchar(); } while (ch != EOF && std::isspace(static_cast<unsigned char>(ch)));
    if (ch == EOF) fail("missing unsigned integer");
    Word value = 0;
    do {
        if (ch < '0' || ch > '9') fail("expected unsigned decimal integer");
        unsigned digit = static_cast<unsigned>(ch - '0');
        if (value > (UINT64_MAX - digit) / 10) fail("integer exceeds uint64");
        value = value * 10 + digit;
        ch = std::getchar();
    } while (ch != EOF && !std::isspace(static_cast<unsigned char>(ch)));
    if (std::ferror(stdin)) fail("failed to read input");
    return value;
}
static double elapsed_ms(std::chrono::steady_clock::time_point start) {
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - start).count();
}

__device__ __forceinline__ Word step(Operation op, Word acc, Word x, Word y) {
    Word arg = op.argument;
    unsigned shift = static_cast<unsigned>(arg & 63);
    switch (op.code) {
    case 0: return x; case 1: return y; case 2: return arg;
    case 3: return acc + x; case 4: return acc + y; case 5: return acc + arg;
    case 6: return acc - x; case 7: return acc - y; case 8: return acc - arg;
    case 9: return acc * x; case 10: return acc * y; case 11: return acc * arg;
    case 12: return acc ^ x; case 13: return acc ^ y; case 14: return acc ^ arg;
    case 15: return acc & x; case 16: return acc & y; case 17: return acc & arg;
    case 18: return acc | x; case 19: return acc | y; case 20: return acc | arg;
    case 21: return ~acc; case 22: return Word(0) - acc;
    case 23: return acc << shift; case 24: return acc >> shift;
    case 25: return shift ? (acc << shift) | (acc >> (64 - shift)) : acc;
    case 26: return shift ? (acc >> shift) | (acc << (64 - shift)) : acc;
    case 27: return x + acc * arg; case 28: return y + acc * arg;
    case 29: return x + y * arg; case 30: return y + x * arg;
    default: return acc;
    }
}

template<bool FullSamples>
__global__ static void candidates(const Operation *ops, unsigned op_count,
                                  const Sample *samples, unsigned sample_count,
                                  unsigned length, Word start_index, unsigned count,
                                  unsigned *results) {
    unsigned thread = blockIdx.x * blockDim.x + threadIdx.x;
    if (thread >= count) return;
    Word number = start_index + thread;
    unsigned indices[max_length_limit];
    for (unsigned position = length; position > 0; --position) {
        indices[position - 1] = static_cast<unsigned>(number % op_count);
        number /= op_count;
    }
    unsigned checked_samples = 0, failures = 0;
    for (unsigned sample = 0; sample < sample_count; ++sample) {
        const Sample row = samples[sample];
        Word accumulator = row.x;
        for (unsigned position = 0; position < length; ++position)
            accumulator = step(ops[indices[position]], accumulator, row.x, row.y);
        ++checked_samples;
        failures += accumulator != row.expected;
        if (!FullSamples && failures) break;
    }
    // Returning the full failure count makes all full_samples comparisons
    // observable, even after a previous comparison has already failed.
    results[thread] = (failures << sample_count_bits) | checked_samples;
}

static void print_match(Word index, unsigned length, unsigned op_count, Word tested) {
    unsigned indices[max_length_limit];
    for (unsigned position = length; position > 0; --position) {
        indices[position - 1] = static_cast<unsigned>(index % op_count);
        index /= op_count;
    }
    std::printf("{\"type\":\"match\",\"indices\":[");
    for (unsigned position = 0; position < length; ++position)
        std::printf("%s%u", position ? "," : "", indices[position]);
    std::printf("],\"tested\":%" PRIu64 ",\"length\":%u}\n", tested, length);
    if (std::fflush(stdout)) fail("failed to write match");
}

int main(int argc, char **argv) {
    const SearchPlan plan = read_plan(argc, argv);
    const Word maximum_length = read_integer(), maximum_candidates = read_integer();
    const Word timeout = read_integer(), maximum_matches = read_integer();
    const Word operation_count = read_integer(), sample_count = read_integer();
    if (maximum_length > max_length_limit || operation_count > 65536 ||
        !sample_count || sample_count > 4096) fail("invalid search dimensions");
    std::vector<Operation> operations(static_cast<size_t>(operation_count));
    std::vector<Sample> samples(static_cast<size_t>(sample_count));
    for (auto &op : operations) {
        Word code = read_integer();
        if (code > 30) fail("invalid opcode");
        op = {static_cast<unsigned>(code), read_integer()};
    }
    for (auto &sample : samples) sample = {read_integer(), read_integer(), read_integer()};
    int ch;
    while ((ch = std::getchar()) != EOF)
        if (!std::isspace(static_cast<unsigned char>(ch))) fail("trailing input");
    if (std::ferror(stdin)) fail("failed to read input");
    if (plan.reverse_samples) std::reverse(samples.begin(), samples.end());

    auto start = std::chrono::steady_clock::now();
    Word evaluated = 0, consumed = 0, found = 0, batches = 0;
    Word sample_evaluations = 0, sample_mismatches = 0;
    double kernel_ms = 0.0;
    const char *reason = "exhausted";
    Operation *device_operations = nullptr;
    Sample *device_samples = nullptr;
    unsigned *device_results = nullptr;
    cudaEvent_t event_start{}, event_end{};
    bool allocated = false;
    if (!maximum_matches) reason = "match_limit";
    else if (!maximum_candidates) reason = "candidate_limit";
    else if (!timeout) reason = "timeout";
    else {
        checked(cudaSetDevice(0));
        checked(cudaMalloc(reinterpret_cast<void **>(&device_operations),
                           std::max<size_t>(1, operations.size()) * sizeof(Operation)));
        checked(cudaMalloc(reinterpret_cast<void **>(&device_samples), samples.size() * sizeof(Sample)));
        checked(cudaMalloc(reinterpret_cast<void **>(&device_results),
                           static_cast<size_t>(plan.batch_size) * sizeof(unsigned)));
        if (!operations.empty()) checked(cudaMemcpy(device_operations, operations.data(),
            operations.size() * sizeof(Operation), cudaMemcpyHostToDevice));
        checked(cudaMemcpy(device_samples, samples.data(), samples.size() * sizeof(Sample), cudaMemcpyHostToDevice));
        checked(cudaEventCreate(&event_start));
        checked(cudaEventCreate(&event_end));
        allocated = true;
        std::vector<unsigned> results(plan.batch_size);
        bool stop = false;
        for (unsigned length = 0; length <= maximum_length && !stop; ++length) {
            if (length && !operation_count) break;
            // Saturating layer size avoids overflow for grammar_size^length.
            Word layer_size = 1;
            bool overflow = false;
            for (unsigned position = 0; position < length; ++position) {
                if (layer_size > UINT64_MAX / operation_count) {
                    layer_size = UINT64_MAX; overflow = true; break;
                }
                layer_size *= operation_count;
            }
            Word offset = 0;
            while (offset < layer_size) {
                if (evaluated >= maximum_candidates) { reason = "candidate_limit"; stop = true; break; }
                if (elapsed_ms(start) >= static_cast<double>(timeout)) { reason = "timeout"; stop = true; break; }
                const unsigned count = static_cast<unsigned>(std::min<Word>(plan.batch_size,
                    std::min(layer_size - offset, maximum_candidates - evaluated)));
                checked(cudaEventRecord(event_start));
                const unsigned blocks = (count + plan.threads - 1) / plan.threads;
                if (plan.full_samples)
                    candidates<true><<<blocks, plan.threads>>>(device_operations,
                        static_cast<unsigned>(operation_count), device_samples,
                        static_cast<unsigned>(sample_count), length, offset, count, device_results);
                else
                    candidates<false><<<blocks, plan.threads>>>(device_operations,
                        static_cast<unsigned>(operation_count), device_samples,
                        static_cast<unsigned>(sample_count), length, offset, count, device_results);
                checked(cudaGetLastError());
                checked(cudaEventRecord(event_end));
                checked(cudaMemcpy(results.data(), device_results,
                                   static_cast<size_t>(count) * sizeof(unsigned), cudaMemcpyDeviceToHost));
                float duration = 0.0f;
                checked(cudaEventElapsedTime(&duration, event_start, event_end));
                kernel_ms += duration;
                ++batches;
                const Word batch_start = evaluated;
                evaluated += count;
                // Include every launched candidate, including results beyond
                // the consumed prefix when the match limit stops consumption.
                for (unsigned candidate = 0; candidate < count; ++candidate) {
                    const unsigned checks = results[candidate] & sample_count_mask;
                    const unsigned failures = results[candidate] >> sample_count_bits;
                    if (!checks || checks > sample_count || failures > checks ||
                        (plan.full_samples && checks != sample_count) ||
                        (!plan.full_samples && failures > 1)) fail("invalid device sample counts");
                    if (sample_evaluations > UINT64_MAX - checks ||
                        sample_mismatches > UINT64_MAX - failures) fail("sample counter overflow");
                    sample_evaluations += checks;
                    sample_mismatches += failures;
                }
                for (unsigned candidate = 0; candidate < count; ++candidate) {
                    consumed = batch_start + candidate + 1;
                    if (results[candidate] >> sample_count_bits) continue;
                    print_match(offset + candidate, length, static_cast<unsigned>(operation_count), consumed);
                    if (++found >= maximum_matches) { reason = "match_limit"; stop = true; break; }
                }
                offset += count;
                if (stop) break;
            }
            if (overflow && !stop) { reason = "candidate_limit"; stop = true; }
        }
    }
    const double duration = elapsed_ms(start);
    std::printf("{\"type\":\"done\",\"reason\":\"%s\",\"tested\":%" PRIu64
        ",\"consumed\":%" PRIu64 ",\"device_evaluated\":%" PRIu64
        ",\"speculative_evaluations\":%" PRIu64 ",\"matches\":%" PRIu64
        ",\"batches\":%" PRIu64 ",\"batch_limit\":%u,\"elapsed_ms\":%.6f,\"kernel_ms\":%.6f,"
        "\"sample_evaluations\":%" PRIu64 ",\"sample_mismatches\":%" PRIu64 ","
        "\"selected_plan\":{\"version\":%u,\"batch_size\":%u,\"threads\":%u,"
        "\"check_mode\":\"%s\",\"sample_order\":\"%s\"},"
        "\"backend\":\"cuda\",\"timeout_scope\":\"between_synchronized_batches_including_device_setup\"}\n",
        reason, evaluated, consumed, evaluated, evaluated - consumed, found, batches, plan.batch_size,
        duration, kernel_ms, sample_evaluations, sample_mismatches,
        plan.version, plan.batch_size, plan.threads,
        plan.full_samples ? "full_samples" : "early_exit", plan.reverse_samples ? "reverse" : "original");
    if (allocated) {
        checked(cudaEventDestroy(event_start)); checked(cudaEventDestroy(event_end));
        checked(cudaFree(device_results)); checked(cudaFree(device_samples)); checked(cudaFree(device_operations));
    }
    return std::fflush(stdout) ? 2 : 0;
}
