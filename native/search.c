#define _POSIX_C_SOURCE 200809L

#include <ctype.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

enum { MAX_LENGTH = 16, MAX_SAMPLES = 4096, MAX_OPERATIONS = 65536 };

typedef struct {
    unsigned code;
    uint64_t argument;
} Operation;

typedef struct {
    uint64_t max_candidates;
    uint64_t timeout_ms;
    uint64_t max_matches;
    uint64_t started_ns;
    uint64_t tested;
    uint64_t matches;
    size_t sample_count;
    const uint64_t *expected;
} Search;

static void fail(const char *message) {
    fprintf(stderr, "algosynth-search: %s\n", message);
    exit(2);
}

static uint64_t read_integer(void) {
    int character;
    do {
        character = fgetc(stdin);
    } while (character != EOF && isspace((unsigned char)character));
    if (character == EOF) {
        fail("missing unsigned integer in input");
    }

    uint64_t value = 0;
    do {
        if (character < '0' || character > '9') {
            fail("input requires unsigned decimal integers");
        }
        unsigned digit = (unsigned)(character - '0');
        if (value > (UINT64_MAX - digit) / 10) {
            fail("input integer exceeds uint64 range");
        }
        value = value * 10 + digit;
        character = fgetc(stdin);
    } while (character != EOF && !isspace((unsigned char)character));
    if (ferror(stdin)) {
        fail("failed to read input");
    }
    return value;
}

static void require_end_of_input(void) {
    int character;
    while ((character = fgetc(stdin)) != EOF) {
        if (!isspace((unsigned char)character)) {
            fail("unexpected data after samples");
        }
    }
    if (ferror(stdin)) {
        fail("failed to read input");
    }
}

static uint64_t monotonic_ns(void) {
    struct timespec timestamp;
    if (clock_gettime(CLOCK_MONOTONIC, &timestamp) != 0) {
        fail("cannot read monotonic clock");
    }
    return (uint64_t)timestamp.tv_sec * UINT64_C(1000000000) +
           (uint64_t)timestamp.tv_nsec;
}

static uint64_t rotate_left(uint64_t value, unsigned count) {
    return count == 0 ? value : (value << count) | (value >> (64 - count));
}

static uint64_t rotate_right(uint64_t value, unsigned count) {
    return count == 0 ? value : (value >> count) | (value << (64 - count));
}

static void apply_operation(Operation operation, const uint64_t *input,
                            uint64_t *output, const uint64_t *x,
                            const uint64_t *y, size_t count) {
    const uint64_t argument = operation.argument;
    const unsigned shift = (unsigned)(argument & 63);
#define APPLY(expression)                                                       \
    do {                                                                        \
        for (size_t sample = 0; sample < count; ++sample) {                       \
            output[sample] = (expression);                                       \
        }                                                                       \
    } while (0)
    switch (operation.code) {
    case 0: APPLY(x[sample]); break;
    case 1: APPLY(y[sample]); break;
    case 2: APPLY(argument); break;
    case 3: APPLY(input[sample] + x[sample]); break;
    case 4: APPLY(input[sample] + y[sample]); break;
    case 5: APPLY(input[sample] + argument); break;
    case 6: APPLY(input[sample] - x[sample]); break;
    case 7: APPLY(input[sample] - y[sample]); break;
    case 8: APPLY(input[sample] - argument); break;
    case 9: APPLY(input[sample] * x[sample]); break;
    case 10: APPLY(input[sample] * y[sample]); break;
    case 11: APPLY(input[sample] * argument); break;
    case 12: APPLY(input[sample] ^ x[sample]); break;
    case 13: APPLY(input[sample] ^ y[sample]); break;
    case 14: APPLY(input[sample] ^ argument); break;
    case 15: APPLY(input[sample] & x[sample]); break;
    case 16: APPLY(input[sample] & y[sample]); break;
    case 17: APPLY(input[sample] & argument); break;
    case 18: APPLY(input[sample] | x[sample]); break;
    case 19: APPLY(input[sample] | y[sample]); break;
    case 20: APPLY(input[sample] | argument); break;
    case 21: APPLY(~input[sample]); break;
    case 22: APPLY(UINT64_C(0) - input[sample]); break;
    case 23: APPLY(input[sample] << shift); break;
    case 24: APPLY(input[sample] >> shift); break;
    case 25: APPLY(rotate_left(input[sample], shift)); break;
    case 26: APPLY(rotate_right(input[sample], shift)); break;
    case 27: APPLY(x[sample] + input[sample] * argument); break;
    case 28: APPLY(y[sample] + input[sample] * argument); break;
    case 29: APPLY(x[sample] + y[sample] * argument); break;
    case 30: APPLY(y[sample] + x[sample] * argument); break;
    default: fail("invalid internal opcode");
    }
#undef APPLY
}

static const char *before_candidate(const Search *search) {
    if (search->tested >= search->max_candidates) {
        return "candidate_limit";
    }
    if ((search->tested & 255) == 0 &&
        (monotonic_ns() - search->started_ns) / UINT64_C(1000000) >=
            search->timeout_ms) {
        return "timeout";
    }
    return NULL;
}

static bool record_candidate(Search *search, const uint64_t *values,
                             const size_t *indices, size_t length) {
    ++search->tested;
    for (size_t sample = 0; sample < search->sample_count; ++sample) {
        if (values[sample] != search->expected[sample]) {
            return false;
        }
    }
    ++search->matches;
    fputs("{\"type\":\"match\",\"indices\":[", stdout);
    for (size_t index = 0; index < length; ++index) {
        printf("%s%zu", index == 0 ? "" : ",", indices[index]);
    }
    printf("],\"tested\":%" PRIu64 ",\"length\":%zu}\n", search->tested,
           length);
    if (fflush(stdout) != 0) {
        fail("failed to write search result");
    }
    return search->matches >= search->max_matches;
}

static const char *enumerate(Search *search, const Operation *operations,
                             size_t operation_count, size_t max_length,
                             const uint64_t *x, const uint64_t *y,
                             uint64_t *vectors) {
    size_t indices[MAX_LENGTH] = {0};
    if (search->max_matches == 0) {
        return "match_limit";
    }
    const char *reason = before_candidate(search);
    if (reason != NULL) {
        return reason;
    }
    if (record_candidate(search, x, indices, 0)) {
        return "match_limit";
    }
    if (operation_count == 0) {
        return "exhausted";
    }
    for (size_t length = 1; length <= max_length; ++length) {
        size_t next[MAX_LENGTH] = {0};
        size_t depth = 0;
        for (;;) {
            if (next[depth] == operation_count) {
                if (depth == 0) {
                    break;
                }
                --depth;
                continue;
            }
            size_t operation_index = next[depth]++;
            indices[depth] = operation_index;
            if (depth + 1 == length) {
                reason = before_candidate(search);
                if (reason != NULL) {
                    return reason;
                }
            }
            const uint64_t *input = depth == 0 ? x :
                vectors + depth * search->sample_count;
            uint64_t *output = vectors + (depth + 1) * search->sample_count;
            apply_operation(operations[operation_index], input, output, x, y,
                            search->sample_count);
            if (depth + 1 == length) {
                if (record_candidate(search, output, indices, length)) {
                    return "match_limit";
                }
            } else {
                ++depth;
                next[depth] = 0;
            }
        }
    }
    return "exhausted";
}

int main(void) {
    uint64_t max_length = read_integer();
    uint64_t max_candidates = read_integer();
    uint64_t timeout_ms = read_integer();
    uint64_t max_matches = read_integer();
    uint64_t operation_count = read_integer();
    uint64_t sample_count = read_integer();
    if (max_length > MAX_LENGTH) {
        fail("max_length must be at most 16");
    }
    if (operation_count > MAX_OPERATIONS) {
        fail("op_count must be at most 65536");
    }
    if (sample_count == 0 || sample_count > MAX_SAMPLES) {
        fail("sample_count must be between 1 and 4096");
    }

    Operation *operations = calloc(operation_count == 0 ? 1 :
                                   (size_t)operation_count, sizeof(*operations));
    uint64_t *samples = malloc((size_t)sample_count * 3 * sizeof(*samples));
    uint64_t *vectors = malloc(((size_t)max_length + 1) * (size_t)sample_count *
                               sizeof(*vectors));
    if (operations == NULL || samples == NULL || vectors == NULL) {
        free(operations);
        free(samples);
        free(vectors);
        fail("cannot allocate search buffers");
    }
    for (size_t index = 0; index < (size_t)operation_count; ++index) {
        uint64_t code = read_integer();
        uint64_t argument = read_integer();
        if (code > 30) {
            fail("opcode must be between 0 and 30");
        }
        operations[index] = (Operation){(unsigned)code, argument};
    }
    uint64_t *x = samples;
    uint64_t *y = samples + sample_count;
    uint64_t *expected = samples + sample_count * 2;
    for (size_t sample = 0; sample < (size_t)sample_count; ++sample) {
        x[sample] = read_integer();
        y[sample] = read_integer();
        expected[sample] = read_integer();
    }
    require_end_of_input();

    Search search = {max_candidates, timeout_ms, max_matches, monotonic_ns(),
                     0, 0, (size_t)sample_count, expected};
    const char *reason = enumerate(&search, operations, (size_t)operation_count,
                                   (size_t)max_length, x, y, vectors);
    double elapsed_ms = (double)(monotonic_ns() - search.started_ns) / 1000000.0;
    printf("{\"type\":\"done\",\"reason\":\"%s\",\"tested\":%" PRIu64
           ",\"matches\":%" PRIu64 ",\"elapsed_ms\":%.3f}\n",
           reason, search.tested, search.matches, elapsed_ms);
    int exit_status = fflush(stdout) == 0 ? 0 : 2;
    free(vectors);
    free(samples);
    free(operations);
    return exit_status;
}
