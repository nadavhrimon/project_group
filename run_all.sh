#!/usr/bin/env bash
# run_all.sh
# ----------
# Solve every released benchmark instance and run the official checker
# on each output.  Prints a small summary table at the end.

set -e

INSTANCES=(small_01 small_02 medium_01)

# Solve each instance and write solution_<id>.json next to this script.
for inst in "${INSTANCES[@]}"; do
    echo "=== solving ${inst} ==="
    python3 -m solver.main "${inst}.json" "solution_${inst}.json"
    echo
done

# Validate every solution with the teacher's reference checker.
echo "=== checker results ==="
for inst in "${INSTANCES[@]}"; do
    printf '%s : ' "${inst}"
    python3 check_solution.py "${inst}.json" "solution_${inst}.json" \
        | grep -E 'OK|INFEASIBLE|TOTAL' \
        | tr '\n' ' '
    echo
done
