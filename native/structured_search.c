#include "structured_search.h"

int main(void) {
    uint64_t setup_started = ss_now();
    SSProblem problem = ss_read_problem();
    uint64_t started = ss_now(), tested = 0, completed = 0, matches = 0;
    const char *reason = "exhausted";
    unsigned indices[SS_MAX_LENGTH] = {0};
    if (!problem.max_matches) { reason = "match_limit"; goto done; }
    for (unsigned length = 0; length <= problem.max_length; ++length) {
        for (unsigned index = 0; index < length; ++index) indices[index] = 0;
        for (;;) {
            if (tested >= problem.max_candidates) { reason = "candidate_limit"; goto done; }
            if (ss_now() - started >= problem.timeout_ns) { reason = "timeout"; goto done; }
            ++tested;
            int result = ss_evaluate(problem.initial, problem.registers, problem.result,
                                     problem.grammar, indices, length, problem.samples, problem.sample_count,
                                     problem.values, problem.parameter_values, started, problem.timeout_ns);
            if (result < 0) { reason = "timeout"; goto done; }
            ++completed;
            if (result) {
                ++matches;
                ss_print_match(indices, length, tested);
                if (matches >= problem.max_matches) { reason = "match_limit"; goto done; }
            }
            unsigned position = length;
            while (position && ++indices[position - 1] == problem.grammar_count) {
                indices[position - 1] = 0;
                --position;
            }
            if (!position) break;
        }
    }
done:
    ss_print_done(reason, tested, completed, completed, matches, started, started - setup_started, "cpu");
    ss_free_problem(&problem);
    return ferror(stdout) ? 2 : 0;
}
