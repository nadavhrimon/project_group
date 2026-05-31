"""
vsp.py
------
Stage A of the solver: the Vehicle Scheduling Problem.

We partition the timetable's service trips into "blocks".  A block is a
chain of trips that the SAME vehicle can perform without going back to
the depot:

    block = [trip_a, trip_b, trip_c, ...]
    where  destination(trip_a) == origin(trip_b),
           end_min(trip_a)     <= departure_min(trip_b)
    (and the same for every consecutive pair)

Each block will become exactly one driver duty in Stage B.

We solve a small Integer Linear Program (in the spirit of the
shift-covering ILP from Unit 4 of the course): we pick a maximum set of
"trip i immediately precedes trip j" connections such that every trip
has at most one predecessor and at most one successor.  Maximising the
number of connections is the same as minimising the number of blocks
(N trips with K connections leaves N - K blocks).

If a block's time span ends up too long to fit in an 11-hour shift, we
split it into smaller pieces at the end (see split_long_blocks).

We use Google's OR-Tools linear-solver interface (pywraplp).  The
assignment explicitly lists OR-Tools as an allowed solver.  The default
MILP back-end CBC ships with the package, so there is nothing extra to
install on the teaching-lab machine beyond `pip install ortools`.
"""

from ortools.sat.python import cp_model


# ---------------------------------------------------------------------------
# Utility: accurate natural chain-start for a trip
# ---------------------------------------------------------------------------

def accurate_nat_start(instance, trip):
    """
    Return the latest minute s such that a driver departing the depot at s
    arrives at trip's origin in time for the scheduled departure:

        s + travel(D -> origin, s) <= departure_min

    Using only the departure bucket's travel time (the approximation in
    `natural_window`) under-estimates s when the driver would actually
    leave in a FASTER bucket just before the trip's bucket boundary.
    We scan forward from the approximation to the exact value; the scan
    covers at most max_travel_time steps (< 60 in any real instance).
    """
    departure = trip["departure_min"]
    origin    = trip["origin"]
    approx    = departure - instance.travel.minutes("D", origin, departure)
    best      = approx
    for s in range(approx + 1, departure + 1):
        dh = instance.travel.minutes("D", origin, s)
        if s + dh <= departure:
            best = s
    return best


# ---------------------------------------------------------------------------
# Step 1: which pairs of trips can be back-to-back on one vehicle?
# ---------------------------------------------------------------------------

def find_compatible_pairs(instance):
    """
    Return a list of (i, j) index pairs such that trip j can immediately
    follow trip i on the same vehicle (and same driver):

        * destination(i) == origin(j)
        * end_min(i) <= departure_min(j)
        * the 2-trip natural span fits within shift_max_hours
          (necessary condition: if even the minimal chain {i, j} starting
           right after the depot outbound doesn't fit in one shift, the
           pair can never appear in any feasible duty)

    The 2-trip span filter is the key correctness guard: without it the
    ILP freely chains trips across the full 20-hour service day, creating
    blocks with natural spans of 16-19 hours that must then be split into
    many pieces, dramatically inflating the vehicle count.
    """
    trips = instance.trips
    shift_max_min = instance.params["shift_max_hours"] * 60
    pairs = []

    for i, ti in enumerate(trips):
        end_i     = instance.trip_end_min(ti)
        ns_i      = accurate_nat_start(instance, ti)

        for j, tj in enumerate(trips):
            if i == j:
                continue
            if tj["origin"] != ti["destination"]:
                continue
            if tj["departure_min"] < end_i:
                continue

            # 2-trip feasibility: if i started a new chain and j followed
            # immediately, would the chain fit in one shift?
            end_j     = instance.trip_end_min(tj)
            back_dh_j = instance.travel.minutes(tj["destination"], "D", end_j)
            if end_j + back_dh_j - ns_i > shift_max_min:
                continue

            pairs.append((i, j))

    return pairs


# ---------------------------------------------------------------------------
# Step 2: the matching ILP (with OR-Tools)
# ---------------------------------------------------------------------------

def solve_block_partition(instance, time_limit_seconds=30):
    """
    Choose which compatible pairs (i, j) become actual "i is followed by j"
    decisions, enforcing:

        * every trip has at most one predecessor
        * every trip has at most one successor
        * every resulting chain fits in one shift (shift_max_hours)

    The chain-length constraint uses a CP-SAT integer variable
    cs[i] = "accurate natural depot-departure minute of the chain containing i".
    The key constraint is expressed with OnlyEnforceIf (no big-M needed):
        x[k,i]=1  =>  cs[i] == cs[k]
    Combined with:
        cs[i] in [nat_end(i) - shift_max, nat_start_accurate(i)]
    this guarantees nat_end(last_in_chain) - nat_start(first_in_chain) <= shift_max.

    CP-SAT is used instead of CBC because the conditional-equality
    propagation is much tighter than the equivalent big-M LP relaxation,
    allowing the solver to prove optimality quickly.
    """
    trips = instance.trips
    pairs = find_compatible_pairs(instance)

    model = cp_model.CpModel()

    # Binary decision variables
    x = {}
    for (i, j) in pairs:
        x[(i, j)] = model.new_bool_var(f"x_{i}_{j}")

    # At most one predecessor / successor per trip
    for j_target in range(len(trips)):
        incoming = [x[(i, j)] for (i, j) in pairs if j == j_target]
        if incoming:
            model.add(sum(incoming) <= 1)

    for i_source in range(len(trips)):
        outgoing = [x[(i, j)] for (i, j) in pairs if i == i_source]
        if outgoing:
            model.add(sum(outgoing) <= 1)

    # ------------------------------------------------------------------
    # Chain-length constraints via conditional equality (no big-M)
    # ------------------------------------------------------------------
    shift_max_min = int(instance.params["shift_max_hours"] * 60)

    nat_start_arr = []
    nat_end_arr   = []
    for ti in trips:
        nat_start_arr.append(accurate_nat_start(instance, ti))
        end   = instance.trip_end_min(ti)
        bk_dh = instance.travel.minutes(ti["destination"], "D", end)
        nat_end_arr.append(end + bk_dh)

    cs = []
    for i in range(len(trips)):
        lb = max(0, nat_end_arr[i] - shift_max_min)
        ub = nat_start_arr[i]
        cs.append(model.new_int_var(lb, ub, f"cs_{i}"))

    # If x[k,i]=1, enforce cs[i] == cs[k] (no big-M; CP-SAT handles this natively).
    for (k, i) in pairs:
        model.add(cs[i] == cs[k]).only_enforce_if(x[(k, i)])

    # ------------------------------------------------------------------
    # Objective: maximise connections; tiebreak toward break-friendly gaps.
    # Scale by 1000 so the integer tiebreak (weight 1) never overrides
    # the main term.
    # ------------------------------------------------------------------
    break_len_min = instance.params["break_length_hours"] * 60

    def wait(i, j):
        return trips[j]["departure_min"] - instance.trip_end_min(trips[i])

    SCALE = 1000
    main_term     = sum(x[(i, j)] for (i, j) in pairs)
    big_gap_bonus = sum(x[(i, j)] for (i, j) in pairs if wait(i, j) >= break_len_min)
    model.maximize(SCALE * main_term + big_gap_bonus)

    cp_solver = cp_model.CpSolver()
    cp_solver.parameters.max_time_in_seconds = time_limit_seconds
    status = cp_solver.solve(model)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("VSP solver did not find a feasible solution")

    chosen = [(i, j) for (i, j) in pairs if cp_solver.value(x[(i, j)]) > 0.5]
    next_trip       = {i: j for (i, j) in chosen}
    has_predecessor = {j for (_i, j) in chosen}

    blocks = []
    for i in range(len(trips)):
        if i in has_predecessor:
            continue
        chain = [i]
        while chain[-1] in next_trip:
            chain.append(next_trip[chain[-1]])
        blocks.append(chain)

    return blocks


# ---------------------------------------------------------------------------
# Step 3: split blocks that don't fit in an 11-hour shift
# ---------------------------------------------------------------------------

def block_natural_span(instance, block):
    """
    Return (window_start, window_end) - the earliest moment the vehicle
    has to leave the depot and the latest moment it arrives back, if a
    single duty performs all the trips in this block.

    window_start uses accurate_nat_start (the true latest depot departure
    that still gets the driver to the first trip on time), so that blocks
    near the shift-max boundary are not incorrectly flagged for splitting
    when the driver can leave in a faster travel-time bucket.
    """
    trips = instance.trips
    first = trips[block[0]]
    last  = trips[block[-1]]

    end_last      = instance.trip_end_min(last)
    back_deadhead = instance.travel.minutes(last["destination"], "D", end_last)

    window_start = accurate_nat_start(instance, first)
    window_end   = end_last + back_deadhead
    return window_start, window_end


def split_long_blocks(instance, blocks, max_shift_min=660):
    """
    Walk through the blocks; if any block has a natural span bigger than
    `max_shift_min` (the assignment's 11-hour cap = 660 min), break it
    into smaller pieces.

    The split is greedy: take trips into the current piece while the
    accumulating span is still <= max_shift_min; otherwise start a new
    piece.  This produces a valid partition (each piece is itself a
    chain of compatible trips) at the cost of extra duties.

    Most realistic timetables don't need any splitting, but we include
    this as a safety net for instances we haven't seen yet.
    """
    result = []
    for block in blocks:
        w_start, w_end = block_natural_span(instance, block)
        if w_end - w_start <= max_shift_min:
            result.append(block)
            continue

        # Need to split.  Walk through the trips and start a new piece
        # whenever adding the next trip would exceed the limit.
        current = []
        for idx in block:
            if not current:
                current = [idx]
                continue

            tentative = current + [idx]
            w_s, w_e = block_natural_span(instance, tentative)
            if w_e - w_s <= max_shift_min:
                current = tentative
            else:
                result.append(current)
                current = [idx]

        if current:
            result.append(current)

    return result


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------

def solve_vsp(instance, time_limit_seconds=30, max_natural_span=660):
    """
    Run the full VSP stage:
        1. find compatible pairs of trips (with 2-trip shift feasibility filter)
        2. ILP -> minimum number of blocks
        3. split any block whose natural span still exceeds shift_max_hours

    `max_natural_span` is the largest depot-to-depot window we allow for a
    single block before splitting.  We use 660 min (the full 11-hour shift
    cap) because:
      - The 2-trip filter in step 1 already prevents pairs that span > 660 min,
        so most blocks produced by the ILP will be short enough on their own.
      - Any block that still exceeds 660 min (possible when 3+ trips in a chain
        accumulate small per-pair overruns) is split by split_long_blocks.
      - The CSP's shift enumeration and recursive splitting handle any remaining
        edge cases, so we don't need extra headroom here.

    Returns a list of blocks, each being a list of trip indices (into
    instance.trips) in chronological order.
    """
    blocks = solve_block_partition(instance, time_limit_seconds=time_limit_seconds)
    blocks = split_long_blocks(instance, blocks, max_shift_min=max_natural_span)
    return blocks
