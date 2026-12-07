#define _POSIX_C_SOURCE 200809L
#include "linear_search.h"

int main(void) {
  linear_problem problem;
  if (!linear_read(&problem)) {
    fputs("invalid or overflowing exact linear search problem\n", stderr);
    return 2;
  }
  const double started = linear_now_ms();
  uint64_t tested = 0, found = 0;
  const uint64_t limit = problem.maximum < problem.count ? problem.maximum : problem.count;
  const char *reason = problem.saturated || limit < problem.count ? "budget" : "exhausted";
  if (!problem.matches) reason = "matches";
  else if (!problem.timeout_ms) reason = "timeout";
  else while (tested < limit) {
    if (linear_now_ms() - started >= (double)problem.timeout_ms) {
      reason = "timeout";
      break;
    }
    const uint64_t index = tested++;
    if (linear_matches(index, problem.rows, problem.columns, problem.bound,
                       problem.matrix, problem.target)) {
      linear_emit_match(&problem, index);
      if (++found >= problem.matches) {
        reason = "matches";
        break;
      }
    }
  }
  linear_done("cpu", reason, tested, tested, 0.0, linear_now_ms() - started, 0.0);
  return 0;
}
