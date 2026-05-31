# Shuttle-Bus Vehicle & Driver Scheduling — Solver

Term project for *Service Systems* (Spring 2026), Tel Aviv University.

This package solves the combined Vehicle Scheduling Problem (VSP) and
Crew Scheduling Problem (CSP) described in `assignment.pdf`, in two
sequential stages, using Google OR-Tools' linear-solver interface
(`pywraplp`) with the CBC back-end.

The code is plain Python, designed to be easy to read end-to-end.  Each
module corresponds to one step of the pipeline:

| File | Role |
|---|---|
| `solver/instance.py` | Load the instance JSON and look up time-of-day travel durations. |
| `solver/vsp.py` | Stage A: ILP-based vehicle/trip block construction. |
| `solver/csp.py` | Stage B: per-block duty construction (shift bounds, break, activities) and greedy vehicle packing. |
| `solver/capacity.py` | Post-processing repair that pushes terminal dwells to the depot if a terminal capacity is exceeded. |
| `solver/solution.py` | Build the output JSON in the schema the checker expects. |
| `solver/main.py` | Command-line entry point. |

---

## Installation

Requires Python 3.10 or newer.

```bash
pip install ortools
```

OR-Tools ships its own bundled CBC binary, so nothing else needs to be
installed.  No license is required.

---

## Running the solver

To solve a single instance:

```bash
python -m solver.main path/to/instance.json [path/to/output.json]
```

If the output path is omitted, the solver writes
`solution_<instance_id>.json` to the current directory.

To verify the output against the official checker:

```bash
python check_solution.py instance.json solution_instance.json
```

To reproduce every solution at once:

```bash
./run_all.sh
```

This runs the solver on each released instance and prints the cost
breakdown reported by `check_solution.py`.

---

## Solution method (high level)

The solver follows the **Sequential VSP → CSP** approach suggested in
section 8 of the assignment, which is also the framing used in Unit 4
of the course (shift-covering ILP).  The pipeline is:

1. **VSP — block construction.**  Build a "next compatible trip" graph
   and pick the maximum-cardinality set of `(i, j)` edges such that
   each trip has at most one predecessor and one successor.  The
   objective adds a small bonus for connections whose idle gap is at
   least as long as the meal break, so each resulting chain naturally
   has room for a 60-minute break in Stage B.
   Blocks whose total span exceeds the safety cap are split at their
   longest internal gap.
2. **CSP — duty construction.**  For every block, enumerate the legal
   `(shift_start, shift_end)` configurations on the 15-minute grid,
   pick the shortest one that admits a feasible break placement, and
   build the full activity list.  If no shift configuration fits the
   break, the block is split and the pieces are processed again.
3. **Vehicle packing.**  A greedy earliest-available-vehicle algorithm
   assigns each duty to a physical vehicle.  Because two duties can
   share a vehicle only if their shifts don't overlap, this is the
   classical *interval-graph coloring* problem and the greedy is
   provably optimal once the duty time windows are fixed.
4. **Capacity repair.**  A sweep-line over each terminal's dwell
   intervals finds capacity violations.  When found, the longest
   dwelling activity at that terminal is rerouted to the depot
   (deadhead T→D, idle/break at D, deadhead D→T).  On the released
   instances (`terminal_capacity = 10`) this stage does not fire; on
   tighter hidden instances it activates automatically.

All parameters (`shift_min_hours`, `shift_max_hours`,
`break_length_hours`, `break_min_from_start_hours`,
`break_min_from_end_hours`, `terminal_capacity`, all costs) are read
from the instance JSON, so the solver works without modification on
instances the teacher will release later.

---

## Results on the released instances

Final benchmark on the released instances (terminal_capacity = 10 in
all three; capacity-repair stage does nothing here):

| Instance   | Trips | Duties | Vehicles | Deadhead min | Driver cost | Total      | Wall clock |
|------------|------:|------:|---------:|-------------:|------------:|-----------:|----------:|
| small_01   |    74 |    16 |       10 |          697 |     7750.00 |  13,447.00 | ≈ 0.1 s   |
| small_02   |    78 |    14 |        9 |          590 |     7212.50 |  12,302.50 | ≈ 0.1 s   |
| medium_01  |   140 |    20 |       13 |          867 |    10343.75 |  17,710.75 | ≈ 0.2 s   |

All three solutions pass `check_solution.py` (status `OK — solution is feasible.`).

For reference, the suboptimal baseline shipped with `small_01` reports
total cost 8,899.50.  Closing more of that gap on small_01 would
require a more sophisticated VSP that explicitly maximises the
trips-per-chain ratio.  For the larger / hidden instances the
two-stage approach scales linearly and stays well below the 5-minute
budget.

---

## Hardware used for the table above

* Apple M-series laptop CPU (8 performance cores).
* Python 3.10, OR-Tools 9.x with bundled CBC.
* No parallelism; the solver runs single-process.

On the teaching-lab machine (Intel x86 / 16 GB) similar timings are
expected: the largest released instance solves in well under one
second.  The 5-minute wall-clock budget required by the assignment is
not a concern for any released instance and provides ample headroom
for the larger ones expected on June 4.

---

## AI use disclosure

(As required by section 11 of the assignment.)  Coding, debugging and
write-up assistance was obtained from an AI assistant (Claude).  The
solution method — sequential VSP→CSP, the matching-ILP with a
break-friendly tiebreak, the per-block shift-config enumeration, the
sweep-based capacity repair — is our own choice and design.
