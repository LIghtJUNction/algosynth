#ifndef ALGOSYNTH_STRUCTURED_SEARCH_H
#define ALGOSYNTH_STRUCTURED_SEARCH_H
#define _POSIX_C_SOURCE 200809L
#include <ctype.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#ifdef __CUDACC__
#define SS_HD __host__ __device__
#else
#define SS_HD
#endif

enum { SS_MAX_REGISTERS = 32, SS_MAX_PARAMETERS = 32, SS_MAX_LENGTH = 16,
       SS_MAX_SAMPLES = 4096, SS_MAX_GRAMMAR = 65536, SS_MAX_WORDS = 4000000 };

typedef struct { unsigned kind; uint64_t value; } SSOperand;
typedef struct { unsigned op, dst, arity; SSOperand args[3]; } SSInstruction;
typedef struct { uint64_t length, value_offset, parameter_offset, expected; } SSSample;
typedef struct {
    unsigned registers, parameters, result, max_length;
    uint64_t max_candidates, timeout_ns, max_matches;
    size_t grammar_count, sample_count, word_count;
    SSOperand initial[SS_MAX_REGISTERS];
    SSInstruction *grammar;
    SSSample *samples;
    uint64_t *values, *parameter_values;
} SSProblem;

static inline void ss_fail(const char *message) {
    fprintf(stderr, "algosynth-structured-search: %s\n", message);
    exit(2);
}

static inline uint64_t ss_read_integer(void) {
    int character;
    do { character = fgetc(stdin); } while (character != EOF && isspace((unsigned char)character));
    if (character == EOF) ss_fail("missing unsigned decimal integer");
    uint64_t value = 0;
    do {
        if (character < '0' || character > '9') ss_fail("input requires unsigned decimal integers");
        unsigned digit = (unsigned)(character - '0');
        if (value > (UINT64_MAX - digit) / 10) ss_fail("integer exceeds uint64 range");
        value = value * 10 + digit;
        character = fgetc(stdin);
    } while (character != EOF && !isspace((unsigned char)character));
    if (ferror(stdin)) ss_fail("input read failed");
    return value;
}

static inline unsigned ss_read_bounded(unsigned maximum, const char *message) {
    uint64_t value = ss_read_integer();
    if (value > maximum) ss_fail(message);
    return (unsigned)value;
}

static inline void *ss_allocate(size_t count, size_t size) {
    if (count && size > SIZE_MAX / count) ss_fail("allocation size overflow");
    void *result = calloc(count ? count : 1, size);
    if (!result) ss_fail("allocation failed");
    return result;
}

static inline SSOperand ss_read_operand(const SSProblem *problem, int initial) {
    SSOperand operand;
    operand.kind = ss_read_bounded(5, "unknown operand kind");
    operand.value = ss_read_integer();
    if ((operand.kind == 0 && operand.value >= problem->registers) ||
        (operand.kind == 1 && operand.value >= problem->parameters)) ss_fail("operand index is outside the machine interface");
    if (operand.kind >= 3 && operand.value != 0) ss_fail("special operands require zero payload");
    if (initial && operand.kind != 1 && operand.kind != 2 && operand.kind != 5) ss_fail("invalid initial state operand");
    return operand;
}

static inline SSProblem ss_read_problem(void) {
    SSProblem problem = {0};
    problem.registers = ss_read_bounded(SS_MAX_REGISTERS, "too many state registers");
    problem.parameters = ss_read_bounded(SS_MAX_PARAMETERS, "too many scalar parameters");
    problem.result = ss_read_bounded(SS_MAX_REGISTERS - 1, "result register is out of range");
    problem.max_length = ss_read_bounded(SS_MAX_LENGTH, "body search length exceeds 16");
    problem.max_candidates = ss_read_integer();
    uint64_t timeout_ms = ss_read_integer();
    problem.max_matches = ss_read_integer();
    problem.grammar_count = ss_read_bounded(SS_MAX_GRAMMAR, "grammar exceeds 65536 entries");
    problem.sample_count = ss_read_bounded(SS_MAX_SAMPLES, "sample count exceeds 4096");
    if (!problem.registers || problem.result >= problem.registers ||
        !problem.grammar_count || !problem.sample_count) ss_fail("invalid zero count or result register");
    if (timeout_ms > UINT64_MAX / UINT64_C(1000000)) ss_fail("timeout overflows nanoseconds");
    problem.timeout_ns = timeout_ms * UINT64_C(1000000);
    for (unsigned index = 0; index < problem.registers; ++index) problem.initial[index] = ss_read_operand(&problem, 1);
    problem.grammar = (SSInstruction *)ss_allocate(problem.grammar_count, sizeof(SSInstruction));
    for (size_t index = 0; index < problem.grammar_count; ++index) {
        SSInstruction *instruction = &problem.grammar[index];
        instruction->op = ss_read_bounded(16, "unknown operation");
        instruction->dst = ss_read_bounded(problem.registers - 1, "destination register is out of range");
        instruction->arity = ss_read_bounded(3, "operation has too many operands");
        unsigned expected = instruction->op < 3 ? 1 : instruction->op == 16 ? 3 : 2;
        if (instruction->arity != expected) ss_fail("operation has incorrect operand count");
        for (unsigned arg = 0; arg < instruction->arity; ++arg) instruction->args[arg] = ss_read_operand(&problem, 0);
    }
    problem.samples = (SSSample *)ss_allocate(problem.sample_count, sizeof(SSSample));
    problem.parameter_values = (uint64_t *)ss_allocate(problem.sample_count * problem.parameters, sizeof(uint64_t));
    size_t capacity = 256;
    problem.values = (uint64_t *)ss_allocate(capacity, sizeof(uint64_t));
    for (size_t index = 0; index < problem.sample_count; ++index) {
        SSSample *sample = &problem.samples[index];
        sample->length = ss_read_integer();
        if (sample->length > SS_MAX_WORDS - problem.word_count) ss_fail("sample slices exceed the 4000000-word search budget");
        sample->value_offset = problem.word_count;
        sample->parameter_offset = index * problem.parameters;
        problem.word_count += (size_t)sample->length;
        if (problem.word_count > capacity) {
            while (capacity < problem.word_count) capacity = capacity > SS_MAX_WORDS / 2 ? SS_MAX_WORDS : capacity * 2;
            uint64_t *grown = (uint64_t *)realloc(problem.values, capacity * sizeof(uint64_t));
            if (!grown) ss_fail("slice allocation failed");
            problem.values = grown;
        }
        for (unsigned param = 0; param < problem.parameters; ++param) problem.parameter_values[sample->parameter_offset + param] = ss_read_integer();
        for (uint64_t item = 0; item < sample->length; ++item) problem.values[sample->value_offset + item] = ss_read_integer();
        sample->expected = ss_read_integer();
    }
    int trailing;
    while ((trailing = fgetc(stdin)) != EOF) if (!isspace((unsigned char)trailing)) ss_fail("unexpected trailing input");
    if (ferror(stdin)) ss_fail("input read failed");
    return problem;
}

static inline void ss_free_problem(SSProblem *problem) {
    free(problem->grammar);
    free(problem->samples);
    free(problem->values);
    free(problem->parameter_values);
}

SS_HD static inline uint64_t ss_now(void) {
#ifdef __CUDA_ARCH__
    uint64_t value;
    asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(value));
    return value;
#else
    struct timespec value;
    if (clock_gettime(CLOCK_MONOTONIC, &value)) ss_fail("cannot read monotonic clock");
    return (uint64_t)value.tv_sec * UINT64_C(1000000000) + (uint64_t)value.tv_nsec;
#endif
}

SS_HD static inline uint64_t ss_operand(SSOperand operand, const uint64_t *state,
                                       uint64_t item, uint64_t index, uint64_t length,
                                       const uint64_t *parameters) {
    switch (operand.kind) {
        case 0: return state[operand.value];
        case 1: return parameters[operand.value];
        case 2: return operand.value;
        case 3: return item;
        case 4: return index;
        default: return length;
    }
}

SS_HD static inline uint64_t ss_operation(unsigned op, uint64_t first, uint64_t second, uint64_t third) {
    unsigned shift = (unsigned)(second & 63);
    switch (op) {
        case 0: return first;
        case 1: return ~first;
        case 2: return -first;
        case 3: return first + second;
        case 4: return first - second;
        case 5: return first * second;
        case 6: return first ^ second;
        case 7: return first & second;
        case 8: return first | second;
        case 9: return first << shift;
        case 10: return first >> shift;
        case 11: return shift ? (first << shift) | (first >> (64 - shift)) : first;
        case 12: return shift ? (first >> shift) | (first << (64 - shift)) : first;
        case 13: return first == second;
        case 14: return first < second;
        case 15: return first <= second;
        default: return first ? second : third;
    }
}

SS_HD static inline int ss_evaluate(const SSOperand *initial, unsigned registers, unsigned result,
                                    const SSInstruction *grammar, const unsigned *indices, unsigned body_length,
                                    const SSSample *samples, size_t sample_count,
                                    const uint64_t *values, const uint64_t *parameters,
                                    uint64_t started, uint64_t budget_ns) {
    for (size_t example = 0; example < sample_count; ++example) {
        if (ss_now() - started >= budget_ns) return -1;
        const SSSample *sample = &samples[example];
        const uint64_t *params = parameters + sample->parameter_offset;
        uint64_t state[SS_MAX_REGISTERS];
        for (unsigned reg = 0; reg < registers; ++reg)
            state[reg] = ss_operand(initial[reg], state, 0, 0, sample->length, params);
        if (body_length) for (uint64_t index = 0; index < sample->length; ++index) {
            if ((index & 63) == 0 && ss_now() - started >= budget_ns) return -1;
            uint64_t item = values[sample->value_offset + index];
            for (unsigned step = 0; step < body_length; ++step) {
                const SSInstruction *instruction = &grammar[indices[step]];
                uint64_t args[3] = {0, 0, 0};
                for (unsigned arg = 0; arg < instruction->arity; ++arg)
                    args[arg] = ss_operand(instruction->args[arg], state, item, index, sample->length, params);
                state[instruction->dst] = ss_operation(instruction->op, args[0], args[1], args[2]);
            }
        }
        if (state[result] != sample->expected) return 0;
    }
    return 1;
}

static inline void ss_decode(uint64_t ordinal, size_t base, unsigned length, unsigned *indices) {
    for (unsigned position = length; position > 0; --position) {
        indices[position - 1] = (unsigned)(ordinal % base);
        ordinal /= base;
    }
}

static inline void ss_print_match(const unsigned *indices, unsigned length, uint64_t tested) {
    printf("{\"type\":\"match\",\"indices\":[");
    for (unsigned index = 0; index < length; ++index) printf("%s%u", index ? "," : "", indices[index]);
    printf("],\"tested\":%" PRIu64 ",\"length\":%u}\n", tested, length);
    fflush(stdout);
}

static inline void ss_print_done(const char *reason, uint64_t tested, uint64_t consumed,
                                uint64_t completed, uint64_t matches, uint64_t started,
                                uint64_t setup_ns, const char *backend) {
    uint64_t elapsed_ns = ss_now() - started;
    printf("{\"type\":\"done\",\"reason\":\"%s\",\"tested\":%" PRIu64
           ",\"launched_candidates\":%" PRIu64 ",\"completed_candidates\":%" PRIu64
           ",\"unfinished_candidates\":%" PRIu64 ",\"consumed\":%" PRIu64
           ",\"speculative_evaluations\":%" PRIu64 ",\"unconsumed_candidates\":%" PRIu64
           ",\"matches\":%" PRIu64 ",\"elapsed_ms\":%.3f,\"setup_ms\":%.3f"
           ",\"total_elapsed_ms\":%.3f,\"timeout_scope\":\"search_only_excludes_setup\""
           ",\"setup_scope\":\"native_input_parse_and_backend_initialization\""
           ",\"backend\":\"%s\"}\n",
           reason, tested, tested, completed, tested - completed, consumed,
           completed - consumed, tested - consumed, matches,
           (double)elapsed_ns / 1000000.0, (double)setup_ns / 1000000.0,
           (double)(setup_ns + elapsed_ns) / 1000000.0, backend);
}

#endif
