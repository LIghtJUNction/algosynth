#ifndef ALGOSYNTH_LINEAR_SEARCH_H
#define ALGOSYNTH_LINEAR_SEARCH_H

#include <stdint.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <limits.h>
#include <time.h>
#include <ctype.h>
#include <string.h>

#define LINEAR_MAX_ROWS 64
#define LINEAR_MAX_COLUMNS 12
#define LINEAR_BATCH 65536U

#ifdef __CUDACC__
#define LINEAR_HD __host__ __device__
#else
#define LINEAR_HD
#endif

typedef struct {
  int rows, columns, bound;
  uint64_t maximum, timeout_ms, matches;
  int64_t matrix[LINEAR_MAX_ROWS * LINEAR_MAX_COLUMNS];
  int64_t target[LINEAR_MAX_ROWS];
  uint64_t count;
  int saturated;
} linear_problem;

static double linear_now_ms(void) {
  struct timespec time;
  clock_gettime(CLOCK_MONOTONIC, &time);
  return (double)time.tv_sec * 1000.0 + (double)time.tv_nsec / 1000000.0;
}

/* Digits enumerate 0, +1, -1, +2, -2, ...; first coefficient varies fastest. */
LINEAR_HD static int64_t linear_digit(uint64_t digit) {
  return (digit & 1U) ? (int64_t)((digit + 1U) / 2U) : -(int64_t)(digit / 2U);
}

LINEAR_HD static int linear_matches(uint64_t index, int rows, int columns,
                                    int bound, const int64_t *matrix,
                                    const int64_t *target) {
  int64_t coefficients[LINEAR_MAX_COLUMNS];
  const uint64_t radix = (uint64_t)bound * 2U + 1U;
  for (int column = 0; column < columns; ++column) {
    coefficients[column] = linear_digit(index % radix);
    index /= radix;
  }
  for (int row = 0; row < rows; ++row) {
    int64_t sum = 0;
    for (int column = 0; column < columns; ++column)
      sum += matrix[row * columns + column] * coefficients[column];
    if (sum != target[row]) return 0;
  }
  return 1;
}

static void linear_emit_match(const linear_problem *problem, uint64_t index) {
  printf("{\"type\":\"match\",\"rank\":%" PRIu64 ",\"numerators\":[", index + 1U);
  const uint64_t radix = (uint64_t)problem->bound * 2U + 1U;
  for (int column = 0; column < problem->columns; ++column) {
    if (column) putchar(',');
    printf("%" PRId64, linear_digit(index % radix));
    index /= radix;
  }
  puts("]}");
}

/* Read a complete decimal token without scanf's sign conversion, overflow,
   or acceptance of prefixes such as the "1" in "1.5". */
static int linear_read_decimal(uint64_t *value, int signed_input, int *negative) {
  int character;
  do { character = fgetc(stdin); }
  while (character != EOF && isspace((unsigned char)character));
  int sign = 0;
  if (signed_input && (character == '-' || character == '+')) {
    sign = character == '-';
    character = fgetc(stdin);
  }
  if (character < '0' || character > '9') return 0;
  const uint64_t maximum = signed_input ? (uint64_t)INT64_MAX : UINT64_MAX;
  uint64_t result = 0;
  do {
    if (character < '0' || character > '9') return 0;
    const unsigned digit = (unsigned)(character - '0');
    if (result > (maximum - digit) / 10U) return 0;
    result = result * 10U + digit;
    character = fgetc(stdin);
  } while (character != EOF && !isspace((unsigned char)character));
  if (ferror(stdin)) return 0;
  *value = result;
  if (negative) *negative = sign;
  return 1;
}

static int linear_read_signed(int64_t *value) {
  uint64_t magnitude;
  int negative;
  if (!linear_read_decimal(&magnitude, 1, &negative)) return 0;
  *value = negative ? -(int64_t)magnitude : (int64_t)magnitude;
  return 1;
}

static int linear_read(linear_problem *problem) {
  uint64_t rows, columns, bound;
  memset(problem, 0, sizeof(*problem));
  if (!linear_read_decimal(&rows, 0, NULL) ||
      !linear_read_decimal(&columns, 0, NULL) ||
      !linear_read_decimal(&bound, 0, NULL) ||
      !linear_read_decimal(&problem->maximum, 0, NULL) ||
      !linear_read_decimal(&problem->timeout_ms, 0, NULL) ||
      !linear_read_decimal(&problem->matches, 0, NULL)) return 0;
  if (rows > LINEAR_MAX_ROWS || columns > LINEAR_MAX_COLUMNS || bound > 65536) return 0;
  problem->rows = (int)rows;
  problem->columns = (int)columns;
  problem->bound = (int)bound;
  for (int row = 0; row < problem->rows; ++row) {
    if (!linear_read_signed(&problem->target[row])) return 0;
    uint64_t absolute_sum = 0;
    for (int column = 0; column < problem->columns; ++column) {
      int64_t value;
      if (!linear_read_signed(&value)) return 0;
      problem->matrix[row * problem->columns + column] = value;
      uint64_t absolute = (uint64_t)(value < 0 ? -value : value);
      /* At bound zero every product is zero, including rows whose unscaled
         absolute coefficient sum is larger than int64. */
      if (problem->bound) {
        if (absolute > (uint64_t)INT64_MAX - absolute_sum) return 0;
        absolute_sum += absolute;
      }
    }
    uint64_t absolute_target = (uint64_t)(problem->target[row] < 0 ?
                                         -problem->target[row] : problem->target[row]);
    if (problem->bound && absolute_sum >
        ((uint64_t)INT64_MAX - absolute_target) / (uint64_t)problem->bound) return 0;
  }
  int trailing;
  while ((trailing = fgetc(stdin)) != EOF)
    if (!isspace((unsigned char)trailing)) return 0;
  if (ferror(stdin)) return 0;
  problem->count = 1;
  problem->saturated = 0;
  const uint64_t radix = (uint64_t)problem->bound * 2U + 1U;
  for (int column = 0; column < problem->columns; ++column) {
    if (problem->count > UINT64_MAX / radix) {
      problem->count = UINT64_MAX;
      problem->saturated = 1;
      break;
    }
    problem->count *= radix;
  }
  return 1;
}

static void linear_done(const char *backend, const char *reason,
                        uint64_t tested, uint64_t consumed,
                        double setup_ms, double elapsed_ms, double kernel_ms) {
  printf("{\"type\":\"done\",\"backend\":\"%s\",\"reason\":\"%s\","
         "\"tested\":%" PRIu64 ",\"consumed\":%" PRIu64 ","
         "\"speculative_evaluations\":%" PRIu64 ",\"setup_ms\":%.9f,"
         "\"elapsed_ms\":%.9f,\"kernel_ms\":%.9f,"
         "\"timeout_scope\":\"enumeration_only_excludes_backend_setup_and_proof\"}\n",
         backend, reason, tested, consumed, tested - consumed, setup_ms, elapsed_ms, kernel_ms);
}

#endif
